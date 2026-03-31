"""Evolution controller for Hekaton self-improvement scaffold.

Orchestrates the full prompt evolution cycle:
  analyse → generate → screen → stage → evaluate → promote/rollback

This is the entry point for automated self-improvement. It coordinates
the TrajectoryAnalyser, PromptGenerator, DegenerateDetector, StagingRunner,
PromptStore, and RollbackMonitor into a single evolution loop.

Track 2 — Gate G10.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from .degenerate import DegenerateDetector
from .prompt_gen import PromptGenerator
from .rollback import RollbackMonitor
from .staging import CandidateEvaluation, StagingRunner
from .store import PromptStore
from .trajectory import TrajectoryAnalyser

logger = logging.getLogger(__name__)

# Minimum staging PASS rate improvement to promote (relative to baseline).
_MIN_IMPROVEMENT = 0.10  # 10%

# Maximum number of evolution attempts before stopping.
_MAX_EVOLUTION_ATTEMPTS = 5


@dataclass
class EvolutionResult:
    """Result of a single evolution cycle."""

    persona: str
    triggered: bool
    reason: str
    candidates_generated: int = 0
    candidates_screened: int = 0
    candidates_staged: int = 0
    best_candidate_pass_rate: Optional[float] = None
    baseline_pass_rate: Optional[float] = None
    promoted_version: Optional[int] = None
    rolled_back: bool = False
    errors: list[str] = field(default_factory=list)

    @property
    def improved(self) -> bool:
        """True if evolution produced a promoted improvement."""
        return self.promoted_version is not None

    def summary(self) -> str:
        """Human-readable summary."""
        status = "IMPROVED" if self.improved else "NO CHANGE"
        if self.rolled_back:
            status = "ROLLED BACK"
        if not self.triggered:
            status = "NOT TRIGGERED"

        lines = [f"Evolution [{status}] for {self.persona}: {self.reason}"]
        if self.triggered:
            lines.append(
                f"  Candidates: {self.candidates_generated} generated → "
                f"{self.candidates_screened} screened → "
                f"{self.candidates_staged} staged"
            )
            if self.baseline_pass_rate is not None:
                lines.append(f"  Baseline PASS rate: {self.baseline_pass_rate:.0%}")
            if self.best_candidate_pass_rate is not None:
                lines.append(
                    f"  Best candidate PASS rate: {self.best_candidate_pass_rate:.0%}"
                )
            if self.promoted_version is not None:
                lines.append(f"  Promoted version: v{self.promoted_version}")
        if self.errors:
            lines.append(f"  Errors: {'; '.join(self.errors)}")
        return "\n".join(lines)


class EvolutionController:
    """Orchestrate the full self-improvement cycle.

    The controller is the top-level entry point that coordinates all
    G10 modules. It can be invoked manually or triggered automatically
    after a batch of missions.

    Usage::

        controller = EvolutionController(
            store=PromptStore(database_url),
            analyser=TrajectoryAnalyser(database_url),
            generator=PromptGenerator(api_base, api_key),
            detector=DegenerateDetector(),
            staging=StagingRunner(debate_fn=run_debate),
            rollback=RollbackMonitor(store),
        )

        # Run evolution for one persona
        result = controller.evolve("sapper")
        print(result.summary())

        # Run for all personas
        results = controller.evolve_all()
    """

    def __init__(
        self,
        store: PromptStore,
        analyser: TrajectoryAnalyser,
        generator: PromptGenerator,
        detector: DegenerateDetector,
        staging: StagingRunner,
        rollback: RollbackMonitor,
        min_improvement: float = _MIN_IMPROVEMENT,
        max_attempts: int = _MAX_EVOLUTION_ATTEMPTS,
        strategies: Optional[list[str]] = None,
    ):
        """Initialize the evolution controller.

        Args:
            store: Prompt version store.
            analyser: Trajectory analyser for failure patterns.
            generator: Prompt mutation generator.
            detector: Degenerate prompt detector.
            staging: Staging runner for candidate evaluation.
            rollback: Rollback monitor for production regression.
            min_improvement: Minimum PASS rate improvement to promote.
            max_attempts: Maximum mutation strategies to try.
            strategies: Mutation strategies. Default: targeted_fix, generalize.
        """
        self.store = store
        self.analyser = analyser
        self.generator = generator
        self.detector = detector
        self.staging = staging
        self.rollback = rollback
        self.min_improvement = min_improvement
        self.max_attempts = max_attempts
        self.strategies = strategies or ["targeted_fix", "generalize"]

    def evolve(self, persona: str) -> EvolutionResult:
        """Run one evolution cycle for a persona.

        Steps:
        1. Check if evolution should trigger (enough failures)
        2. Analyse trajectories for failure patterns
        3. Generate candidate mutations
        4. Screen candidates with degenerate detector (pre-staging)
        5. Run surviving candidates in staging
        6. Screen staged results (post-staging)
        7. Compare best candidate to baseline
        8. Promote if improvement exceeds threshold

        Args:
            persona: Target persona (architect/sapper/auditor).

        Returns:
            EvolutionResult with full cycle details.
        """
        result = EvolutionResult(persona=persona, triggered=False, reason="")

        # ---------------------------------------------------------------
        # Step 1: Check trigger conditions
        # ---------------------------------------------------------------
        try:
            should_trigger, dominant_cluster = self.analyser.should_trigger_evolution(
                window=20, threshold=0.30,
            )
        except Exception as exc:
            result.reason = f"Failed to check evolution trigger: {exc}"
            result.errors.append(str(exc))
            return result

        if not should_trigger:
            result.reason = "Evolution not triggered (insufficient failure signal)"
            return result

        try:
            trajectories = self.analyser.get_trajectories(limit=20)
        except Exception as exc:
            result.reason = f"Failed to get trajectories: {exc}"
            result.errors.append(str(exc))
            return result

        result.triggered = True

        # ---------------------------------------------------------------
        # Step 2: Analyse failure patterns
        # ---------------------------------------------------------------
        failure_summary = self.analyser.get_failure_summary(
            trajectories=trajectories
        )

        # Get current active prompt.
        active = self.store.get_active(persona)
        if active is None:
            result.reason = "No active prompt version — seed one first"
            result.errors.append("No active prompt version")
            return result

        current_prompt = active.prompt_text
        current_version = active.version

        # Get top versions for OPRO context.
        top_versions_raw = self.store.get_top_versions(persona, limit=3)
        top_versions = [
            {
                "version": v.version,
                "pass_rate": v.staging_pass_rate or 0.0,
                "prompt_text": v.prompt_text,
            }
            for v in top_versions_raw
        ]

        # ---------------------------------------------------------------
        # Step 3: Generate candidate mutations
        # ---------------------------------------------------------------
        try:
            candidates = self.generator.generate(
                persona=persona,
                current_prompt=current_prompt,
                current_version=current_version,
                current_pass_rate=active.staging_pass_rate or 0.0,
                failure_summary=failure_summary,
                top_versions=top_versions,
                strategies=self.strategies[: self.max_attempts],
            )
        except Exception as exc:
            result.reason = f"Prompt generation failed: {exc}"
            result.errors.append(str(exc))
            return result

        result.candidates_generated = len(candidates)
        if not candidates:
            result.reason = "No candidates generated"
            return result

        # ---------------------------------------------------------------
        # Step 4: Pre-staging degenerate screening
        # ---------------------------------------------------------------
        screened = []
        for candidate in candidates:
            report = self.detector.pre_staging_checks(
                candidate_prompt=candidate.prompt_text,
                production_prompt=current_prompt,
                persona=persona,
            )
            if report.passed:
                screened.append(candidate)
            else:
                logger.info(
                    "Candidate (%s) rejected pre-staging: %s",
                    candidate.mutation_strategy,
                    "; ".join(c.details for c in report.failed_checks),
                )

        result.candidates_screened = len(screened)
        if not screened:
            result.reason = "All candidates failed pre-staging degenerate checks"
            return result

        # ---------------------------------------------------------------
        # Step 5: Run staging evaluation
        # ---------------------------------------------------------------
        staging_candidates = []
        for candidate in screened:
            # Save to store first (as staging status).
            try:
                version = self.store.save_version(
                    persona=persona,
                    prompt_text=candidate.prompt_text,
                    parent_version=current_version,
                    mutation_strategy=candidate.mutation_strategy,
                    mutation_reason=candidate.mutation_reason,
                )
            except Exception as exc:
                result.errors.append(f"Save failed: {exc}")
                continue

            staging_candidates.append((candidate, version))

        # Run baseline first.
        try:
            baseline_eval = self.staging.run_baseline(
                persona=persona,
                production_prompt=current_prompt,
            )
            result.baseline_pass_rate = baseline_eval.pass_rate
        except Exception as exc:
            result.reason = f"Baseline staging failed: {exc}"
            result.errors.append(str(exc))
            return result

        # Evaluate each candidate.
        evaluations: list[tuple[CandidateEvaluation, object]] = []
        for candidate, version in staging_candidates:
            try:
                evaluation = self.staging.evaluate_candidate(
                    persona=persona,
                    candidate_prompt=candidate.prompt_text,
                    candidate_version=version.version,
                    mutation_strategy=candidate.mutation_strategy,
                )
                evaluations.append((evaluation, version))

                # Update staging results in store.
                self.store.update_staging_results(
                    persona=persona,
                    version=version.version,
                    pass_rate=evaluation.pass_rate,
                    missions=evaluation.mission_count,
                )
            except Exception as exc:
                result.errors.append(
                    f"Staging failed for {candidate.mutation_strategy}: {exc}"
                )

        result.candidates_staged = len(evaluations)
        if not evaluations:
            result.reason = "All candidates failed staging"
            return result

        # ---------------------------------------------------------------
        # Step 6: Post-staging degenerate screening
        # ---------------------------------------------------------------
        viable = []
        for evaluation, version in evaluations:
            outputs = [r.task_description for r in evaluation.results]
            scores = [r.score for r in evaluation.results]
            verdicts = [r.verdict for r in evaluation.results]

            report = self.detector.post_staging_checks(
                staging_outputs=outputs,
                staging_scores=scores,
                staging_verdicts=verdicts,
            )
            if report.passed:
                viable.append((evaluation, version))
            else:
                logger.info(
                    "Candidate v%d rejected post-staging: %s",
                    version.version,
                    "; ".join(c.details for c in report.failed_checks),
                )
                self.store.reject(
                    persona=persona,
                    version=version.version,
                    reason="Failed post-staging degenerate checks",
                )

        if not viable:
            result.reason = "All candidates failed post-staging degenerate checks"
            return result

        # ---------------------------------------------------------------
        # Step 7: Select best and compare to baseline
        # ---------------------------------------------------------------
        viable.sort(
            key=lambda x: (x[0].pass_rate, x[0].avg_score), reverse=True
        )
        best_eval, best_version = viable[0]
        result.best_candidate_pass_rate = best_eval.pass_rate

        improvement = best_eval.pass_rate - (result.baseline_pass_rate or 0.0)

        if improvement < self.min_improvement:
            result.reason = (
                f"Best candidate ({best_eval.pass_rate:.0%}) did not improve "
                f"enough over baseline ({result.baseline_pass_rate:.0%}): "
                f"+{improvement:.0%} < {self.min_improvement:.0%} required"
            )
            # Reject non-improving candidates.
            for _, version in viable:
                self.store.reject(
                    persona=persona,
                    version=version.version,
                    reason="Insufficient improvement over baseline",
                )
            return result

        # ---------------------------------------------------------------
        # Step 8: Promote the winner
        # ---------------------------------------------------------------
        try:
            self.store.promote(persona=persona, version=best_version.version)
            result.promoted_version = best_version.version
            result.reason = (
                f"Promoted v{best_version.version}: "
                f"{best_eval.pass_rate:.0%} PASS rate "
                f"(+{improvement:.0%} over baseline)"
            )
        except Exception as exc:
            result.reason = f"Promotion failed: {exc}"
            result.errors.append(str(exc))

        # Reject non-winning viable candidates.
        for eval_item, version in viable[1:]:
            self.store.reject(
                persona=persona,
                version=version.version,
                reason="Not the best candidate",
            )

        logger.info(result.summary())
        return result

    def evolve_all(
        self, personas: Optional[list[str]] = None
    ) -> list[EvolutionResult]:
        """Run evolution for all personas.

        Args:
            personas: Personas to evolve. Default: all three.

        Returns:
            List of EvolutionResult for each persona.
        """
        if personas is None:
            personas = ["architect", "sapper", "auditor"]

        results = []
        for persona in personas:
            logger.info("Starting evolution cycle for %s", persona)
            result = self.evolve(persona)
            results.append(result)
            logger.info(
                "Evolution %s for %s: %s",
                "IMPROVED" if result.improved else "NO CHANGE",
                persona,
                result.reason,
            )

        return results

    def check_and_rollback(
        self, personas: Optional[list[str]] = None
    ) -> list[EvolutionResult]:
        """Check production performance and rollback if needed.

        This should be called periodically (e.g., after every 5 missions)
        independently of evolution cycles.

        Args:
            personas: Personas to check. Default: all three.

        Returns:
            List of EvolutionResult for rollbacks only.
        """
        if personas is None:
            personas = ["architect", "sapper", "auditor"]

        results = []
        decisions = self.rollback.check_all_personas(personas)

        for decision in decisions:
            if decision.should_rollback:
                rolled_back_to = self.rollback.execute_rollback(
                    decision.persona
                )
                results.append(
                    EvolutionResult(
                        persona=decision.persona,
                        triggered=True,
                        reason=decision.reason,
                        rolled_back=True,
                        promoted_version=rolled_back_to,
                    )
                )

        return results
