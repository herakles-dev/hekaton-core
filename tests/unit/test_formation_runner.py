"""Unit tests for FormationRunner and actor coroutines.

Tests use mock inference backends (no real LLM) and in-process ZMQ
to validate topology-driven debate orchestration.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Optional
from unittest.mock import AsyncMock

import pytest

from formations.topology import (
    EdgeType,
    NodeType,
    TopologyGraph,
    parse_topology,
)
from formations.actor import (
    ActorFactory,
    ActorMessage,
    ActorSpec,
)
from formations.runner import (
    FormationResult,
    FormationRunner,
    _extract_verdict,
    _run_api_actor,
)

# Attempt to import zmq — skip all tests if unavailable
zmq = pytest.importorskip("zmq")


# ---------------------------------------------------------------------------
# Mock inference backend
# ---------------------------------------------------------------------------


class MockBackend:
    """Mock inference backend that returns configurable responses."""

    def __init__(self, responses: Optional[dict[str, list[str]]] = None):
        self.responses = responses or {}
        self._call_counts: dict[str, int] = {}

    async def generate(
        self, persona: str, system_prompt: str, user_message: str
    ) -> str:
        count = self._call_counts.get(persona, 0)
        self._call_counts[persona] = count + 1

        if persona in self.responses:
            resp_list = self.responses[persona]
            idx = min(count, len(resp_list) - 1)
            return resp_list[idx]

        return f"Mock response from {persona} (call {count + 1})"


class PassOnRound2Backend(MockBackend):
    """Backend that has auditor FAIL on round 1, PASS on round 2."""

    def __init__(self):
        super().__init__()

    async def generate(
        self, persona: str, system_prompt: str, user_message: str
    ) -> str:
        count = self._call_counts.get(persona, 0)
        self._call_counts[persona] = count + 1

        if persona == "architect":
            return "Plan: implement the solution step by step"
        elif persona == "sapper":
            return f"def solution(): return 42  # round {count + 1}"
        elif persona == "auditor":
            if count == 0:
                return "VERDICT: FAIL\nSCORE: 0.3\nREASON: Missing error handling"
            return "VERDICT: PASS\nSCORE: 0.85\nREASON: All checks passed"
        return f"Response from {persona}"


class AlwaysFailBackend(MockBackend):
    """Backend where auditor always returns FAIL."""

    def __init__(self):
        super().__init__()

    async def generate(
        self, persona: str, system_prompt: str, user_message: str
    ) -> str:
        count = self._call_counts.get(persona, 0)
        self._call_counts[persona] = count + 1

        if persona == "architect":
            return "Plan: build it"
        elif persona == "sapper":
            return f"def bad(): pass  # round {count + 1}"
        elif persona == "auditor":
            return "VERDICT: FAIL\nSCORE: 0.0\nREASON: Not good enough"
        return f"Response from {persona}"


# ---------------------------------------------------------------------------
# Minimal FormationConfig mock
# ---------------------------------------------------------------------------


@dataclass
class MockDebateConfig:
    max_rounds: int = 5
    round_timeout_s: int = 10
    pass_threshold: float = 0.75
    early_termination_enabled: bool = True
    early_termination_min_round: int = 3
    zero_score_exit: bool = True


@dataclass
class MockPersonaSlot:
    role: str = ""
    config: str = ""
    position: str = "middle"
    produces: list = field(default_factory=list)
    consumes: list = field(default_factory=list)
    review_focus: Optional[str] = None


@dataclass
class MockFormationConfig:
    name: str = "test"
    topology: Optional[TopologyGraph] = None
    topology_str: str = ""
    persona_slots: dict = field(default_factory=dict)
    debate: MockDebateConfig = field(default_factory=MockDebateConfig)
    post_debate: Optional[object] = None


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def war_room_config():
    """War Room formation config with 3 actors."""
    topo = parse_topology("architect->sapper->auditor->sapper(loop)")
    return MockFormationConfig(
        name="war-room",
        topology=topo,
        topology_str="architect->sapper->auditor->sapper(loop)",
        persona_slots={
            "architect": MockPersonaSlot(role="planner", position="entry"),
            "sapper": MockPersonaSlot(role="builder"),
            "auditor": MockPersonaSlot(role="reviewer"),
        },
    )


@pytest.fixture
def pipeline_config():
    """Pipeline formation: 4 actors in series."""
    topo = parse_topology("ingester->transformer->validator->deployer")
    return MockFormationConfig(
        name="pipeline",
        topology=topo,
        topology_str="ingester->transformer->validator->deployer",
        persona_slots={
            "ingester": MockPersonaSlot(role="reader", position="entry"),
            "transformer": MockPersonaSlot(role="processor"),
            "validator": MockPersonaSlot(role="checker"),
            "deployer": MockPersonaSlot(role="deployer"),
        },
    )


@pytest.fixture
def parallel_review_config():
    """Parallel review: fan-out to 3 reviewers, fan-in to synthesizer."""
    topo = parse_topology("planner->[reviewer_1,reviewer_2,reviewer_3]->synthesizer")
    return MockFormationConfig(
        name="parallel-review",
        topology=topo,
        topology_str="planner->[reviewer_1,reviewer_2,reviewer_3]->synthesizer",
        persona_slots={
            "planner": MockPersonaSlot(role="planner", position="entry"),
            "reviewer_1": MockPersonaSlot(role="reviewer"),
            "reviewer_2": MockPersonaSlot(role="reviewer"),
            "reviewer_3": MockPersonaSlot(role="reviewer"),
            "synthesizer": MockPersonaSlot(role="synthesizer"),
        },
        debate=MockDebateConfig(max_rounds=1),
    )


@pytest.fixture
def war_room_with_scribe_config():
    """War Room with Scribe API actor."""
    topo = parse_topology(
        "architect->sapper->auditor->sapper(loop)->scribe(api:sitrep)"
    )
    return MockFormationConfig(
        name="war-room-scribe",
        topology=topo,
        topology_str="architect->sapper->auditor->sapper(loop)->scribe(api:sitrep)",
        persona_slots={
            "architect": MockPersonaSlot(role="planner", position="entry"),
            "sapper": MockPersonaSlot(role="builder"),
            "auditor": MockPersonaSlot(role="reviewer"),
        },
    )


# ---------------------------------------------------------------------------
# FormationRunner — construction
# ---------------------------------------------------------------------------


class TestFormationRunnerInit:
    def test_creates_from_config(self, war_room_config):
        backend = MockBackend()
        runner = FormationRunner(
            formation=war_room_config,
            backend=backend,
            mission_id="test-001",
        )
        assert runner.formation.name == "war-room"
        assert runner.mission_id == "test-001"

    def test_raises_without_topology(self):
        config = MockFormationConfig(name="bad", topology=None)
        with pytest.raises(ValueError, match="no parsed topology"):
            FormationRunner(
                formation=config,
                backend=MockBackend(),
                mission_id="test-002",
            )

    def test_accepts_custom_prompts(self, war_room_config):
        runner = FormationRunner(
            formation=war_room_config,
            backend=MockBackend(),
            mission_id="test-003",
            prompts={"architect": "You are a planner."},
        )
        assert runner.prompts["architect"] == "You are a planner."


# ---------------------------------------------------------------------------
# FormationRunner.run — War Room topology
# ---------------------------------------------------------------------------


class TestWarRoomRun:
    @pytest.mark.asyncio
    async def test_pass_on_round_2(self, war_room_config):
        """War Room: FAIL round 1, PASS round 2."""
        backend = PassOnRound2Backend()
        runner = FormationRunner(
            formation=war_room_config,
            backend=backend,
            mission_id="wr-pass-r2",
            ipc_dir="/tmp/hekaton_test_wr_pass",
        )

        result = await runner.run("Build a calculator")

        assert isinstance(result, FormationResult)
        assert result.final_verdict == "PASS"
        assert result.rounds_taken == 2
        assert result.final_score >= 0.75
        assert result.total_ms > 0
        assert result.task == "Build a calculator"
        assert result.mission_id == "wr-pass-r2"
        assert len(result.events) > 0
        assert result.approved_artifact != ""

    @pytest.mark.asyncio
    async def test_max_rounds_exhausted(self, war_room_config):
        """War Room: auditor always fails → early termination at round 3."""
        war_room_config.debate.max_rounds = 5
        backend = AlwaysFailBackend()
        runner = FormationRunner(
            formation=war_room_config,
            backend=backend,
            mission_id="wr-fail",
            ipc_dir="/tmp/hekaton_test_wr_fail",
        )

        result = await runner.run("Build something impossible")

        # Early termination: zero score at round 3
        assert result.final_verdict == "FAIL"
        assert result.rounds_taken <= 5

    @pytest.mark.asyncio
    async def test_events_recorded(self, war_room_config):
        """Events list captures actor activity."""
        backend = PassOnRound2Backend()
        runner = FormationRunner(
            formation=war_room_config,
            backend=backend,
            mission_id="wr-events",
            ipc_dir="/tmp/hekaton_test_wr_events",
        )

        result = await runner.run("Test events")

        actors = {e["actor"] for e in result.events}
        assert "architect" in actors
        assert "sapper" in actors
        assert "auditor" in actors

        kinds = {e["kind"] for e in result.events}
        assert "directive" in kinds
        assert "submission" in kinds

    @pytest.mark.asyncio
    async def test_raw_transcript_built(self, war_room_config):
        """Raw transcript is built from events."""
        backend = PassOnRound2Backend()
        runner = FormationRunner(
            formation=war_room_config,
            backend=backend,
            mission_id="wr-transcript",
            ipc_dir="/tmp/hekaton_test_wr_transcript",
        )

        result = await runner.run("Test transcript")

        assert len(result.raw_transcript) > 0
        assert "[architect]" in result.raw_transcript
        assert "[sapper]" in result.raw_transcript


# ---------------------------------------------------------------------------
# FormationRunner.run — Pipeline topology
# ---------------------------------------------------------------------------


class TestPipelineRun:
    @pytest.mark.asyncio
    async def test_pipeline_four_stages(self, pipeline_config):
        """Pipeline: 4 actors in series, result from terminal."""
        backend = MockBackend()
        runner = FormationRunner(
            formation=pipeline_config,
            backend=backend,
            mission_id="pipe-001",
            ipc_dir="/tmp/hekaton_test_pipe",
        )

        result = await runner.run("Process data")

        assert result.final_verdict == "PASS"
        assert len(result.events) >= 4  # At least 1 event per actor

        # All actors should appear in events
        actors = {e["actor"] for e in result.events}
        assert "ingester" in actors
        assert "deployer" in actors


# ---------------------------------------------------------------------------
# FormationRunner.run — Parallel Review topology
# ---------------------------------------------------------------------------


class TestParallelReviewRun:
    @pytest.mark.asyncio
    async def test_fanout_fanin(self, parallel_review_config):
        """Parallel review: fan-out to 3 reviewers, fan-in to synthesizer."""
        backend = MockBackend()
        runner = FormationRunner(
            formation=parallel_review_config,
            backend=backend,
            mission_id="pr-001",
            ipc_dir="/tmp/hekaton_test_pr",
        )

        result = await runner.run("Review this code")

        assert result.final_verdict == "PASS"
        actors = {e["actor"] for e in result.events}
        assert "planner" in actors
        assert "synthesizer" in actors


# ---------------------------------------------------------------------------
# FormationRunner.run — War Room with Scribe API actor
# ---------------------------------------------------------------------------


class TestWarRoomWithScribe:
    @pytest.mark.asyncio
    async def test_scribe_post_processing(self, war_room_with_scribe_config):
        """Scribe API actor runs after debate and produces post_processing."""
        backend = PassOnRound2Backend()
        # Add Scribe response
        original_generate = backend.generate

        async def generate_with_scribe(persona, system_prompt, user_message):
            if persona == "scribe":
                return '{"compressed_transcript": "Summary of debate", "findings": ["f1"]}'
            return await original_generate(persona, system_prompt, user_message)

        backend.generate = generate_with_scribe

        runner = FormationRunner(
            formation=war_room_with_scribe_config,
            backend=backend,
            mission_id="wr-scribe",
            ipc_dir="/tmp/hekaton_test_wr_scribe",
            prompts={"scribe": "You are a scribe."},
        )

        result = await runner.run("Build something")

        assert result.final_verdict == "PASS"
        assert "summary" in result.post_processing
        assert result.post_processing["summary"] == "Summary of debate"
        assert result.post_processing["findings"] == ["f1"]


# ---------------------------------------------------------------------------
# FormationResult
# ---------------------------------------------------------------------------


class TestFormationResult:
    def test_to_sitrep_dict(self):
        result = FormationResult(
            task="test task",
            mission_id="m-001",
            final_verdict="PASS",
            rounds_taken=2,
            total_ms=1500.0,
            debate_ms=1200.0,
            final_score=0.85,
            approved_artifact="def foo(): pass",
            post_processing={
                "summary": "Debate summary",
                "findings": ["finding1"],
            },
        )

        d = result.to_sitrep_dict()

        assert d["task"] == "test task"
        assert d["mission_id"] == "m-001"
        assert d["final_verdict"] == "PASS"
        assert d["rounds_taken"] == 2
        assert d["scribe_summary"] == "Debate summary"
        assert d["scribe_findings"] == ["finding1"]

    def test_to_sitrep_dict_no_scribe(self):
        result = FormationResult(task="t", final_verdict="FAIL")
        d = result.to_sitrep_dict()
        assert d["scribe_summary"] == ""
        assert d["scribe_findings"] == []


# ---------------------------------------------------------------------------
# _extract_verdict
# ---------------------------------------------------------------------------


class TestExtractVerdict:
    def test_from_metadata(self):
        msg = ActorMessage(
            sender="auditor",
            content="Some text",
            metadata={"verdict": "PASS", "score": 0.9},
        )
        verdict, score = _extract_verdict(msg)
        assert verdict == "PASS"
        assert score == 0.9

    def test_from_content_fallback(self):
        msg = ActorMessage(
            sender="auditor",
            content="VERDICT: PASS\nSCORE: 0.8",
        )
        verdict, score = _extract_verdict(msg)
        assert verdict == "PASS"
        assert score == 0.0  # Not in metadata

    def test_fail_content(self):
        msg = ActorMessage(
            sender="auditor",
            content="This is a FAIL because...",
        )
        verdict, score = _extract_verdict(msg)
        assert verdict == "FAIL"

    def test_no_verdict(self):
        msg = ActorMessage(sender="x", content="Hello world")
        verdict, score = _extract_verdict(msg)
        assert verdict == ""
        assert score == 0.0


# ---------------------------------------------------------------------------
# ActorMessage serialization
# ---------------------------------------------------------------------------


class TestActorMessage:
    def test_roundtrip(self):
        msg = ActorMessage(
            sender="sapper",
            content="def foo(): pass",
            round_num=2,
            message_type="submission",
            metadata={"verdict": "PASS", "score": 0.85},
        )
        json_str = msg.to_json()
        restored = ActorMessage.from_json(json_str)

        assert restored.sender == "sapper"
        assert restored.content == "def foo(): pass"
        assert restored.round_num == 2
        assert restored.message_type == "submission"
        assert restored.metadata["verdict"] == "PASS"
        assert restored.metadata["score"] == 0.85

    def test_defaults(self):
        msg = ActorMessage(sender="a", content="b")
        assert msg.round_num == 0
        assert msg.message_type == "default"
        assert msg.metadata == {}


# ---------------------------------------------------------------------------
# _run_api_actor
# ---------------------------------------------------------------------------


class TestRunApiActor:
    @pytest.mark.asyncio
    async def test_json_response(self):
        spec = ActorSpec(
            name="scribe",
            role="summarizer",
            node_type=NodeType.API,
            bind_address=None,
            connect_addresses=[],
            loop_targets=[],
            api_mode="sitrep",
        )

        async def mock_generate(self, persona, system_prompt, user_message):
            return '{"compressed_transcript": "Short summary", "findings": ["a", "b"]}'

        backend = type("B", (), {"generate": mock_generate})()

        result = await _run_api_actor(
            spec, backend, "test task",
            {"mission_id": "m1", "verdict": "PASS", "rounds": 2,
             "score": 0.9, "artifact": "code", "transcript": "log"},
            round_timeout=10,
        )

        assert result["summary"] == "Short summary"
        assert result["findings"] == ["a", "b"]

    @pytest.mark.asyncio
    async def test_non_json_response(self):
        spec = ActorSpec(
            name="scribe",
            role="summarizer",
            node_type=NodeType.API,
            bind_address=None,
            connect_addresses=[],
            loop_targets=[],
        )

        async def mock_generate(self, persona, system_prompt, user_message):
            return "This is a plain text summary of the debate."

        backend = type("B", (), {"generate": mock_generate})()

        result = await _run_api_actor(
            spec, backend, "test",
            {"verdict": "PASS"}, round_timeout=10,
        )

        assert "summary" in result
        assert "plain text summary" in result["summary"]

    @pytest.mark.asyncio
    async def test_timeout_returns_error(self):
        spec = ActorSpec(
            name="scribe",
            role="summarizer",
            node_type=NodeType.API,
            bind_address=None,
            connect_addresses=[],
            loop_targets=[],
        )

        async def slow_generate(self, persona, system_prompt, user_message):
            await asyncio.sleep(100)
            return "never"

        backend = type("B", (), {"generate": slow_generate})()

        result = await _run_api_actor(
            spec, backend, "test", {}, round_timeout=0,
        )

        assert "error" in result
        assert result["error"] == "timeout"


# ---------------------------------------------------------------------------
# ActorFactory
# ---------------------------------------------------------------------------


class TestActorFactory:
    def test_build_all_war_room(self):
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        slots = {
            "architect": MockPersonaSlot(role="planner", position="entry"),
            "sapper": MockPersonaSlot(role="builder"),
            "auditor": MockPersonaSlot(role="reviewer"),
        }
        factory = ActorFactory(
            topology=topo,
            persona_slots=slots,
            mission_id="test-001",
        )

        specs = factory.build_all()

        assert len(specs) == 3
        assert specs["architect"].is_entry
        assert specs["sapper"].is_loop_target
        assert specs["auditor"].is_terminal  # Last in topo order, not a loop target
        assert specs["sapper"].bind_address is not None
        assert len(specs["architect"].connect_addresses) >= 1

    def test_build_all_pipeline(self):
        topo = parse_topology("a->b->c->d")
        slots = {
            "a": MockPersonaSlot(role="r"),
            "b": MockPersonaSlot(role="r"),
            "c": MockPersonaSlot(role="r"),
            "d": MockPersonaSlot(role="r"),
        }
        factory = ActorFactory(
            topology=topo, persona_slots=slots, mission_id="pipe-001",
        )

        specs = factory.build_all()

        assert specs["a"].is_entry
        assert specs["d"].is_terminal

    def test_get_spawn_order_prioritizes_loop_targets(self):
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        slots = {
            "architect": MockPersonaSlot(role="p"),
            "sapper": MockPersonaSlot(role="b"),
            "auditor": MockPersonaSlot(role="r"),
        }
        factory = ActorFactory(
            topology=topo, persona_slots=slots, mission_id="order-001",
        )

        order = factory.get_spawn_order()

        # sapper (loop target) should come before architect
        assert order.index("sapper") < order.index("architect")

    def test_build_with_api_node(self):
        topo = parse_topology("a->b->c(api:sitrep)")
        slots = {
            "a": MockPersonaSlot(role="planner"),
            "b": MockPersonaSlot(role="builder"),
        }
        factory = ActorFactory(
            topology=topo, persona_slots=slots, mission_id="api-001",
        )

        specs = factory.build_all()

        assert specs["c"].node_type == NodeType.API
        assert specs["c"].api_mode == "sitrep"
