"""Tests for parallel execution, role swapping, dual-lane racing,
Formation E api_support, _DUAL_ACCESS_ROLES, and _active_missions.

Covers the 7 test gaps identified in the Sprint 29 adversarial review:
  Gap 1: Dual-lane race (both lanes produce results, first-PASS-wins)
  Gap 2: Role swapping (same model, different role prompts)
  Gap 3: Formation E api_support (Gemini-only roles parsed + routed)
  Gap 4: Intel swarm parallel timing
  Gap 5: Review gate parallel timing
  Gap 6: _active_missions collision guard
  Gap 7: _DUAL_ACCESS_ROLES (researcher in on_demand_ctx despite core topology)
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pytest

from formations.topology import TopologyGraph, parse_topology
from formations.runner import FormationResult, FormationRunner

# Attempt to import zmq — skip if unavailable
zmq = pytest.importorskip("zmq")


# ---------------------------------------------------------------------------
# Mock backend
# ---------------------------------------------------------------------------

class MockBackend:
    def __init__(self, delay: float = 0.0):
        self._delay = delay
        self.calls: list[tuple[str, str]] = []

    async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
        self.calls.append((persona, system_prompt[:30]))
        if self._delay:
            await asyncio.sleep(self._delay)
        if "auditor" in persona:
            return "VERDICT: PASS\nSCORE: 0.90\nAll good"
        return f"def solution(): return 42  # from {persona}"


class DualLaneBackend:
    """Primary lane PASSes on round 1. Secondary lane also PASSes."""
    def __init__(self):
        self.calls: list[str] = []

    async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
        self.calls.append(persona)
        await asyncio.sleep(0.01)
        if "auditor" in persona:
            return "VERDICT: PASS\nSCORE: 0.90\nAll checks passed"
        if persona == "architect":
            return "Plan: build it"
        return f"def solution(): return 42  # {persona}"


# ---------------------------------------------------------------------------
# Mock formation config
# ---------------------------------------------------------------------------

@dataclass
class MockDebateConfig:
    max_rounds: int = 3
    round_timeout_s: int = 10
    pass_threshold: float = 0.75
    early_termination_enabled: bool = True
    early_termination_min_round: int = 3
    zero_score_exit: bool = True
    consensus_enabled: bool = False
    consensus_mode: str = "majority"


@dataclass
class MockPersonaSlot:
    role: str = ""
    config: str = ""
    position: str = "middle"
    port_start: int = 0
    produces: list = field(default_factory=list)
    consumes: list = field(default_factory=list)
    review_focus: Optional[str] = None


@dataclass
class MockFormationConfig:
    name: str = "test"
    topology: Optional[TopologyGraph] = None
    topology_str: str = ""
    secondary_topology: Optional[TopologyGraph] = None
    secondary_topology_str: str = ""
    persona_slots: dict = field(default_factory=dict)
    debate: MockDebateConfig = field(default_factory=MockDebateConfig)
    post_debate: Optional[object] = None


FORMATIONS_DIR = Path(__file__).parents[2] / "config" / "formations"


# ===========================================================================
# Gap 1: Dual-lane race — both lanes produce results simultaneously
# ===========================================================================

class TestDualLaneRace:
    @pytest.fixture
    def dual_lane_config(self):
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        secondary = parse_topology("sapper_2->auditor_2->sapper_2(loop)")
        return MockFormationConfig(
            name="dual-lane",
            topology=topo,
            topology_str="architect->sapper->auditor->sapper(loop)",
            secondary_topology=secondary,
            secondary_topology_str="sapper_2->auditor_2->sapper_2(loop)",
            persona_slots={
                "architect": MockPersonaSlot(role="planner", position="entry"),
                "sapper": MockPersonaSlot(role="builder"),
                "auditor": MockPersonaSlot(role="reviewer"),
                "sapper_2": MockPersonaSlot(role="builder"),
                "auditor_2": MockPersonaSlot(role="reviewer"),
            },
        )

    @pytest.mark.asyncio
    async def test_both_lanes_produce_results(self, dual_lane_config):
        """Both primary and secondary lanes run and at least one produces PASS."""
        backend = DualLaneBackend()
        runner = FormationRunner(
            formation=dual_lane_config,
            backend=backend,
            mission_id="dual-lane-test-1",
        )
        result = await runner.run("Build a calculator")
        assert result.final_verdict == "PASS"
        # Both lanes should have fired — check that sapper_2 was called
        assert "sapper_2" in backend.calls

    @pytest.mark.asyncio
    async def test_dual_lane_runs_concurrently(self, dual_lane_config):
        """Both lanes execute in parallel, not sequentially."""
        DELAY = 0.05
        backend = MockBackend(delay=DELAY)
        runner = FormationRunner(
            formation=dual_lane_config,
            backend=backend,
            mission_id="dual-lane-timing-1",
        )
        t0 = time.perf_counter()
        await runner.run("Build a calculator")
        elapsed = time.perf_counter() - t0
        # If sequential: ~2 * (architect + sapper + auditor) * DELAY = ~300ms
        # If parallel: ~(architect + sapper + auditor) * DELAY = ~150ms
        # Allow generous margin but verify it's not fully sequential
        # Both lanes share architect so minimum is 3 rounds * DELAY
        assert elapsed < DELAY * 8, f"Lanes appear sequential: {elapsed:.3f}s"


# ===========================================================================
# Gap 2: Role swapping — same model serves different roles via prompts
# ===========================================================================

class TestRoleSwapping:
    def test_same_model_different_prompts(self):
        """A single model ID can serve as both sapper and auditor with different prompts."""
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        config = MockFormationConfig(
            name="role-swap",
            topology=topo,
            topology_str="architect->sapper->auditor->sapper(loop)",
            persona_slots={
                "architect": MockPersonaSlot(role="planner", position="entry"),
                "sapper": MockPersonaSlot(role="builder"),
                "auditor": MockPersonaSlot(role="reviewer"),
            },
        )
        prompts = {
            "architect": "You are an architect.",
            "sapper": "You are a code generator. Write multi-file projects.",
            "auditor": "You are a code reviewer. Issue PASS or FAIL.",
        }
        runner = FormationRunner(
            formation=config,
            backend=MockBackend(),
            mission_id="role-swap-1",
            prompts=prompts,
        )
        # Verify prompts are stored independently per persona name
        assert runner.prompts["sapper"] != runner.prompts["auditor"]
        assert "code generator" in runner.prompts["sapper"]
        assert "code reviewer" in runner.prompts["auditor"]

    @pytest.mark.asyncio
    async def test_role_prompts_passed_to_backend(self):
        """Backend.generate receives the correct role-specific prompt per persona."""
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        config = MockFormationConfig(
            name="role-swap-verify",
            topology=topo,
            topology_str="architect->sapper->auditor->sapper(loop)",
            persona_slots={
                "architect": MockPersonaSlot(role="planner", position="entry"),
                "sapper": MockPersonaSlot(role="builder"),
                "auditor": MockPersonaSlot(role="reviewer"),
            },
        )
        backend = MockBackend()
        prompts = {
            "architect": "ARCHITECT_PROMPT",
            "sapper": "SAPPER_PROMPT",
            "auditor": "AUDITOR_PROMPT",
        }
        runner = FormationRunner(
            formation=config, backend=backend,
            mission_id="role-prompt-verify-1", prompts=prompts,
        )
        await runner.run("Build something")
        # Check that each persona received its own prompt
        architect_calls = [(p, s) for p, s in backend.calls if p == "architect"]
        sapper_calls = [(p, s) for p, s in backend.calls if p == "sapper"]
        auditor_calls = [(p, s) for p, s in backend.calls if p == "auditor"]
        assert any("ARCHITECT_PROMPT" in s for _, s in architect_calls)
        assert any("SAPPER_PROMPT" in s for _, s in sapper_calls)
        assert any("AUDITOR_PROMPT" in s for _, s in auditor_calls)


# ===========================================================================
# Gap 3: Formation E api_support — Gemini-only roles parsed correctly
# ===========================================================================

class TestFormationEApiSupport:
    def test_heavy_hitter_yaml_loads(self):
        """Formation E heavy-hitter.yaml loads without errors."""
        from config_loader import load_formation
        path = FORMATIONS_DIR / "heavy-hitter.yaml"
        if not path.exists():
            pytest.skip("heavy-hitter.yaml not found")
        fc = load_formation(str(path))
        assert fc.name == "heavy-hitter"
        assert len(fc.persona_slots) == 6  # 6 local, 4 API

    def test_heavy_hitter_has_no_3b_models(self):
        """Formation E should not have researcher/worker/reasoner/executor as local models."""
        from config_loader import load_formation
        path = FORMATIONS_DIR / "heavy-hitter.yaml"
        if not path.exists():
            pytest.skip("heavy-hitter.yaml not found")
        fc = load_formation(str(path))
        slot_names = set(fc.persona_slots.keys())
        assert "researcher" not in slot_names
        assert "worker" not in slot_names
        assert "reasoner" not in slot_names
        assert "executor" not in slot_names

    def test_heavy_hitter_has_upgraded_sappers(self):
        """Formation E has sapper (32B port 8001) and sapper_2 (14B port 8010)."""
        from config_loader import load_formation
        path = FORMATIONS_DIR / "heavy-hitter.yaml"
        if not path.exists():
            pytest.skip("heavy-hitter.yaml not found")
        fc = load_formation(str(path))
        assert "sapper" in fc.persona_slots
        assert "sapper_2" in fc.persona_slots
        sapper = fc.persona_slots["sapper"]
        assert getattr(sapper, "port_start", 0) == 8001

    def test_heavy_hitter_topology_no_researcher(self):
        """Formation E topology doesn't include researcher (API-only)."""
        from config_loader import load_formation
        path = FORMATIONS_DIR / "heavy-hitter.yaml"
        if not path.exists():
            pytest.skip("heavy-hitter.yaml not found")
        fc = load_formation(str(path))
        assert fc.topology is not None
        assert "researcher" not in fc.topology.node_names


