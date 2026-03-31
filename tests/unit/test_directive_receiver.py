"""Unit tests for war-room-gh200/command/directive_receiver.py.

ZMQ is not exercised in these tests — we test the Directive / DirectiveResult
dataclasses and the _execute() method directly with project_runner mocked.

Test coverage:
    - test_directive_from_json_full: all fields deserialised correctly
    - test_directive_from_json_defaults: missing optional fields use defaults
    - test_directive_to_json_round_trip: serialise → deserialise preserves data
    - test_directive_result_default_files: files_created defaults to []
    - test_directive_result_to_json: serialised JSON parseable
    - test_execute_pass_result: successful project_runner call -> 'completed'
    - test_execute_fail_result: failing project_runner call -> 'failed'
    - test_execute_exception_returns_failed: exception -> DirectiveResult failed
    - test_execute_sets_formation_env: HEKATON_FORMATION env set from directive
"""

from __future__ import annotations

import json
import os
import sys
import types
from contextlib import contextmanager
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from command.directive_receiver import Directive, DirectiveReceiver, DirectiveResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_project_result(success: bool) -> MagicMock:
    @dataclass
    class FakeTask:
        rounds: int = 2

    r = MagicMock()
    r.success = success
    r.tasks_passed = 2 if success else 0
    r.tasks_failed = 0 if success else 2
    r.total_ms = 400.0
    r.files_created = ["app.py", "test_app.py"]
    r.task_results = [FakeTask(rounds=2)]
    return r


# ---------------------------------------------------------------------------
# Directive dataclass
# ---------------------------------------------------------------------------


class TestDirective:
    def test_from_json_full(self):
        payload = {
            "goal": "Build Flask API",
            "language": "python",
            "formation": "swarm-debate",
            "phase_number": 2,
            "phase_name": "Auth",
            "project_id": "proj-123",
            "max_rounds": 7,
            "budget_remaining_usd": 0.75,
        }
        d = Directive.from_json(json.dumps(payload))
        assert d.goal == "Build Flask API"
        assert d.language == "python"
        assert d.formation == "swarm-debate"
        assert d.phase_number == 2
        assert d.phase_name == "Auth"
        assert d.project_id == "proj-123"
        assert d.max_rounds == 7
        assert abs(d.budget_remaining_usd - 0.75) < 0.001

    def test_from_json_defaults(self):
        payload = {"goal": "Simple task"}
        d = Directive.from_json(json.dumps(payload))
        assert d.language == "python"
        assert d.formation == "precision-strike"
        assert d.phase_number == 0
        assert d.max_rounds == 5

    def test_to_json_round_trip(self):
        d = Directive(
            goal="Build REST API",
            language="go",
            formation="precision-strike",
            phase_number=1,
            phase_name="Core",
        )
        d2 = Directive.from_json(d.to_json())
        assert d2.goal == d.goal
        assert d2.language == d.language
        assert d2.phase_number == d.phase_number

    def test_from_json_ignores_extra_fields(self):
        payload = {"goal": "test", "unknown_field": "ignored"}
        d = Directive.from_json(json.dumps(payload))
        assert d.goal == "test"


# ---------------------------------------------------------------------------
# DirectiveResult dataclass
# ---------------------------------------------------------------------------


class TestDirectiveResult:
    def test_files_created_defaults_to_empty_list(self):
        r = DirectiveResult(phase_number=1, status="completed")
        assert r.files_created == []

    def test_to_json_parseable(self):
        r = DirectiveResult(
            phase_number=2,
            status="completed",
            tasks_passed=3,
            tasks_failed=0,
            total_rounds=6,
            total_ms=1200.0,
            files_created=["app.py"],
        )
        data = json.loads(r.to_json())
        assert data["phase_number"] == 2
        assert data["status"] == "completed"
        assert data["files_created"] == ["app.py"]

    def test_error_field_in_failed_result(self):
        r = DirectiveResult(phase_number=0, status="failed", error="vLLM unreachable")
        data = json.loads(r.to_json())
        assert data["error"] == "vLLM unreachable"


# ---------------------------------------------------------------------------
# DirectiveReceiver._execute
# ---------------------------------------------------------------------------


