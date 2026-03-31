"""Unit tests for war-room-gh200/self_improve/staging.py."""

from __future__ import annotations

import pytest

from self_improve.staging import (
    CandidateEvaluation,
    DEFAULT_STAGING_TASKS,
    StagingResult,
    StagingRunner,
    StagingTask,
)


# ---------------------------------------------------------------------------
# StagingTask
# ---------------------------------------------------------------------------


class TestStagingTask:
    def test_construction(self):
        task = StagingTask(
            task_description="Build a CLI tool",
            target_type="python-app",
        )
        assert task.language == "python"
        assert task.expected_difficulty == "medium"

    def test_custom_fields(self):
        task = StagingTask(
            task_description="Build an API",
            target_type="node-app",
            language="javascript",
            expected_difficulty="hard",
        )
        assert task.language == "javascript"
        assert task.expected_difficulty == "hard"


# ---------------------------------------------------------------------------
# StagingResult
# ---------------------------------------------------------------------------


class TestStagingResult:
    def test_construction(self):
        r = StagingResult(
            candidate_version=3,
            task_description="Build a web app",
            verdict="PASS",
            score=0.85,
            rounds_taken=2,
        )
        assert r.verdict == "PASS"
        assert r.failure_category is None

    def test_with_failure(self):
        r = StagingResult(
            candidate_version=1,
            task_description="Build API",
            verdict="FAIL",
            score=0.3,
            rounds_taken=5,
            failure_category="import",
            runtime_seconds=150,
        )
        assert r.failure_category == "import"
        assert r.runtime_seconds == 150


# ---------------------------------------------------------------------------
# CandidateEvaluation
# ---------------------------------------------------------------------------


class TestCandidateEvaluation:
    def test_empty_results(self):
        e = CandidateEvaluation(
            persona="sapper",
            prompt_text="test",
            mutation_strategy="targeted_fix",
            parent_version=1,
        )
        assert e.pass_rate == 0.0
        assert e.avg_rounds == 0.0
        assert e.avg_score == 0.0
        assert e.mission_count == 0

    def test_pass_rate(self):
        e = CandidateEvaluation(
            persona="sapper",
            prompt_text="test",
            mutation_strategy="combine",
            parent_version=2,
            results=[
                StagingResult(None, "t1", "PASS", 0.8, 2),
                StagingResult(None, "t2", "FAIL", 0.3, 5),
                StagingResult(None, "t3", "PASS", 0.9, 3),
            ],
        )
        assert abs(e.pass_rate - 2 / 3) < 0.01

    def test_avg_rounds(self):
        e = CandidateEvaluation(
            persona="sapper",
            prompt_text="test",
            mutation_strategy="simplify",
            parent_version=1,
            results=[
                StagingResult(None, "t1", "PASS", 0.8, 2),
                StagingResult(None, "t2", "PASS", 0.9, 4),
            ],
        )
        assert e.avg_rounds == 3.0

    def test_avg_score_only_passes(self):
        e = CandidateEvaluation(
            persona="sapper",
            prompt_text="test",
            mutation_strategy="generalize",
            parent_version=1,
            results=[
                StagingResult(None, "t1", "PASS", 0.8, 2),
                StagingResult(None, "t2", "FAIL", 0.1, 5),
                StagingResult(None, "t3", "PASS", 0.9, 3),
            ],
        )
        # avg_score only considers PASS missions: (0.8 + 0.9) / 2 = 0.85
        assert abs(e.avg_score - 0.85) < 0.01

    def test_avg_score_no_passes(self):
        e = CandidateEvaluation(
            persona="sapper",
            prompt_text="test",
            mutation_strategy="targeted_fix",
            parent_version=1,
            results=[
                StagingResult(None, "t1", "FAIL", 0.3, 5),
            ],
        )
        assert e.avg_score == 0.0

    def test_mission_count(self):
        e = CandidateEvaluation(
            persona="sapper",
            prompt_text="test",
            mutation_strategy="targeted_fix",
            parent_version=1,
            results=[
                StagingResult(None, "t1", "PASS", 0.8, 2),
                StagingResult(None, "t2", "PASS", 0.9, 3),
            ],
        )
        assert e.mission_count == 2


# ---------------------------------------------------------------------------
# DEFAULT_STAGING_TASKS
# ---------------------------------------------------------------------------


class TestDefaultStagingTasks:
    def test_count(self):
        assert len(DEFAULT_STAGING_TASKS) == 5

    def test_all_python(self):
        for task in DEFAULT_STAGING_TASKS:
            assert task.language == "python"

    def test_all_have_descriptions(self):
        for task in DEFAULT_STAGING_TASKS:
            assert len(task.task_description) > 20


