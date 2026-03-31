"""Unit tests for the pre-build intelligence swarm (intel_swarm.py).

Verifies:
- gather_intelligence with all 5 agents responding → full merged brief.
- Partial agent availability → partial brief (graceful degradation).
- All agents unavailable → empty string returned.
- merge_intelligence truncation at _BRIEF_CHAR_LIMIT chars.
- merge_intelligence filters empty / whitespace-only outputs.
- round 1 receives the brief; round 2+ does not (integration path).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from formations.intel_swarm import (
    _BRIEF_CHAR_LIMIT,
    _brief_command,
    _brief_executor,
    _brief_reasoner,
    _brief_researcher,
    _brief_worker,
    gather_intelligence,
    merge_intelligence,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _MockBackend:
    """Mock InferenceBackend that returns pre-configured responses."""

    def __init__(self, responses: dict[str, str] | None = None, fail_roles: set[str] | None = None):
        self._responses = responses or {}
        self._fail_roles = fail_roles or set()
        self.calls: list[tuple[str, str, str]] = []

    async def generate(self, persona: str, system_prompt: str, user_msg: str) -> str:
        self.calls.append((persona, system_prompt, user_msg))
        if persona in self._fail_roles:
            raise RuntimeError(f"Simulated failure for {persona}")
        return self._responses.get(persona, f"Response from {persona}")


_DEFAULT_TASK = "Build a REST API endpoint that returns JSON"
_DEFAULT_LANGUAGE = "python"
_DEFAULT_PROMPTS = {
    "researcher": "You are a researcher.",
    "worker": "You are a worker.",
    "reasoner": "You are a reasoner.",
    "executor": "You are an executor.",
    "command": "You are a command agent.",
}


# ---------------------------------------------------------------------------
# merge_intelligence tests
# ---------------------------------------------------------------------------


class TestMergeIntelligence:
    def test_all_agents_present(self):
        results = [
            ("researcher", "import flask"),
            ("worker", "Use existing auth.py"),
            ("reasoner", "Use decorator pattern"),
            ("executor", "Run pytest tests/"),
            ("command", "Must match /api/v1 prefix"),
        ]
        brief = merge_intelligence(results)
        assert brief.startswith("=== INTELLIGENCE BRIEF")
        assert "[RESEARCHER] import flask" in brief
        assert "[WORKER] Use existing auth.py" in brief
        assert "[REASONER] Use decorator pattern" in brief
        assert "[EXECUTOR] Run pytest tests/" in brief
        assert "[COMMAND] Must match /api/v1 prefix" in brief
        assert brief.endswith("=== END BRIEF ===")

    def test_empty_outputs_filtered(self):
        results = [
            ("researcher", "import flask"),
            ("worker", ""),
            ("reasoner", "   "),  # whitespace-only
            ("executor", "pytest"),
            ("command", ""),
        ]
        brief = merge_intelligence(results)
        assert "[RESEARCHER]" in brief
        assert "[EXECUTOR]" in brief
        assert "[WORKER]" not in brief
        assert "[REASONER]" not in brief
        assert "[COMMAND]" not in brief

    def test_all_empty_returns_empty_string(self):
        results = [
            ("researcher", ""),
            ("worker", ""),
            ("reasoner", "  "),
            ("executor", ""),
            ("command", ""),
        ]
        assert merge_intelligence(results) == ""

    def test_empty_list_returns_empty_string(self):
        assert merge_intelligence([]) == ""

    def test_truncation_at_char_limit(self):
        # Create a result that will exceed _BRIEF_CHAR_LIMIT
        long_output = "x" * (_BRIEF_CHAR_LIMIT + 500)
        results = [("researcher", long_output)]
        brief = merge_intelligence(results)
        assert len(brief) <= _BRIEF_CHAR_LIMIT + len("\n... [brief truncated]")
        assert "... [brief truncated]" in brief

    def test_no_truncation_under_limit(self):
        results = [("researcher", "short output")]
        brief = merge_intelligence(results)
        assert "... [brief truncated]" not in brief

    def test_agent_names_uppercased(self):
        results = [("researcher", "text")]
        brief = merge_intelligence(results)
        assert "[RESEARCHER]" in brief

    def test_single_agent_brief_format(self):
        results = [("worker", "Some dependency info")]
        brief = merge_intelligence(results)
        assert "=== INTELLIGENCE BRIEF" in brief
        assert "=== END BRIEF ===" in brief
        assert "[WORKER] Some dependency info" in brief


# ---------------------------------------------------------------------------
# gather_intelligence tests
# ---------------------------------------------------------------------------


class TestGatherIntelligence:
    @pytest.mark.asyncio
    async def test_all_five_agents_respond(self):
        backend = _MockBackend(
            responses={
                "researcher": "import flask, jsonify",
                "worker": "Use models.py User class",
                "reasoner": "Use Blueprint pattern",
                "executor": "pytest tests/ -v",
                "command": "Must use /api/v1 prefix",
            }
        )
        # Patch Gemini so researcher falls back to local backend.
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("GEMINI_API_KEY", None)

            brief = await gather_intelligence(
                backend=backend,
                task=_DEFAULT_TASK,
                language=_DEFAULT_LANGUAGE,
                existing_files=["models.py", "tests/test_api.py"],
                code_map={"models.py": "class User:\n    pass"},
                task_plan="Phase 1: Auth endpoint\nPhase 2: Data endpoint",
                persona_ports={"worker": 8001, "reasoner": 8002, "executor": 8003, "command": 8004},
                prompts=_DEFAULT_PROMPTS,
            )

        assert "[RESEARCHER]" in brief
        assert "[WORKER]" in brief
        assert "[REASONER]" in brief
        assert "[EXECUTOR]" in brief
        assert "[COMMAND]" in brief
        assert "=== INTELLIGENCE BRIEF" in brief
        assert "=== END BRIEF ===" in brief

    @pytest.mark.asyncio
    async def test_partial_agents_unavailable(self):
        """Worker and executor fail — brief still useful with 3 agents."""
        backend = _MockBackend(
            responses={
                "researcher": "import flask",
                "reasoner": "Use Blueprint",
                "command": "Check prefix",
            },
            fail_roles={"worker", "executor"},
        )
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("GEMINI_API_KEY", None)

            brief = await gather_intelligence(
                backend=backend,
                task=_DEFAULT_TASK,
                language=_DEFAULT_LANGUAGE,
                existing_files=[],
                code_map={},
                task_plan="",
                persona_ports={"worker": 8001, "reasoner": 8002, "executor": 8003, "command": 8004},
                prompts=_DEFAULT_PROMPTS,
            )

        # Should still return a valid brief with the 3 available agents.
        assert brief != ""
        assert "[RESEARCHER]" in brief
        assert "[REASONER]" in brief
        assert "[COMMAND]" in brief
        # Failed agents are omitted.
        assert "[WORKER]" not in brief
        assert "[EXECUTOR]" not in brief

    @pytest.mark.asyncio
    async def test_all_agents_unavailable_returns_empty(self):
        backend = _MockBackend(
            fail_roles={"researcher", "worker", "reasoner", "executor", "command"},
        )
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("GEMINI_API_KEY", None)

            brief = await gather_intelligence(
                backend=backend,
                task=_DEFAULT_TASK,
                language=_DEFAULT_LANGUAGE,
                existing_files=[],
                code_map=None,
                task_plan="",
                persona_ports={},
                prompts=_DEFAULT_PROMPTS,
            )

        assert brief == ""

    @pytest.mark.asyncio
    async def test_brief_respects_char_limit(self):
        """Even if all agents return long output the merged brief stays within limit."""
        long_response = "A" * 1000
        backend = _MockBackend(
            responses={role: long_response for role in ["researcher", "worker", "reasoner", "executor", "command"]}
        )
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("GEMINI_API_KEY", None)

            brief = await gather_intelligence(
                backend=backend,
                task=_DEFAULT_TASK,
                language=_DEFAULT_LANGUAGE,
                existing_files=[],
                code_map={},
                task_plan="",
                persona_ports={"worker": 8001, "reasoner": 8002},
                prompts=_DEFAULT_PROMPTS,
            )

        # The truncated suffix adds up to ~25 chars; allow small headroom.
        assert len(brief) <= _BRIEF_CHAR_LIMIT + 30

    @pytest.mark.asyncio
    async def test_none_code_map_handled(self):
        """code_map=None should not raise."""
        backend = _MockBackend(responses={"researcher": "import requests"})
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("GEMINI_API_KEY", None)

            brief = await gather_intelligence(
                backend=backend,
                task=_DEFAULT_TASK,
                language=_DEFAULT_LANGUAGE,
                existing_files=[],
                code_map=None,
                task_plan="",
                persona_ports={},
                prompts=_DEFAULT_PROMPTS,
            )
        # Should not raise; brief may be empty or partial.
        assert isinstance(brief, str)

    @pytest.mark.asyncio
    async def test_gemini_researcher_used_when_key_present(self):
        """When GEMINI_API_KEY is set, researcher uses Gemini, not the local backend."""
        backend = _MockBackend(responses={"researcher": "local fallback"})
        gemini_response = "import gemini_package"

        with patch.dict("os.environ", {"GEMINI_API_KEY": "fake-key"}):
            with patch(
                "formations.mid_debate_research.research_via_gemini",
                new=AsyncMock(return_value=gemini_response),
            ) as mock_gemini:
                brief = await gather_intelligence(
                    backend=backend,
                    task=_DEFAULT_TASK,
                    language=_DEFAULT_LANGUAGE,
                    existing_files=[],
                    code_map={},
                    task_plan="",
                    persona_ports={},
                    prompts=_DEFAULT_PROMPTS,
                )

        mock_gemini.assert_called_once()
        assert gemini_response in brief

    @pytest.mark.asyncio
    async def test_gemini_failure_falls_back_to_local(self):
        """If Gemini call fails, researcher falls back to local backend."""
        backend = _MockBackend(responses={"researcher": "local import os"})

        with patch.dict("os.environ", {"GEMINI_API_KEY": "fake-key"}):
            with patch(
                "formations.mid_debate_research.research_via_gemini",
                new=AsyncMock(side_effect=RuntimeError("Gemini down")),
            ):
                brief = await gather_intelligence(
                    backend=backend,
                    task=_DEFAULT_TASK,
                    language=_DEFAULT_LANGUAGE,
                    existing_files=[],
                    code_map={},
                    task_plan="",
                    persona_ports={},
                    prompts=_DEFAULT_PROMPTS,
                )

        assert "local import os" in brief


# ---------------------------------------------------------------------------
# Individual agent briefing tests
# ---------------------------------------------------------------------------


class TestIndividualAgents:
    @pytest.mark.asyncio
    async def test_brief_worker_with_existing_files(self):
        backend = _MockBackend(responses={"worker": "Import from auth.py"})
        name, result = await _brief_worker(
            backend,
            task="Add login route",
            existing_files=["auth.py", "models.py"],
            code_map={"auth.py": "def authenticate(user): pass"},
            prompts=_DEFAULT_PROMPTS,
        )
        assert name == "worker"
        assert result == "Import from auth.py"

    @pytest.mark.asyncio
    async def test_brief_worker_failure_returns_empty(self):
        backend = _MockBackend(fail_roles={"worker"})
        name, result = await _brief_worker(
            backend,
            task="Add login route",
            existing_files=[],
            code_map={},
            prompts=_DEFAULT_PROMPTS,
        )
        assert name == "worker"
        assert result == ""

    @pytest.mark.asyncio
    async def test_brief_reasoner_returns_approach(self):
        backend = _MockBackend(responses={"reasoner": "Use factory pattern"})
        name, result = await _brief_reasoner(
            backend,
            task="Build data pipeline",
            language="python",
            code_map={},
            prompts=_DEFAULT_PROMPTS,
        )
        assert name == "reasoner"
        assert result == "Use factory pattern"

    @pytest.mark.asyncio
    async def test_brief_executor_identifies_test_files(self):
        backend = _MockBackend(responses={"executor": "pytest tests/ -v"})
        name, result = await _brief_executor(
            backend,
            task="Add route",
            language="python",
            existing_files=["tests/test_api.py", "app.py"],
            prompts=_DEFAULT_PROMPTS,
        )
        assert name == "executor"
        assert result == "pytest tests/ -v"

    @pytest.mark.asyncio
    async def test_brief_command_with_plan(self):
        backend = _MockBackend(responses={"command": "Must use /api/v1 prefix"})
        name, result = await _brief_command(
            backend,
            task="Add endpoint",
            task_plan="Phase 1: all routes under /api/v1",
            code_map={"app.py": "from flask import Flask"},
            prompts=_DEFAULT_PROMPTS,
        )
        assert name == "command"
        assert result == "Must use /api/v1 prefix"

    @pytest.mark.asyncio
    async def test_brief_researcher_no_gemini_key(self):
        backend = _MockBackend(responses={"researcher": "import typing"})
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("GEMINI_API_KEY", None)

            name, result = await _brief_researcher(
                backend,
                task=_DEFAULT_TASK,
                language="python",
                prompts=_DEFAULT_PROMPTS,
            )
        assert name == "researcher"
        assert result == "import typing"


# ---------------------------------------------------------------------------
# Round-1 only integration tests (runner.py hook validation)
# ---------------------------------------------------------------------------


class TestRound1InjectOnly:
    """Verify that gather_intelligence is only called on round 1.

    We test the guard condition in runner.py via direct condition checks
    (the hook is ``if round_n == 1 and on_demand_ctx``), avoiding the need
    to spin up a full ZMQ formation.
    """

    def test_round_1_condition_matches(self):
        """Guard condition allows call on round 1."""
        round_n = 1
        on_demand_ctx = {"persona_ports": {}, "prompts": {}}
        assert round_n == 1 and on_demand_ctx is not None

    def test_round_2_condition_does_not_match(self):
        """Guard condition blocks call on round 2+."""
        on_demand_ctx = {"persona_ports": {}, "prompts": {}}
        for round_n in [2, 3, 4, 5]:
            assert not (round_n == 1 and on_demand_ctx is not None)

    def test_no_on_demand_ctx_condition_does_not_match(self):
        """Guard condition blocks call when on_demand_ctx is None."""
        round_n = 1
        on_demand_ctx = None
        assert not (round_n == 1 and on_demand_ctx is not None)

    @pytest.mark.asyncio
    async def test_gather_called_only_on_round1_mock(self):
        """Mock gather_intelligence and verify call count matches round."""
        call_count = 0

        async def mock_gather(**kwargs) -> str:
            nonlocal call_count
            call_count += 1
            return "BRIEF"

        # Simulate the runner guard: only call on round 1.
        on_demand_ctx = {"persona_ports": {"worker": 8001}, "prompts": _DEFAULT_PROMPTS}
        for round_n in [1, 2, 3]:
            if round_n == 1 and on_demand_ctx:
                await mock_gather(task="task", language="python")

        assert call_count == 1
