"""Unit tests for the planning swarm (planning_swarm.py).

Verifies:
- PlanningBudget tracks Gemini and local calls.
- DISCOVER phase: 10 parallel Gemini queries, partial failures, no API key.
- DEBATE phase: multi-round refinement, early termination, degraded modes.
- SCAFFOLD phase: Sapper stub generation, parallel review, revision pass.
- run_planning_swarm end-to-end orchestration.
- _parse_skeleton extracts files from Sapper output.
- _format_knowledge_base truncation and filtering.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, patch

import pytest

import formations.planning_swarm as planning_swarm_mod
from formations.planning_swarm import (
    PlanningBudget,
    PlanningResult,
    _DISCOVER_FOCUS,
    _KB_CHAR_LIMIT,
    _APPROVE_PATTERNS,
    _discover_query,
    _format_knowledge_base,
    _parse_skeleton,
    run_debate,
    run_discover,
    run_planning_swarm,
    run_scaffold,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _MockBackend:
    """Mock InferenceBackend that returns pre-configured responses."""

    def __init__(
        self,
        responses: dict[str, str] | None = None,
        fail_roles: set[str] | None = None,
    ):
        self._responses = responses or {}
        self._fail_roles = fail_roles or set()
        self.calls: list[tuple] = []

    async def generate(
        self,
        persona: str,
        system_prompt: str,
        user_msg: str,
        max_tokens: int = 1024,
    ) -> str:
        self.calls.append((persona, system_prompt, user_msg))
        if persona in self._fail_roles:
            raise RuntimeError(f"Simulated failure for {persona}")
        return self._responses.get(persona, f"Response from {persona}")


_DEFAULT_GOAL = "Build a Flask REST API with user authentication and tests"
_DEFAULT_LANGUAGE = "python"
_DEFAULT_PROMPTS = {
    "architect": "You are the Architect.",
    "sapper": "You are the Sapper.",
    "auditor": "You are the Auditor.",
    "command": "You are the Command agent.",
    "worker": "You are the Worker.",
    "reasoner": "You are the Reasoner.",
    "executor": "You are the Executor.",
    "researcher": "You are the Researcher.",
    "sapper_2": "You are Sapper 2.",
    "auditor_2": "You are Auditor 2.",
}

_ALL_ROLES = set(_DEFAULT_PROMPTS.keys())

_FORMAT_B_OUTPUT = (
    "PROJECT: flask-auth-api\n"
    "LANGUAGE: python\n"
    "DESCRIPTION: REST API with user auth\n"
    "TASK_COUNT: 3\n\n"
    "TASK 1: Database Models\n"
    "DESCRIPTION: Create User model with SQLAlchemy\n"
    "FILES: models.py\n"
    "DEPENDS_ON: none\n"
    "FILES_PRODUCED: models.py\n"
    "TEST_CMD: python -m pytest tests/test_models.py -v\n\n"
    "TASK 2: Auth Endpoints\n"
    "DESCRIPTION: Create login/register endpoints\n"
    "FILES: app.py\n"
    "DEPENDS_ON: 1\n"
    "FILES_PRODUCED: app.py\n"
    "TEST_CMD: python -m pytest tests/test_auth.py -v\n\n"
    "TASK 3: Integration Tests\n"
    "DESCRIPTION: Full test suite\n"
    "FILES: tests/test_integration.py\n"
    "DEPENDS_ON: 1, 2\n"
    "FILES_PRODUCED: tests/test_integration.py\n"
    "TEST_CMD: python -m pytest tests/ -v\n\n"
    "INTEGRATION_TEST: python -m pytest tests/ -v\n"
    "TEST_COMMAND: python -m pytest tests/ -v\n"
)

_SKELETON_OUTPUT = (
    "--- FILE: models.py ---\n"
    "```python\n"
    "from flask_sqlalchemy import SQLAlchemy\n\n"
    "db = SQLAlchemy()\n\n"
    "class User(db.Model):\n"
    "    id = db.Column(db.Integer, primary_key=True)\n"
    "    username = db.Column(db.String(80))\n"
    "    password_hash = db.Column(db.String(128))\n\n"
    "    def set_password(self, password: str) -> None:\n"
    "        pass\n\n"
    "    def check_password(self, password: str) -> bool:\n"
    "        pass\n"
    "```\n\n"
    "--- FILE: app.py ---\n"
    "```python\n"
    "from flask import Flask\n\n"
    "def create_app() -> Flask:\n"
    "    pass\n"
    "```\n"
)


# ---------------------------------------------------------------------------
# PlanningBudget tests
# ---------------------------------------------------------------------------


class TestPlanningBudget:
    def test_default_values(self):
        b = PlanningBudget()
        assert b.gemini_calls == 0
        assert b.local_calls == 0
        assert b.total_latency_ms == 0.0

    def test_increment_gemini(self):
        b = PlanningBudget()
        b.gemini_calls += 5
        assert b.gemini_calls == 5

    def test_increment_local(self):
        b = PlanningBudget()
        b.local_calls += 10
        assert b.local_calls == 10

    def test_latency_tracking(self):
        b = PlanningBudget()
        b.total_latency_ms = 1234.5
        assert b.total_latency_ms == 1234.5


# ---------------------------------------------------------------------------
# _parse_skeleton tests
# ---------------------------------------------------------------------------


class TestParseSkeleton:
    def test_parse_two_files(self):
        result = _parse_skeleton(_SKELETON_OUTPUT)
        assert len(result) == 2
        assert "models.py" in result
        assert "app.py" in result
        assert "class User" in result["models.py"]
        assert "def create_app" in result["app.py"]

    def test_parse_empty_input(self):
        assert _parse_skeleton("") == {}

    def test_parse_no_file_markers(self):
        assert _parse_skeleton("just some code") == {}

    def test_parse_single_file(self):
        text = "--- FILE: main.py ---\n```\nprint('hello')\n```\n"
        result = _parse_skeleton(text)
        assert len(result) == 1
        assert "main.py" in result
        assert "print" in result["main.py"]

    def test_parse_file_without_code_fences(self):
        text = "--- FILE: main.py ---\nprint('hello')\n"
        result = _parse_skeleton(text)
        assert len(result) == 1
        assert "print" in result["main.py"]

    def test_parse_rejects_path_traversal(self):
        text = "--- FILE: ../../etc/passwd ---\n```\nmalicious\n```\n"
        result = _parse_skeleton(text)
        assert result == {}

    def test_parse_rejects_absolute_path(self):
        text = "--- FILE: /etc/cron.d/backdoor ---\n```\nmalicious\n```\n"
        result = _parse_skeleton(text)
        assert result == {}


# ---------------------------------------------------------------------------
# _format_knowledge_base tests
# ---------------------------------------------------------------------------


class TestFormatKnowledgeBase:
    def test_format_full_kb(self):
        kb = {"architect": "Use Flask blueprints", "sapper": "Use SQLAlchemy ORM"}
        result = _format_knowledge_base(kb)
        assert "KNOWLEDGE BASE" in result
        assert "[ARCHITECT]" in result
        assert "[SAPPER]" in result
        assert "Flask blueprints" in result

    def test_format_empty_kb(self):
        assert _format_knowledge_base({}) == ""

    def test_format_filters_empty_entries(self):
        kb = {"architect": "Use Flask", "sapper": "", "auditor": "   "}
        result = _format_knowledge_base(kb)
        assert "[ARCHITECT]" in result
        assert "[SAPPER]" not in result
        assert "[AUDITOR]" not in result

    def test_format_truncation(self):
        kb = {"role": "x" * (_KB_CHAR_LIMIT + 1000)}
        result = _format_knowledge_base(kb)
        assert len(result) <= _KB_CHAR_LIMIT + 50  # slack for truncation marker
        assert "truncated" in result


# ---------------------------------------------------------------------------
# DISCOVER phase tests
# ---------------------------------------------------------------------------


class TestDiscover:
    @pytest.mark.asyncio
    async def test_discover_all_succeed(self):
        """All 10 Gemini queries return results."""
        async def mock_gemini(query, api_key=None):
            return f"Research for: {query[:50]}"

        budget = PlanningBudget()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            planning_swarm_mod._research_via_gemini = AsyncMock(side_effect=mock_gemini)
            try:
                kb = await run_discover(_DEFAULT_GOAL, _DEFAULT_LANGUAGE, budget)
            finally:
                planning_swarm_mod._research_via_gemini = None

        assert len(kb) == 10
        assert budget.gemini_calls == 10
        assert all(v.strip() for v in kb.values())

    @pytest.mark.asyncio
    async def test_discover_partial_failure(self):
        """Some Gemini queries fail — KB has fewer entries."""
        call_count = 0

        async def mock_gemini(query, api_key=None):
            nonlocal call_count
            call_count += 1
            if call_count <= 5:
                return f"Research result {call_count}"
            raise RuntimeError("Simulated Gemini failure")

        budget = PlanningBudget()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            planning_swarm_mod._research_via_gemini = AsyncMock(side_effect=mock_gemini)
            try:
                kb = await run_discover(_DEFAULT_GOAL, _DEFAULT_LANGUAGE, budget)
            finally:
                planning_swarm_mod._research_via_gemini = None

        # Some entries will be empty due to failures
        successful = sum(1 for v in kb.values() if v.strip())
        assert successful >= 1  # At least some should succeed
        assert budget.gemini_calls == 10

    @pytest.mark.asyncio
    async def test_discover_no_api_key(self):
        """No GEMINI_API_KEY → skip discovery entirely."""
        budget = PlanningBudget()
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            os.environ.pop("GEMINI_API_KEY", None)
            kb = await run_discover(_DEFAULT_GOAL, _DEFAULT_LANGUAGE, budget)

        assert kb == {}
        assert budget.gemini_calls == 0

    @pytest.mark.asyncio
    async def test_discover_query_includes_goal(self):
        """Each query includes the project goal and role focus."""
        captured_queries = []

        async def mock_gemini(query, api_key=None):
            captured_queries.append(query)
            return "result"

        budget = PlanningBudget()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            planning_swarm_mod._research_via_gemini = AsyncMock(side_effect=mock_gemini)
            try:
                await run_discover("Build a pinball game", "python", budget)
            finally:
                planning_swarm_mod._research_via_gemini = None

        assert len(captured_queries) == 10
        # Every query should mention the goal
        for q in captured_queries:
            assert "pinball" in q.lower()

    @pytest.mark.asyncio
    async def test_discover_all_fail(self):
        """All Gemini queries fail — empty KB returned."""
        budget = PlanningBudget()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            planning_swarm_mod._research_via_gemini = AsyncMock(
                side_effect=RuntimeError("timeout"),
            )
            try:
                kb = await run_discover(_DEFAULT_GOAL, _DEFAULT_LANGUAGE, budget)
            finally:
                planning_swarm_mod._research_via_gemini = None

        successful = sum(1 for v in kb.values() if v.strip())
        assert successful == 0


# ---------------------------------------------------------------------------
# DEBATE phase tests
# ---------------------------------------------------------------------------


class TestDebate:
    @pytest.mark.asyncio
    async def test_debate_full_3_rounds(self):
        """Full 3-round debate with architect + auditor + reasoner."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "ISSUE 1: Missing validation in Task 2",
            "reasoner": "Algorithm for password hashing should use bcrypt",
            "command": "TASK 1: SIMPLE\nTASK 2: COMPLEX\nTASK 3: SIMPLE",
            "worker": "APPROVED - all packages available",
        })
        budget = PlanningBudget()
        kb = {"architect": "Use Flask blueprints"}

        arch_output, cmd_routing, rounds = await run_debate(
            _DEFAULT_GOAL, _DEFAULT_LANGUAGE, kb,
            backend, _ALL_ROLES, _DEFAULT_PROMPTS, budget,
        )

        assert "PROJECT" in arch_output or "TASK" in arch_output
        assert budget.local_calls > 0
        assert rounds >= 1
        # Architect should be called at least once
        arch_calls = [c for c in backend.calls if c[0] == "architect"]
        assert len(arch_calls) >= 1

    @pytest.mark.asyncio
    async def test_debate_early_termination(self):
        """Auditor approves in round 1 → skip remaining rounds."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED - well-structured plan, no issues found",
            "command": "TASK 1: SIMPLE\nTASK 2: COMPLEX",
        })
        budget = PlanningBudget()

        arch_output, cmd_routing, rounds = await run_debate(
            _DEFAULT_GOAL, _DEFAULT_LANGUAGE, {},
            backend, {"architect", "auditor", "command"}, _DEFAULT_PROMPTS, budget,
        )

        assert arch_output
        assert rounds == 1
        # Should terminate early — fewer architect calls than max_rounds
        arch_calls = [c for c in backend.calls if c[0] == "architect"]
        assert len(arch_calls) == 1  # Only round 1

    @pytest.mark.asyncio
    async def test_debate_architect_only(self):
        """No reviewers → single-shot Architect output."""
        backend = _MockBackend(responses={"architect": _FORMAT_B_OUTPUT})
        budget = PlanningBudget()

        arch_output, cmd_routing, rounds = await run_debate(
            _DEFAULT_GOAL, _DEFAULT_LANGUAGE, {},
            backend, {"architect"}, _DEFAULT_PROMPTS, budget,
        )

        assert arch_output == _FORMAT_B_OUTPUT
        assert cmd_routing == ""
        assert rounds == 1
        # Only one architect call (no critics to prompt revision)
        assert len(backend.calls) == 1

    @pytest.mark.asyncio
    async def test_debate_with_knowledge_base(self):
        """Knowledge base is included in Architect's prompt."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED",
        })
        budget = PlanningBudget()
        kb = {"architect": "Use Flask-Login for auth", "worker": "Install bcrypt"}

        arch_output, _, _ = await run_debate(
            _DEFAULT_GOAL, _DEFAULT_LANGUAGE, kb,
            backend, {"architect", "auditor"}, _DEFAULT_PROMPTS, budget,
        )

        # Check that the architect's user message includes KB content
        arch_call = backend.calls[0]
        assert "Flask-Login" in arch_call[2] or "KNOWLEDGE BASE" in arch_call[2]

    @pytest.mark.asyncio
    async def test_debate_architect_failure(self):
        """Architect failure raises exception (no fallback at debate level)."""
        backend = _MockBackend(fail_roles={"architect"})
        budget = PlanningBudget()

        # run_debate should break out of the loop on architect failure
        arch_output, _, rounds = await run_debate(
            _DEFAULT_GOAL, _DEFAULT_LANGUAGE, {},
            backend, {"architect"}, _DEFAULT_PROMPTS, budget,
        )
        # When architect fails, arch_output should be empty
        assert arch_output == ""
        assert rounds == 0

    @pytest.mark.asyncio
    async def test_debate_command_routing_returned(self):
        """Command routing output is returned alongside arch_output."""
        routing = "TASK 1: SIMPLE - basic model\nTASK 2: COMPLEX - JWT auth"
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED",
            "command": routing,
        })
        budget = PlanningBudget()

        _, cmd_routing, _ = await run_debate(
            _DEFAULT_GOAL, _DEFAULT_LANGUAGE, {},
            backend, {"architect", "auditor", "command"}, _DEFAULT_PROMPTS, budget,
        )

        assert "SIMPLE" in cmd_routing
        assert "COMPLEX" in cmd_routing