# ---------------------------------------------------------------------------
# StagingRunner with mock debate
# ---------------------------------------------------------------------------


class TestStagingRunnerMock:
    @pytest.fixture
    def runner(self):
        return StagingRunner()  # Uses _mock_debate by default

    def test_evaluate_candidate_uses_all_tasks(self, runner):
        result = runner.evaluate_candidate(
            persona="sapper",
            candidate_prompt="You are the Sapper.",
            candidate_version=1,
            mutation_strategy="targeted_fix",
        )
        assert result.mission_count == 5  # DEFAULT_STAGING_TASKS[:5]
        assert result.persona == "sapper"
        assert result.mutation_strategy == "targeted_fix"

    def test_evaluate_candidate_custom_tasks(self, runner):
        tasks = [
            StagingTask("Short task", "python-app"),
            StagingTask("Another short one", "python-app"),
        ]
        result = runner.evaluate_candidate(
            persona="sapper",
            candidate_prompt="prompt",
            tasks=tasks,
        )
        assert result.mission_count == 2

    def test_mock_debate_short_task_passes(self, runner):
        result = StagingRunner._mock_debate(
            task="Short task here",
            persona_overrides={"sapper": "prompt"},
        )
        assert result.verdict == "PASS"
        assert result.score == 0.85

    def test_mock_debate_long_task_fails(self, runner):
        result = StagingRunner._mock_debate(
            task="A" * 100,  # Long task description
            persona_overrides={"sapper": "prompt"},
        )
        assert result.verdict == "FAIL"
        assert result.score == 0.35


# ---------------------------------------------------------------------------
# StagingRunner with custom debate_fn
# ---------------------------------------------------------------------------


class TestStagingRunnerCustom:
    def test_custom_debate_fn(self):
        def always_pass(task, persona_overrides, max_rounds=5, timeout_s=300):
            return StagingResult(
                candidate_version=None,
                task_description=task,
                verdict="PASS",
                score=0.95,
                rounds_taken=1,
            )

        runner = StagingRunner(debate_fn=always_pass)
        tasks = [StagingTask("t1", "python-app")]
        result = runner.evaluate_candidate(
            persona="sapper",
            candidate_prompt="prompt",
            tasks=tasks,
        )
        assert result.pass_rate == 1.0
        assert result.avg_score == 0.95

    def test_debate_fn_exception_creates_fail(self):
        def failing_debate(task, persona_overrides, max_rounds=5, timeout_s=300):
            raise RuntimeError("Debate crashed")

        runner = StagingRunner(debate_fn=failing_debate)
        tasks = [StagingTask("t1", "python-app")]
        result = runner.evaluate_candidate(
            persona="sapper",
            candidate_prompt="prompt",
            candidate_version=7,
            tasks=tasks,
        )
        assert result.mission_count == 1
        assert result.pass_rate == 0.0
        assert result.results[0].failure_category == "staging_error"
        assert result.results[0].candidate_version == 7


# ---------------------------------------------------------------------------
# StagingRunner.evaluate_candidates (multi-candidate)
# ---------------------------------------------------------------------------


class TestEvaluateCandidates:
    def test_sorts_by_pass_rate(self):
        call_count = [0]

        def alternating_debate(task, persona_overrides, max_rounds=5, timeout_s=300):
            call_count[0] += 1
            # First candidate gets all FAIL, second gets all PASS
            prompt = list(persona_overrides.values())[0]
            verdict = "PASS" if "good" in prompt else "FAIL"
            score = 0.9 if verdict == "PASS" else 0.2
            return StagingResult(
                candidate_version=None,
                task_description=task,
                verdict=verdict,
                score=score,
                rounds_taken=2,
            )

        runner = StagingRunner(debate_fn=alternating_debate)
        tasks = [StagingTask("t1", "python-app")]

        evaluations = runner.evaluate_candidates(
            persona="sapper",
            candidates=[
                ("bad prompt", 1, "targeted_fix"),
                ("good prompt", 2, "simplify"),
            ],
            tasks=tasks,
        )

        assert len(evaluations) == 2
        # Best pass_rate first
        assert evaluations[0].pass_rate > evaluations[1].pass_rate
        assert evaluations[0].prompt_text == "good prompt"


# ---------------------------------------------------------------------------
# StagingRunner.run_baseline
# ---------------------------------------------------------------------------


class TestRunBaseline:
    def test_baseline_version_zero(self):
        runner = StagingRunner()
        tasks = [StagingTask("Short", "python-app")]
        result = runner.run_baseline(
            persona="sapper",
            production_prompt="Production prompt",
            tasks=tasks,
        )
        assert result.parent_version == 0  # Baseline is version 0
        assert result.mutation_strategy == "baseline"