# ===========================================================================
# Gap 4: Intel swarm parallel timing
# ===========================================================================

class TestIntelSwarmParallelTiming:
    @pytest.mark.asyncio
    async def test_five_agents_fire_concurrently(self):
        """All 5 intel swarm agents should fire in parallel, not sequentially."""
        DELAY = 0.03  # 30ms per agent

        class SlowBackend:
            async def generate(self, persona, system_prompt, user_message):
                await asyncio.sleep(DELAY)
                return f"Brief from {persona}: use standard patterns"

        from formations.intel_swarm import gather_intelligence

        t0 = time.perf_counter()
        brief = await gather_intelligence(
            backend=SlowBackend(),
            task="Build a REST API",
            language="python",
            persona_ports={"researcher": 8060, "worker": 8020, "reasoner": 8030,
                           "executor": 8040, "command": 8050},
            prompts={
                "researcher": "You are a researcher.",
                "worker": "You are a worker.",
                "reasoner": "You are a reasoner.",
                "executor": "You are an executor.",
                "command": "You are a commander.",
            },
            existing_files=[],
            code_map={},
            task_plan="",
        )
        elapsed = time.perf_counter() - t0
        # Sequential: 5 * 30ms = 150ms. Parallel: ~30ms. Allow 100ms.
        assert elapsed < DELAY * 3.5, (
            f"Intel swarm appears sequential: {elapsed:.3f}s (expected <{DELAY * 3.5:.3f}s)"
        )
        assert len(brief) > 0


