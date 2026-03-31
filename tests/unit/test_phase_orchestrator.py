"""Unit tests for war-room-gh200/command/phase_orchestrator.py.

project_runner.run_project is mocked throughout — no real LLM or ZMQ
connection is required.  Tests validate phase sequencing, trust escalation,
budget enforcement, error recovery, and result aggregation.

Test coverage:
    - test_budget_state_update: update() accumulates cost and rounds
    - test_budget_state_not_exceeded: under-limit returns (False, "")
    - test_budget_state_cost_exceeded: over max_cost_usd triggers
    - test_budget_state_rounds_exceeded: over max_total_rounds triggers
    - test_budget_state_summary_keys: summary() has expected keys
    - test_trust_level_names: TrustLevel.name() returns correct strings
    - test_phase_result_status: PhaseResult stores status correctly
    - test_orchestrator_result_success_all_complete: success when all phases done
    - test_orchestrator_result_success_partial: not success when any phase failed
    - test_orchestrator_phases_completed_count: counts only 'completed'
    - test_run_single_phase_pass: project_runner PASS -> phase 'completed'
    - test_run_single_phase_fail: project_runner FAIL -> phase 'failed'
    - test_run_budget_exceeded_skips_remaining: budget gate skips phases
    - test_run_a0_auto_approves_without_callback: A0 with no callback auto-approves
    - test_run_a0_denied_skips_phase: A0 callback returns False -> trust_denied
    - test_run_two_consecutive_fails_halts: 2 fails in a row stops orchestration
    - test_trust_escalation_after_3_passes: A0 -> A1 after 3 consecutive passes
    - test_run_exception_marks_phase_failed: exception in run_project -> failed status
    - test_save_and_load_state: state persists/reloads via JSON file
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import types
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from command.phase_orchestrator import (
    BudgetState,
    OrchestratorResult,
    PhaseOrchestrator,
    PhaseResult,
    TrustLevel,
)
from command.spec_parser import Phase, ProjectSpec


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_project_result(success: bool, tasks_passed: int = 1, tasks_failed: int = 0) -> Any:
    """Build a minimal mock ProjectResult compatible with PhaseOrchestrator."""

    @dataclass
    class FakeTaskResult:
        rounds: int = 2

    result = MagicMock()
    result.success = success
    result.tasks_passed = tasks_passed
    result.tasks_failed = tasks_failed
    result.total_ms = 500.0
    result.files_created = ["main.py"]
    result.task_results = [FakeTaskResult(rounds=2)]
    return result


def _make_spec(phase_count: int = 2) -> ProjectSpec:
    phases = [
        Phase(
            number=i + 1,
            name=f"Phase {i + 1}",
            description=f"Description {i + 1}",
            formation="precision-strike",
            tasks=[f"Task {i+1}.1 with enough length", f"Task {i+1}.2 with enough length"],
        )
        for i in range(phase_count)
    ]
    return ProjectSpec(mission="Build test app", language="python", phases=phases)


# ---------------------------------------------------------------------------
# BudgetState
# ---------------------------------------------------------------------------


class TestBudgetState:
    def test_update_accumulates_rounds(self):
        b = BudgetState()
        b.update(rounds=5)
        b.update(rounds=3)
        assert b.total_rounds == 8

    def test_update_accumulates_cost(self):
        b = BudgetState(max_cost_usd=5.0)
        b.update(cost=0.25)
        b.update(cost=0.50)
        assert abs(b.cost_usd - 0.75) < 0.001

    def test_not_exceeded_when_under_limit(self):
        b = BudgetState(max_cost_usd=1.0, max_total_rounds=100)
        exceeded, reason = b.is_exceeded()
        assert not exceeded
        assert reason == ""

    def test_cost_exceeded(self):
        b = BudgetState(max_cost_usd=0.50)
        b.update(cost=0.60)
        exceeded, reason = b.is_exceeded()
        assert exceeded
        assert "Cost" in reason

    def test_rounds_exceeded(self):
        b = BudgetState(max_total_rounds=10)
        b.update(rounds=11)
        exceeded, reason = b.is_exceeded()
        assert exceeded
        assert "Rounds" in reason

    def test_summary_has_expected_keys(self):
        b = BudgetState()
        s = b.summary()
        assert "cost_usd" in s
        assert "runtime_minutes" in s
        assert "total_rounds" in s
        assert "budget_remaining_usd" in s


# ---------------------------------------------------------------------------
# TrustLevel
# ---------------------------------------------------------------------------


class TestTrustLevel:
    def test_name_a0(self):
        assert TrustLevel.name(0) == "Manual"

    def test_name_a4(self):
        assert TrustLevel.name(4) == "Autonomous"

    def test_name_unknown(self):
        assert "Unknown" in TrustLevel.name(99)

    def test_constants(self):
        assert TrustLevel.A0 == 0
        assert TrustLevel.A4 == 4


# ---------------------------------------------------------------------------
# PhaseResult / OrchestratorResult
# ---------------------------------------------------------------------------


class TestOrchestratorResult:
    def test_success_all_completed(self):
        r = OrchestratorResult(
            mission="X", language="python",
            phase_results=[
                PhaseResult(phase_number=1, phase_name="A", status="completed"),
                PhaseResult(phase_number=2, phase_name="B", status="completed"),
            ],
        )
        assert r.success is True

    def test_success_partial(self):
        r = OrchestratorResult(
            mission="X", language="python",
            phase_results=[
                PhaseResult(phase_number=1, phase_name="A", status="completed"),
                PhaseResult(phase_number=2, phase_name="B", status="failed"),
            ],
        )
        assert r.success is False

    def test_phases_completed_count(self):
        r = OrchestratorResult(
            mission="X", language="python",
            phase_results=[
                PhaseResult(phase_number=1, phase_name="A", status="completed"),
                PhaseResult(phase_number=2, phase_name="B", status="failed"),
                PhaseResult(phase_number=3, phase_name="C", status="completed"),
            ],
        )
        assert r.phases_completed == 2


# ---------------------------------------------------------------------------
# sys.modules isolation helper
# ---------------------------------------------------------------------------


@contextmanager
def _mock_project_runner(run_project_mock):
    """Context manager that injects a fake project_runner into sys.modules.

    phase_orchestrator.run() does 'from project_runner import run_project' as
    a lazy import inside the async loop.  Pre-injecting a mock module prevents
    the real project_runner (and all its heavy dependencies) from being loaded,
    keeping tests fully isolated and not corrupting module state for later tests.

    Also saves/restores HEKATON_FORMATION env var, which PhaseOrchestrator.run()
    sets as a side effect and which would otherwise affect subsequent test runs.
    """
    mock_mod = types.ModuleType("project_runner")
    mock_mod.run_project = run_project_mock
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
        # Restore the env var to its pre-test state
        if original_formation is None:
            os.environ.pop("HEKATON_FORMATION", None)
        else:
            os.environ["HEKATON_FORMATION"] = original_formation


# ---------------------------------------------------------------------------
# PhaseOrchestrator.run — async tests
# ---------------------------------------------------------------------------


class TestPhaseOrchestratorRun:
    """Async tests for PhaseOrchestrator.run().

    Uses @pytest.mark.asyncio so pytest-asyncio manages the event loop,
    avoiding interference with other async tests in the suite.
    """

    @pytest.fixture
    def passing_result(self):
        return _make_project_result(success=True, tasks_passed=2)

    @pytest.fixture
    def failing_result(self):
        return _make_project_result(success=False, tasks_passed=0, tasks_failed=2)

    @pytest.mark.asyncio
    async def test_run_single_phase_pass(self, passing_result):
        spec = _make_spec(phase_count=1)
        orch = PhaseOrchestrator(spec, vllm_host="localhost", trust_level=TrustLevel.A1)

        mock_rp = AsyncMock(return_value=passing_result)
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        assert result.phases_completed == 1
        assert result.success is True

    @pytest.mark.asyncio
    async def test_run_single_phase_fail(self, failing_result):
        spec = _make_spec(phase_count=1)
        orch = PhaseOrchestrator(spec, vllm_host="localhost", trust_level=TrustLevel.A1)

        mock_rp = AsyncMock(return_value=failing_result)
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        assert result.phases_completed == 0
        assert not result.success

    @pytest.mark.asyncio
    async def test_run_budget_exceeded_skips_remaining(self, passing_result):
        spec = _make_spec(phase_count=3)
        budget = BudgetState(max_total_rounds=0)  # Already exceeded
        budget.update(rounds=1)  # Push over limit
        orch = PhaseOrchestrator(spec, trust_level=TrustLevel.A1, budget=budget)

        mock_rp = AsyncMock(return_value=passing_result)
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        # All phases should be budget_exceeded, none completed
        assert all(pr.status == "budget_exceeded" for pr in result.phase_results)
        assert result.phases_completed == 0

    @pytest.mark.asyncio
    async def test_run_a0_auto_approves_without_callback(self, passing_result):
        """A0 mode with no callback auto-approves (default behavior for testing)."""
        spec = _make_spec(phase_count=1)
        orch = PhaseOrchestrator(spec, trust_level=TrustLevel.A0, approval_callback=None)

        mock_rp = AsyncMock(return_value=passing_result)
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        assert result.phases_completed == 1

    @pytest.mark.asyncio
    async def test_run_a0_denied_skips_phase(self, passing_result):
        """A0 callback returning False -> phase status = trust_denied."""
        spec = _make_spec(phase_count=1)

        async def deny(_phase):
            return False

        orch = PhaseOrchestrator(spec, trust_level=TrustLevel.A0, approval_callback=deny)

        mock_rp = AsyncMock(return_value=passing_result)
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        assert result.phase_results[0].status == "trust_denied"

    @pytest.mark.asyncio
    async def test_run_two_consecutive_fails_halts(self):
        """Two consecutive exceptions from run_project stop orchestration early.

        The orchestrator's halt logic is in the except block: after 2 consecutive
        exceptions it breaks the loop, so fewer than 4 phases are recorded.
        """
        spec = _make_spec(phase_count=4)
        orch = PhaseOrchestrator(spec, trust_level=TrustLevel.A1)

        mock_rp = AsyncMock(side_effect=RuntimeError("vLLM crashed"))
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        # Should stop after 2 exceptions, not run all 4 phases
        assert len(result.phase_results) < 4
        assert all(pr.status == "failed" for pr in result.phase_results)

    @pytest.mark.asyncio
    async def test_run_exception_marks_phase_failed(self):
        """Exception from run_project results in phase status 'failed'."""
        spec = _make_spec(phase_count=1)
        orch = PhaseOrchestrator(spec, trust_level=TrustLevel.A1)

        mock_rp = AsyncMock(side_effect=RuntimeError("vLLM connection failed"))
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        assert result.phase_results[0].status == "failed"

    @pytest.mark.asyncio
    async def test_trust_escalation_after_3_passes(self, passing_result):
        """3 consecutive PASS phases escalate trust from A0 to A1."""
        spec = _make_spec(phase_count=4)
        orch = PhaseOrchestrator(spec, trust_level=TrustLevel.A0)

        mock_rp = AsyncMock(return_value=passing_result)
        with _mock_project_runner(mock_rp):
            result = await orch.run()

        # Trust should have escalated
        assert result.trust_level >= TrustLevel.A1


# ---------------------------------------------------------------------------
# save_state / load_state
# ---------------------------------------------------------------------------


class TestSaveLoadState:
    def test_save_and_load_round_trip(self):
        spec = _make_spec(phase_count=2)
        orch = PhaseOrchestrator(spec, vllm_host="gh200", trust_level=TrustLevel.A2)
        orch._consecutive_passes = 3
        orch._consecutive_fails = 0

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            path = f.name

        try:
            orch.save_state(path)

            loaded = PhaseOrchestrator.load_state(path, vllm_host="gh200")
            assert loaded.spec.mission == "Build test app"
            assert loaded.trust_level == TrustLevel.A2
            assert loaded._consecutive_passes == 3
            assert loaded.vllm_host == "gh200"
        finally:
            os.unlink(path)

    def test_save_state_json_valid(self):
        spec = _make_spec(phase_count=1)
        orch = PhaseOrchestrator(spec)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            path = f.name

        try:
            orch.save_state(path)
            with open(path) as f:
                data = json.load(f)
            assert "spec" in data
            assert "trust_level" in data
        finally:
            os.unlink(path)