def _inject_mock_project_runner(run_project_mock) -> types.ModuleType:
    """Inject a fake project_runner module into sys.modules.

    directive_receiver._execute() does 'from project_runner import run_project'
    as a lazy import inside the async function.  Injecting a mock module into
    sys.modules before running the coroutine prevents the real project_runner
    (and all its heavy imports) from loading, keeping tests isolated.

    Returns the mock module so callers can also patch attributes on it.
    """
    mock_module = types.ModuleType("project_runner")
    mock_module.run_project = run_project_mock
    return mock_module


@contextmanager
def _mock_project_runner_ctx(run_project_mock):
    """Inject a fake project_runner module into sys.modules.

    directive_receiver._execute() does 'from project_runner import run_project'
    as a lazy import.  Injecting a mock module prevents the real project_runner
    from loading, keeping tests isolated from the suite's other async tests.

    Also saves/restores HEKATON_FORMATION, which _execute() sets as a side
    effect via os.environ and would otherwise leak into subsequent tests.
    """
    mock_mod = _inject_mock_project_runner(run_project_mock)
    original_mod = sys.modules.get("project_runner")
    original_formation = os.environ.get("HEKATON_FORMATION")
    sys.modules["project_runner"] = mock_mod
    try:
        yield
    finally:
        if original_mod is None:
            sys.modules.pop("project_runner", None)
        else:
            sys.modules["project_runner"] = original_mod
        if original_formation is None:
            os.environ.pop("HEKATON_FORMATION", None)
        else:
            os.environ["HEKATON_FORMATION"] = original_formation


class TestDirectiveReceiverExecute:
    """Tests for DirectiveReceiver._execute().

    Uses @pytest.mark.asyncio so pytest-asyncio manages the event loop,
    preventing interference with other async tests.
    """

    def _make_receiver(self) -> DirectiveReceiver:
        return DirectiveReceiver(
            vllm_host="localhost",
            recv_addr="ipc:///tmp/test_recv.ipc",
            send_addr="ipc:///tmp/test_send.ipc",
        )

    @pytest.mark.asyncio
    async def test_execute_pass_result(self):
        receiver = self._make_receiver()
        directive = Directive(goal="Build Flask API", phase_number=1)
        mock_rp = AsyncMock(return_value=_make_project_result(success=True))
        with _mock_project_runner_ctx(mock_rp):
            result = await receiver._execute(directive)

        assert result.status == "completed"
        assert result.tasks_passed == 2
        assert result.phase_number == 1

    @pytest.mark.asyncio
    async def test_execute_fail_result(self):
        receiver = self._make_receiver()
        directive = Directive(goal="Complex failing task", phase_number=2)
        mock_rp = AsyncMock(return_value=_make_project_result(success=False))
        with _mock_project_runner_ctx(mock_rp):
            result = await receiver._execute(directive)

        assert result.status == "failed"
        assert result.tasks_failed == 2

    @pytest.mark.asyncio
    async def test_execute_exception_returns_failed(self):
        receiver = self._make_receiver()
        directive = Directive(goal="Task that explodes", phase_number=3)
        mock_rp = AsyncMock(side_effect=RuntimeError("Connection timeout"))
        with _mock_project_runner_ctx(mock_rp):
            result = await receiver._execute(directive)

        assert result.status == "failed"
        assert "Connection timeout" in result.error

    @pytest.mark.asyncio
    async def test_execute_sets_formation_env(self):
        receiver = self._make_receiver()
        directive = Directive(goal="Test formation", formation="swarm-debate", phase_number=1)
        captured_env = {}

        async def capture_run(**kwargs):
            captured_env["formation"] = os.environ.get("HEKATON_FORMATION")
            return _make_project_result(success=True)

        mock_rp = AsyncMock(side_effect=capture_run)
        with _mock_project_runner_ctx(mock_rp):
            await receiver._execute(directive)

        assert captured_env.get("formation") == "swarm-debate"

    @pytest.mark.asyncio
    async def test_execute_files_capped_at_20(self):
        """files_created is capped at 20 entries."""
        proj_result = _make_project_result(success=True)
        proj_result.files_created = [f"file_{i}.py" for i in range(50)]

        receiver = self._make_receiver()
        directive = Directive(goal="Many files", phase_number=1)
        mock_rp = AsyncMock(return_value=proj_result)
        with _mock_project_runner_ctx(mock_rp):
            result = await receiver._execute(directive)

        assert len(result.files_created) <= 20
