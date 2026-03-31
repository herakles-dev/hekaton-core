"""Staging runner for Hekaton self-improvement scaffold.

Evaluates candidate prompts by running them in sandboxed missions using
the existing War Room debate infrastructure. Collects per-candidate
metrics: pass_rate, avg_rounds, avg_score, failure_distribution.

Track 2 — Gate G10.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class StagingTask:
    """A task to evaluate candidates against."""

    task_description: str
    target_type: str
    language: str = "python"
    expected_difficulty: str = "medium"


@dataclass
class StagingResult:
    """Result of evaluating one candidate on one task."""

    candidate_version: Optional[int]
    task_description: str
    verdict: str  # PASS or FAIL
    score: float
    rounds_taken: int
    failure_category: Optional[str] = None
    runtime_seconds: Optional[int] = None


@dataclass
class CandidateEvaluation:
    """Aggregate evaluation of a candidate across all staging tasks."""

    persona: str
    prompt_text: str
    mutation_strategy: str
    parent_version: Optional[int]
    results: list[StagingResult] = field(default_factory=list)

    @property
    def pass_rate(self) -> float:
        if not self.results:
            return 0.0
        passes = sum(1 for r in self.results if r.verdict == "PASS")
        return passes / len(self.results)

    @property
    def avg_rounds(self) -> float:
        if not self.results:
            return 0.0
        return sum(r.rounds_taken for r in self.results) / len(self.results)

    @property
    def avg_score(self) -> float:
        pass_scores = [r.score for r in self.results if r.verdict == "PASS"]
        if not pass_scores:
            return 0.0
        return sum(pass_scores) / len(pass_scores)

    @property
    def mission_count(self) -> int:
        return len(self.results)


# Default task pool for staging evaluation.
DEFAULT_STAGING_TASKS = [
    StagingTask(
        task_description="Build a Python REST API with Flask that has GET /items and POST /items endpoints with in-memory storage",
        target_type="python-app",
        language="python",
        expected_difficulty="easy",
    ),
    StagingTask(
        task_description="Build a Python CLI tool with argparse that converts CSV to JSON with options for delimiter and output file",
        target_type="python-app",
        language="python",
        expected_difficulty="easy",
    ),
    StagingTask(
        task_description="Build a Flask web app with user registration (name, email) stored in a SQLite database with a list view",
        target_type="python-app",
        language="python",
        expected_difficulty="medium",
    ),
    StagingTask(
        task_description="Build a Python number guessing game with difficulty levels, score tracking, and replay functionality",
        target_type="python-app",
        language="python",
        expected_difficulty="easy",
    ),
    StagingTask(
        task_description="Build a Python todo list REST API with SQLite backend supporting CRUD operations and filtering by status",
        target_type="python-app",
        language="python",
        expected_difficulty="medium",
    ),
]


class StagingRunner:
    """Run candidate prompts in staging missions for evaluation.

    Reuses the existing War Room debate infrastructure but with
    candidate system prompts instead of production prompts.

    The runner is deliberately designed to be injectable — the actual
    debate execution is provided via a callback. This allows:
    - Unit testing with mock debates
    - Running on GH200 with real vLLM
    - Running on Hetzner with mock models

    Usage::

        runner = StagingRunner(debate_fn=run_debate)
        evaluation = runner.evaluate_candidate(
            persona="sapper",
            candidate_prompt="New Sapper prompt...",
            candidate_version=5,
            mutation_strategy="targeted_fix",
            tasks=DEFAULT_STAGING_TASKS[:3],
        )
        print(f"Pass rate: {evaluation.pass_rate:.0%}")
    """

    def __init__(
        self,
        debate_fn: Optional[callable] = None,
        max_rounds: int = 5,
        round_timeout_s: int = 300,
    ):
        """Initialize the staging runner.

        Args:
            debate_fn: Callable that runs a single debate mission.
                Signature: (task: str, persona_overrides: dict[str, str],
                            max_rounds: int, timeout_s: int) -> StagingResult
                If None, a mock implementation is used.
            max_rounds: Maximum debate rounds per staging mission.
            round_timeout_s: Timeout per round in seconds.
        """
        self._debate_fn = debate_fn or self._mock_debate
        self.max_rounds = max_rounds
        self.round_timeout_s = round_timeout_s

    def evaluate_candidate(
        self,
        persona: str,
        candidate_prompt: str,
        candidate_version: Optional[int] = None,
        mutation_strategy: str = "unknown",
        tasks: Optional[list[StagingTask]] = None,
    ) -> CandidateEvaluation:
        """Evaluate a candidate prompt across staging tasks.

        Args:
            persona: Target persona (which system prompt to override).
            candidate_prompt: The candidate system prompt text.
            candidate_version: Version number for tracking.
            mutation_strategy: How this candidate was generated.
            tasks: Tasks to evaluate on. Default: DEFAULT_STAGING_TASKS.

        Returns:
            CandidateEvaluation with aggregate metrics.
        """
        if tasks is None:
            tasks = DEFAULT_STAGING_TASKS[:5]

        evaluation = CandidateEvaluation(
            persona=persona,
            prompt_text=candidate_prompt,
            mutation_strategy=mutation_strategy,
            parent_version=candidate_version,
        )

        for i, task in enumerate(tasks):
            logger.info(
                "Staging mission %d/%d for %s v%s: %s",
                i + 1,
                len(tasks),
                persona,
                candidate_version,
                task.task_description[:80],
            )

            try:
                result = self._debate_fn(
                    task=task.task_description,
                    persona_overrides={persona: candidate_prompt},
                    max_rounds=self.max_rounds,
                    timeout_s=self.round_timeout_s,
                )
                result.candidate_version = candidate_version
                evaluation.results.append(result)
            except Exception as exc:
                logger.warning(
                    "Staging mission %d failed: %s", i + 1, exc
                )
                evaluation.results.append(
                    StagingResult(
                        candidate_version=candidate_version,
                        task_description=task.task_description,
                        verdict="FAIL",
                        score=0.0,
                        rounds_taken=0,
                        failure_category="staging_error",
                    )
                )

        logger.info(
            "Staging complete for %s v%s: %d/%d PASS (%.0f%%)",
            persona,
            candidate_version,
            sum(1 for r in evaluation.results if r.verdict == "PASS"),
            len(evaluation.results),
            evaluation.pass_rate * 100,
        )

        return evaluation

    def evaluate_candidates(
        self,
        persona: str,
        candidates: list[tuple[str, Optional[int], str]],
        tasks: Optional[list[StagingTask]] = None,
    ) -> list[CandidateEvaluation]:
        """Evaluate multiple candidates and return sorted by pass_rate.

        Args:
            persona: Target persona.
            candidates: List of (prompt_text, version, strategy) tuples.
            tasks: Tasks for evaluation.

        Returns:
            List of CandidateEvaluation sorted by pass_rate DESC.
        """
        evaluations = []
        for prompt_text, version, strategy in candidates:
            eval_result = self.evaluate_candidate(
                persona=persona,
                candidate_prompt=prompt_text,
                candidate_version=version,
                mutation_strategy=strategy,
                tasks=tasks,
            )
            evaluations.append(eval_result)

        # Sort by pass_rate descending, then avg_score descending.
        evaluations.sort(
            key=lambda e: (e.pass_rate, e.avg_score), reverse=True
        )
        return evaluations

    @staticmethod
    def _mock_debate(
        task: str,
        persona_overrides: dict[str, str],
        max_rounds: int = 5,
        timeout_s: int = 300,
    ) -> StagingResult:
        """Mock debate function for testing.

        Simulates a debate with deterministic outcomes based on task content.
        """
        # Simple heuristic: shorter tasks are easier.
        is_easy = len(task) < 80
        verdict = "PASS" if is_easy else "FAIL"
        score = 0.85 if is_easy else 0.35
        rounds = 2 if is_easy else max_rounds

        return StagingResult(
            candidate_version=None,
            task_description=task,
            verdict=verdict,
            score=score,
            rounds_taken=rounds,
            runtime_seconds=rounds * 30,
        )

    def run_baseline(
        self,
        persona: str,
        production_prompt: str,
        tasks: Optional[list[StagingTask]] = None,
    ) -> CandidateEvaluation:
        """Run baseline evaluation with the production prompt.

        Used to establish the comparison baseline for candidate evaluation.

        Args:
            persona: Target persona.
            production_prompt: Current production prompt text.
            tasks: Tasks for evaluation.

        Returns:
            CandidateEvaluation for the baseline.
        """
        return self.evaluate_candidate(
            persona=persona,
            candidate_prompt=production_prompt,
            candidate_version=0,  # Version 0 = baseline
            mutation_strategy="baseline",
            tasks=tasks,
        )