# ---------------------------------------------------------------------------
# SCAFFOLD phase tests
# ---------------------------------------------------------------------------


class TestScaffold:
    @pytest.mark.asyncio
    async def test_scaffold_produces_files(self):
        """Sapper generates skeleton, reviewers approve."""
        backend = _MockBackend(responses={
            "sapper": _SKELETON_OUTPUT,
            "auditor": "APPROVED",
            "worker": "APPROVED",
            "reasoner": "APPROVED",
            "command": "APPROVED",
        })
        budget = PlanningBudget()

        skeleton = await run_scaffold(
            _FORMAT_B_OUTPUT, _DEFAULT_LANGUAGE,
            backend, _ALL_ROLES, _DEFAULT_PROMPTS, budget,
        )

        assert len(skeleton) == 2
        assert "models.py" in skeleton
        assert "app.py" in skeleton

    @pytest.mark.asyncio
    async def test_scaffold_with_flags_triggers_revision(self):
        """Reviewer flags → Sapper gets one revision pass."""
        sapper_call_count = 0
        original_generate = None

        class _RevisionBackend:
            def __init__(self):
                self.calls = []

            async def generate(self, persona, system_prompt, user_msg, max_tokens=1024):
                nonlocal sapper_call_count
                self.calls.append((persona, system_prompt, user_msg))
                if persona == "sapper":
                    sapper_call_count += 1
                    return _SKELETON_OUTPUT
                if persona == "auditor":
                    return "FLAG: Missing __init__.py"
                return "APPROVED"

        backend = _RevisionBackend()
        budget = PlanningBudget()

        skeleton = await run_scaffold(
            _FORMAT_B_OUTPUT, _DEFAULT_LANGUAGE,
            backend, {"sapper", "auditor", "worker"}, _DEFAULT_PROMPTS, budget,
        )

        # Sapper should be called twice (original + revision)
        assert sapper_call_count == 2
        assert len(skeleton) >= 1  # Should still produce output

    @pytest.mark.asyncio
    async def test_scaffold_no_sapper(self):
        """No sapper available → empty skeleton."""
        backend = _MockBackend()
        budget = PlanningBudget()

        skeleton = await run_scaffold(
            _FORMAT_B_OUTPUT, _DEFAULT_LANGUAGE,
            backend, {"auditor", "worker"}, _DEFAULT_PROMPTS, budget,
        )

        assert skeleton == {}

    @pytest.mark.asyncio
    async def test_scaffold_sapper_failure(self):
        """Sapper generation fails → empty skeleton."""
        backend = _MockBackend(fail_roles={"sapper"})
        budget = PlanningBudget()

        skeleton = await run_scaffold(
            _FORMAT_B_OUTPUT, _DEFAULT_LANGUAGE,
            backend, {"sapper", "auditor"}, _DEFAULT_PROMPTS, budget,
        )

        assert skeleton == {}

    @pytest.mark.asyncio
    async def test_scaffold_many_flags_skips_revision(self):
        """4+ reviewer flags → skip revision, return original skeleton."""
        sapper_call_count = 0

        class _ManyFlagsBackend:
            def __init__(self):
                self.calls = []

            async def generate(self, persona, system_prompt, user_msg, max_tokens=1024):
                nonlocal sapper_call_count
                self.calls.append((persona, system_prompt, user_msg))
                if persona == "sapper":
                    sapper_call_count += 1
                    return _SKELETON_OUTPUT
                return "FLAG: issue found"

        backend = _ManyFlagsBackend()
        budget = PlanningBudget()

        skeleton = await run_scaffold(
            _FORMAT_B_OUTPUT, _DEFAULT_LANGUAGE,
            backend, {"sapper", "auditor", "worker", "reasoner", "command"},
            _DEFAULT_PROMPTS, budget,
        )

        # Sapper called only once (no revision when >3 flags)
        assert sapper_call_count == 1
        assert len(skeleton) >= 1

    @pytest.mark.asyncio
    async def test_scaffold_invalid_skeleton_output(self):
        """Sapper output has no file markers → empty skeleton."""
        backend = _MockBackend(responses={"sapper": "Here is some code without markers"})
        budget = PlanningBudget()

        skeleton = await run_scaffold(
            _FORMAT_B_OUTPUT, _DEFAULT_LANGUAGE,
            backend, {"sapper"}, _DEFAULT_PROMPTS, budget,
        )

        assert skeleton == {}


