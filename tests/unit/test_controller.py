"""Unit tests for war-room-gh200/self_improve/controller.py."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from self_improve.controller import EvolutionController, EvolutionResult
from self_improve.degenerate import CheckResult, DegenerateReport
from self_improve.prompt_gen import CandidatePrompt
from self_improve.staging import CandidateEvaluation, StagingResult, StagingTask
from self_improve.trajectory import FailureCategory, TrajectoryRecord


# ---------------------------------------------------------------------------
# EvolutionResult
# ---------------------------------------------------------------------------


class TestEvolutionResult:
    def test_not_improved(self):
        r = EvolutionResult(persona="sapper", triggered=False, reason="not needed")
        assert not r.improved
        assert "NOT TRIGGERED" in r.summary()

    def test_improved(self):
        r = EvolutionResult(
            persona="sapper",
            triggered=True,
            reason="promoted",
            promoted_version=5,
            candidates_generated=2,
            candidates_screened=1,
            candidates_staged=1,
            baseline_pass_rate=0.5,
            best_candidate_pass_rate=0.7,
        )
        assert r.improved
        assert "IMPROVED" in r.summary()
        assert "v5" in r.summary()

    def test_rolled_back(self):
        r = EvolutionResult(
            persona="sapper",
            triggered=True,
            reason="degraded",
            rolled_back=True,
        )
        assert "ROLLED BACK" in r.summary()

    def test_with_errors(self):
        r = EvolutionResult(
            persona="sapper",
            triggered=True,
            reason="partial",
            errors=["API timeout", "DB error"],
        )
        assert "API timeout" in r.summary()


# ---------------------------------------------------------------------------
# Helpers for building mocks
# ---------------------------------------------------------------------------


def _mock_version(version=1, prompt_text="Prompt v1", staging_pass_rate=0.5, status="active"):
    v = MagicMock()
    v.version = version
    v.prompt_text = prompt_text
    v.staging_pass_rate = staging_pass_rate
    v.production_pass_rate = None
    v.production_missions = 0
    v.status = status
    return v


def _make_trajectories(n_fail=3, n_pass=2):
    trajectories = []
    for i in range(n_fail):
        trajectories.append(
            TrajectoryRecord(
                mission_id=f"fail-{i}",
                target=f"t{i}",
                target_type="python-app",
                mode="debate",
                verdict="FAIL",
                final_score=0.3,
                rounds_taken=5,
                runtime_seconds=60,
                failure_category=FailureCategory.IMPORT,
                blame_persona="sapper",
                blame_reason="ModuleNotFoundError",
                auditor_traces=["No module named flask"],
            )
        )
    for i in range(n_pass):
        trajectories.append(
            TrajectoryRecord(
                mission_id=f"pass-{i}",
                target=f"p{i}",
                target_type="python-app",
                mode="debate",
                verdict="PASS",
                final_score=0.9,
                rounds_taken=2,
                runtime_seconds=30,
            )
        )
    return trajectories


def _pass_report():
    return DegenerateReport(
        checks=[CheckResult(name="test", passed=True, details="ok")]
    )


def _fail_report():
    return DegenerateReport(
        checks=[CheckResult(name="test", passed=False, details="bad")]
    )


# ---------------------------------------------------------------------------
# EvolutionController.evolve — full pipeline
# ---------------------------------------------------------------------------


class TestEvolve:
    @pytest.fixture
    def mocks(self):
        store = MagicMock()
        analyser = MagicMock()
        generator = MagicMock()
        detector = MagicMock()
        staging = MagicMock()
        rollback = MagicMock()
        return store, analyser, generator, detector, staging, rollback

    def _make_controller(self, mocks, **kwargs):
        store, analyser, generator, detector, staging, rollback = mocks
        return EvolutionController(
            store=store,
            analyser=analyser,
            generator=generator,
            detector=detector,
            staging=staging,
            rollback=rollback,
            **kwargs,
        )

    def test_not_triggered(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks
        analyser.get_trajectories.return_value = _make_trajectories(n_fail=0, n_pass=5)
        analyser.should_trigger_evolution.return_value = (False, None)

        controller = self._make_controller(mocks)
        result = controller.evolve("sapper")

        assert not result.triggered
        assert "not triggered" in result.reason.lower()

    def test_no_active_prompt(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks
        analyser.get_trajectories.return_value = _make_trajectories(n_fail=3)
        analyser.should_trigger_evolution.return_value = (True, None)
        analyser.get_failure_summary.return_value = "Import errors"
        store.get_active.return_value = None

        controller = self._make_controller(mocks)
        result = controller.evolve("sapper")

        assert result.triggered
        assert "No active prompt" in result.reason

    def test_no_candidates_generated(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks
        analyser.get_trajectories.return_value = _make_trajectories()
        analyser.should_trigger_evolution.return_value = (True, None)
        analyser.get_failure_summary.return_value = "errors"
        store.get_active.return_value = _mock_version()
        store.get_top_versions.return_value = []
        generator.generate.return_value = []

        controller = self._make_controller(mocks)
        result = controller.evolve("sapper")

        assert result.triggered
        assert result.candidates_generated == 0

    def test_all_candidates_fail_prescreening(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks
        analyser.get_trajectories.return_value = _make_trajectories()
        analyser.should_trigger_evolution.return_value = (True, None)
        analyser.get_failure_summary.return_value = "errors"
        store.get_active.return_value = _mock_version()
        store.get_top_versions.return_value = []
        generator.generate.return_value = [
            CandidatePrompt("sapper", "bad prompt", "targeted_fix", "fix")
        ]
        detector.pre_staging_checks.return_value = _fail_report()

        controller = self._make_controller(mocks)
        result = controller.evolve("sapper")

        assert result.candidates_generated == 1
        assert result.candidates_screened == 0
        assert "pre-staging" in result.reason.lower()

    def test_successful_evolution_promotes(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks

        # Setup: trigger → analyse → generate → screen → stage → promote
        analyser.get_trajectories.return_value = _make_trajectories()
        analyser.should_trigger_evolution.return_value = (True, None)
        analyser.get_failure_summary.return_value = "Import errors"

        active = _mock_version(version=1, staging_pass_rate=0.5)
        store.get_active.return_value = active
        store.get_top_versions.return_value = []

        new_version = _mock_version(version=2)
        store.save_version.return_value = new_version

        generator.generate.return_value = [
            CandidatePrompt("sapper", "Better prompt", "targeted_fix", "fix imports")
        ]

        # Pre-staging passes
        detector.pre_staging_checks.return_value = _pass_report()

        # Baseline staging
        baseline_eval = CandidateEvaluation(
            persona="sapper", prompt_text="old", mutation_strategy="baseline", parent_version=0,
            results=[
                StagingResult(0, "t1", "PASS", 0.8, 2),
                StagingResult(0, "t2", "FAIL", 0.3, 5),
            ],
        )
        staging.run_baseline.return_value = baseline_eval

        # Candidate staging — better than baseline
        candidate_eval = CandidateEvaluation(
            persona="sapper", prompt_text="new", mutation_strategy="targeted_fix", parent_version=1,
            results=[
                StagingResult(2, "t1", "PASS", 0.9, 2),
                StagingResult(2, "t2", "PASS", 0.85, 3),
            ],
        )
        staging.evaluate_candidate.return_value = candidate_eval

        # Post-staging passes
        detector.post_staging_checks.return_value = _pass_report()

        controller = self._make_controller(mocks, min_improvement=0.10)
        result = controller.evolve("sapper")

        assert result.improved
        assert result.promoted_version == 2
        assert result.best_candidate_pass_rate == 1.0  # 2/2 PASS
        assert result.baseline_pass_rate == 0.5  # 1/2 PASS
        store.promote.assert_called_once_with(persona="sapper", version=2)

    def test_insufficient_improvement_rejects(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks

        analyser.get_trajectories.return_value = _make_trajectories()
        analyser.should_trigger_evolution.return_value = (True, None)
        analyser.get_failure_summary.return_value = "errors"
        store.get_active.return_value = _mock_version(version=1, staging_pass_rate=0.5)
        store.get_top_versions.return_value = []
        store.save_version.return_value = _mock_version(version=2)

        generator.generate.return_value = [
            CandidatePrompt("sapper", "Slightly better", "targeted_fix", "minor fix")
        ]
        detector.pre_staging_checks.return_value = _pass_report()

        # Baseline: 50%
        baseline_eval = CandidateEvaluation(
            persona="sapper", prompt_text="old", mutation_strategy="baseline", parent_version=0,
            results=[StagingResult(0, "t1", "PASS", 0.8, 2), StagingResult(0, "t2", "FAIL", 0.3, 5)],
        )
        staging.run_baseline.return_value = baseline_eval

        # Candidate: 50% (same as baseline — no improvement)
        candidate_eval = CandidateEvaluation(
            persona="sapper", prompt_text="new", mutation_strategy="targeted_fix", parent_version=1,
            results=[StagingResult(2, "t1", "PASS", 0.8, 2), StagingResult(2, "t2", "FAIL", 0.3, 5)],
        )
        staging.evaluate_candidate.return_value = candidate_eval
        detector.post_staging_checks.return_value = _pass_report()

        controller = self._make_controller(mocks, min_improvement=0.10)
        result = controller.evolve("sapper")

        assert not result.improved
        assert "did not improve enough" in result.reason
        store.reject.assert_called()
        store.promote.assert_not_called()

    def test_trajectory_error_handled(self, mocks):
        store, analyser, generator, detector, staging, rollback = mocks
        analyser.should_trigger_evolution.return_value = (True, None)
        analyser.get_trajectories.side_effect = Exception("DB connection failed")

        controller = self._make_controller(mocks)
        result = controller.evolve("sapper")

        assert not result.triggered
        assert "DB connection failed" in result.reason
        assert len(result.errors) == 1


# ---------------------------------------------------------------------------
# EvolutionController.evolve_all
# ---------------------------------------------------------------------------


class TestEvolveAll:
    def test_runs_three_personas(self):
        store = MagicMock()
        analyser = MagicMock()
        analyser.get_trajectories.return_value = []
        analyser.should_trigger_evolution.return_value = (False, None)

        controller = EvolutionController(
            store=store,
            analyser=analyser,
            generator=MagicMock(),
            detector=MagicMock(),
            staging=MagicMock(),
            rollback=MagicMock(),
        )
        results = controller.evolve_all()
        assert len(results) == 3
        personas = {r.persona for r in results}
        assert personas == {"architect", "sapper", "auditor"}

    def test_custom_personas(self):
        analyser = MagicMock()
        analyser.get_trajectories.return_value = []
        analyser.should_trigger_evolution.return_value = (False, None)

        controller = EvolutionController(
            store=MagicMock(),
            analyser=analyser,
            generator=MagicMock(),
            detector=MagicMock(),
            staging=MagicMock(),
            rollback=MagicMock(),
        )
        results = controller.evolve_all(personas=["sapper"])
        assert len(results) == 1


# ---------------------------------------------------------------------------
# EvolutionController.check_and_rollback
# ---------------------------------------------------------------------------


class TestCheckAndRollback:
    def test_no_rollbacks_needed(self):
        rollback = MagicMock()
        from self_improve.rollback import RollbackDecision

        rollback.check_all_personas.return_value = [
            RollbackDecision(
                should_rollback=False,
                reason="ok",
                persona="sapper",
                current_version=1,
                production_pass_rate=0.8,
                staging_pass_rate=0.85,
                production_missions=10,
            )
        ]

        controller = EvolutionController(
            store=MagicMock(),
            analyser=MagicMock(),
            generator=MagicMock(),
            detector=MagicMock(),
            staging=MagicMock(),
            rollback=rollback,
        )
        results = controller.check_and_rollback(personas=["sapper"])
        assert len(results) == 0

    def test_rollback_executed(self):
        rollback = MagicMock()
        from self_improve.rollback import RollbackDecision

        rollback.check_all_personas.return_value = [
            RollbackDecision(
                should_rollback=True,
                reason="PASS rate too low",
                persona="sapper",
                current_version=5,
                production_pass_rate=0.2,
                staging_pass_rate=0.85,
                production_missions=10,
            )
        ]
        rollback.execute_rollback.return_value = 4

        controller = EvolutionController(
            store=MagicMock(),
            analyser=MagicMock(),
            generator=MagicMock(),
            detector=MagicMock(),
            staging=MagicMock(),
            rollback=rollback,
        )
        results = controller.check_and_rollback(personas=["sapper"])
        assert len(results) == 1
        assert results[0].rolled_back
        assert results[0].promoted_version == 4