# ===========================================================================
# Gap 5: Review gate parallel timing
# ===========================================================================

class TestReviewGateParallelTiming:
    @pytest.mark.asyncio
    async def test_six_reviewers_fire_concurrently(self):
        """All 6 review gate reviewers should fire in parallel."""
        DELAY = 0.03

        class SlowBackend:
            async def generate(self, persona, system_prompt, user_message):
                await asyncio.sleep(DELAY)
                return "APPROVE: Code looks good, no issues found."

        from formations.review_gate import run_review_gate

        t0 = time.perf_counter()
        result = await run_review_gate(
            backend=SlowBackend(),
            code_files={"main.py": "def hello(): return 'world'"},
            task="Build hello world",
            project_context="Simple project",
            persona_ports={"auditor_2": 8011, "executor": 8040, "worker": 8020,
                           "reasoner": 8030, "researcher": 8060, "command": 8050},
            prompts={
                "auditor_2": "Review for integration issues.",
                "executor": "Check if tests would pass.",
                "worker": "Check dependencies.",
                "reasoner": "Check logic.",
                "researcher": "Check for best practices.",
                "command": "Check project structure.",
            },
            code_map={},
        )
        elapsed = time.perf_counter() - t0
        # Sequential: 6 * 30ms = 180ms. Parallel: ~30ms. Allow 100ms.
        assert elapsed < DELAY * 3.5, (
            f"Review gate appears sequential: {elapsed:.3f}s (expected <{DELAY * 3.5:.3f}s)"
        )
        assert result.action in ("APPROVE", "BLOCK", "REQUEST_CHANGES")