# ---------------------------------------------------------------------------
# run_planning_swarm end-to-end tests
# ---------------------------------------------------------------------------


class TestRunPlanningSwarm:
    @pytest.mark.asyncio
    async def test_full_pipeline(self):
        """Full pipeline: discover → debate → scaffold → PlanningResult."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED",
            "command": "TASK 1: SIMPLE",
            "sapper": _SKELETON_OUTPUT,
            "worker": "APPROVED",
            "reasoner": "APPROVED",
        })

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            planning_swarm_mod._research_via_gemini = AsyncMock(
                return_value="Use Flask-Login for auth",
            )
            try:
                result = await run_planning_swarm(
                    _DEFAULT_GOAL, _DEFAULT_LANGUAGE,
                    backend, _ALL_ROLES, _DEFAULT_PROMPTS,
                )
            finally:
                planning_swarm_mod._research_via_gemini = None

        assert isinstance(result, PlanningResult)
        assert "PROJECT" in result.arch_output
        assert result.discover_roles == 10
        assert result.total_ms > 0
        assert len(result.skeleton) >= 1

    @pytest.mark.asyncio
    async def test_pipeline_no_gemini(self):
        """No Gemini key → debate-only, no discover."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED",
            "sapper": _SKELETON_OUTPUT,
        })

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            os.environ.pop("GEMINI_API_KEY", None)
            result = await run_planning_swarm(
                _DEFAULT_GOAL, _DEFAULT_LANGUAGE,
                backend, _ALL_ROLES, _DEFAULT_PROMPTS,
            )

        assert isinstance(result, PlanningResult)
        assert result.discover_roles == 0
        assert "PROJECT" in result.arch_output

    @pytest.mark.asyncio
    async def test_pipeline_minimal_formation(self):
        """Formation A (3 models) → debate with architect+auditor only."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED",
            "sapper": _SKELETON_OUTPUT,
        })

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            os.environ.pop("GEMINI_API_KEY", None)
            result = await run_planning_swarm(
                _DEFAULT_GOAL, _DEFAULT_LANGUAGE,
                backend, {"architect", "sapper", "auditor"}, _DEFAULT_PROMPTS,
            )

        assert isinstance(result, PlanningResult)
        assert result.arch_output

    @pytest.mark.asyncio
    async def test_result_parseable_by_architect_parser(self):
        """PlanningResult.arch_output is parseable by parse_architect_project."""
        backend = _MockBackend(responses={
            "architect": _FORMAT_B_OUTPUT,
            "auditor": "APPROVED",
        })

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            os.environ.pop("GEMINI_API_KEY", None)
            result = await run_planning_swarm(
                _DEFAULT_GOAL, _DEFAULT_LANGUAGE,
                backend, {"architect", "auditor"}, _DEFAULT_PROMPTS,
            )

        # Import the parser from project_runner
        try:
            from project_runner import parse_architect_project
        except ImportError:
            pytest.skip("project_runner not importable in test env")

        parsed = parse_architect_project(result.arch_output)
        assert len(parsed["tasks"]) >= 1
        assert parsed["project_name"]

    @pytest.mark.asyncio
    async def test_scaffold_failure_still_returns_result(self):
        """Scaffold failure → result has empty skeleton but valid arch_output."""
        backend = _MockBackend(
            responses={
                "architect": _FORMAT_B_OUTPUT,
                "auditor": "APPROVED",
            },
            fail_roles={"sapper"},
        )

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            os.environ.pop("GEMINI_API_KEY", None)
            result = await run_planning_swarm(
                _DEFAULT_GOAL, _DEFAULT_LANGUAGE,
                backend, {"architect", "auditor", "sapper"}, _DEFAULT_PROMPTS,
            )

        assert result.arch_output
        assert result.skeleton == {}


# ---------------------------------------------------------------------------
# Approve pattern tests
# ---------------------------------------------------------------------------


class TestApprovePatterns:
    def test_approved(self):
        assert _APPROVE_PATTERNS.search("APPROVED - looks great")

    def test_no_issues(self):
        assert _APPROVE_PATTERNS.search("No issues found with this plan")

    def test_looks_good(self):
        assert _APPROVE_PATTERNS.search("Looks good overall")

    def test_with_issues(self):
        # Should NOT match when there's a clear issue
        text = "ISSUE 1: Missing error handling"
        # The pattern itself might match "LOOKS GOOD" but the debate logic
        # also checks for "ISSUE" — this test just validates the regex
        assert not _APPROVE_PATTERNS.search(text)