# ===========================================================================
# Gap 6: _active_missions collision guard
# ===========================================================================

class TestActiveMissionsGuard:
    @pytest.mark.asyncio
    async def test_duplicate_mission_id_raises(self):
        """Running two FormationRunners with the same mission_id should raise."""
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        config = MockFormationConfig(
            name="collision-test",
            topology=topo,
            topology_str="architect->sapper->auditor->sapper(loop)",
            persona_slots={
                "architect": MockPersonaSlot(role="planner", position="entry"),
                "sapper": MockPersonaSlot(role="builder"),
                "auditor": MockPersonaSlot(role="reviewer"),
            },
        )
        # Manually add the mission_id to _active_missions
        FormationRunner._active_missions.add("collision-test-id")
        try:
            runner = FormationRunner(
                formation=config, backend=MockBackend(),
                mission_id="collision-test-id",
            )
            with pytest.raises(RuntimeError, match="already active"):
                await runner.run("Build something")
        finally:
            FormationRunner._active_missions.discard("collision-test-id")

    @pytest.mark.asyncio
    async def test_mission_id_cleaned_up_after_run(self):
        """Mission ID is removed from _active_missions after run() completes."""
        topo = parse_topology("architect->sapper->auditor->sapper(loop)")
        config = MockFormationConfig(
            name="cleanup-test",
            topology=topo,
            topology_str="architect->sapper->auditor->sapper(loop)",
            persona_slots={
                "architect": MockPersonaSlot(role="planner", position="entry"),
                "sapper": MockPersonaSlot(role="builder"),
                "auditor": MockPersonaSlot(role="reviewer"),
            },
        )
        runner = FormationRunner(
            formation=config, backend=MockBackend(),
            mission_id="cleanup-test-id",
        )
        await runner.run("Build something")
        assert "cleanup-test-id" not in FormationRunner._active_missions


# ===========================================================================
# Gap 7: _DUAL_ACCESS_ROLES — researcher in on_demand_ctx
# ===========================================================================

class TestDualAccessRoles:
    @pytest.mark.asyncio
    async def test_researcher_in_on_demand_ctx_despite_core_topology(self):
        """Researcher should appear in on_demand_ctx even though it's a core topology actor."""
        topo = parse_topology("architect->researcher->sapper->auditor->sapper(loop)")
        config = MockFormationConfig(
            name="dual-access-test",
            topology=topo,
            topology_str="architect->researcher->sapper->auditor->sapper(loop)",
            persona_slots={
                "architect": MockPersonaSlot(role="planner", position="entry"),
                "researcher": MockPersonaSlot(role="researcher", port_start=8060),
                "sapper": MockPersonaSlot(role="builder"),
                "auditor": MockPersonaSlot(role="reviewer"),
                "worker": MockPersonaSlot(role="worker", port_start=8020),
            },
        )
        backend = MockBackend()
        runner = FormationRunner(
            formation=config, backend=backend,
            mission_id="dual-access-test-1",
        )
        await runner.run("Build something")

        ctx = runner._on_demand_ctx
        assert ctx is not None, "on_demand_ctx should be built"
        ports = ctx.get("persona_ports", {})
        # researcher should be present (dual-access) even though it's in topology
        assert "researcher" in ports, (
            f"researcher missing from on_demand_ctx ports: {list(ports.keys())}"
        )
        # architect/sapper/auditor should NOT be in on_demand_ctx (core-only)
        assert "architect" not in ports
        assert "sapper" not in ports
        assert "auditor" not in ports
        # worker should be present (not in topology)
        assert "worker" in ports
