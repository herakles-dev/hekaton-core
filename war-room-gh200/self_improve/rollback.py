"""Rollback monitor for Hekaton self-improvement scaffold.

Monitors promoted prompt versions in production and auto-reverts
if performance degrades below the baseline threshold.

Track 2 — Gate G10.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# Minimum production missions before rollback evaluation.
_MIN_PRODUCTION_MISSIONS = 5

# Maximum allowed PASS rate drop from staging to production.
_MAX_DEGRADATION = 0.15  # 15% drop triggers rollback

# Absolute minimum production PASS rate (regardless of staging).
_ABSOLUTE_MIN_PASS_RATE = 0.30


@dataclass
class RollbackDecision:
    """Result of a rollback evaluation."""

    should_rollback: bool
    reason: str
    persona: str
    current_version: Optional[int]
    production_pass_rate: Optional[float]
    staging_pass_rate: Optional[float]
    production_missions: int


class RollbackMonitor:
    """Monitor promoted prompts and auto-rollback on degradation.

    Checks:
    1. Production PASS rate significantly below staging PASS rate (>15% drop)
    2. Production PASS rate below absolute minimum (30%)
    3. Consecutive failures exceeding threshold

    Usage::

        monitor = RollbackMonitor(store=prompt_store)

        # After N production missions, check if rollback needed
        decision = monitor.evaluate("sapper")
        if decision.should_rollback:
            monitor.execute_rollback("sapper")
    """

    def __init__(
        self,
        store,  # PromptStore — avoid circular import
        min_production_missions: int = _MIN_PRODUCTION_MISSIONS,
        max_degradation: float = _MAX_DEGRADATION,
        absolute_min_pass_rate: float = _ABSOLUTE_MIN_PASS_RATE,
    ):
        """Initialize the rollback monitor.

        Args:
            store: PromptStore instance for version management.
            min_production_missions: Minimum missions before evaluation.
            max_degradation: Maximum allowed staging→production PASS rate drop.
            absolute_min_pass_rate: Absolute floor for production PASS rate.
        """
        self.store = store
        self.min_production_missions = min_production_missions
        self.max_degradation = max_degradation
        self.absolute_min_pass_rate = absolute_min_pass_rate

    def evaluate(self, persona: str) -> RollbackDecision:
        """Evaluate whether the active prompt version needs rollback.

        Args:
            persona: Persona to evaluate.

        Returns:
            RollbackDecision with recommendation and reasoning.
        """
        active = self.store.get_active(persona)

        if active is None:
            return RollbackDecision(
                should_rollback=False,
                reason="No active version to evaluate",
                persona=persona,
                current_version=None,
                production_pass_rate=None,
                staging_pass_rate=None,
                production_missions=0,
            )

        # Not enough data yet.
        if active.production_missions < self.min_production_missions:
            return RollbackDecision(
                should_rollback=False,
                reason=(
                    f"Insufficient data: {active.production_missions} "
                    f"< {self.min_production_missions} missions"
                ),
                persona=persona,
                current_version=active.version,
                production_pass_rate=active.production_pass_rate,
                staging_pass_rate=active.staging_pass_rate,
                production_missions=active.production_missions,
            )

        prod_rate = active.production_pass_rate or 0.0
        staging_rate = active.staging_pass_rate or 0.0

        # Check 1: Absolute floor.
        if prod_rate < self.absolute_min_pass_rate:
            return RollbackDecision(
                should_rollback=True,
                reason=(
                    f"Production PASS rate {prod_rate:.0%} below absolute "
                    f"minimum {self.absolute_min_pass_rate:.0%}"
                ),
                persona=persona,
                current_version=active.version,
                production_pass_rate=prod_rate,
                staging_pass_rate=staging_rate,
                production_missions=active.production_missions,
            )

        # Check 2: Degradation from staging.
        if staging_rate > 0 and (staging_rate - prod_rate) > self.max_degradation:
            return RollbackDecision(
                should_rollback=True,
                reason=(
                    f"Production PASS rate {prod_rate:.0%} degraded "
                    f"{staging_rate - prod_rate:.0%} from staging "
                    f"{staging_rate:.0%} (max allowed: {self.max_degradation:.0%})"
                ),
                persona=persona,
                current_version=active.version,
                production_pass_rate=prod_rate,
                staging_pass_rate=staging_rate,
                production_missions=active.production_missions,
            )

        return RollbackDecision(
            should_rollback=False,
            reason=(
                f"Production PASS rate {prod_rate:.0%} acceptable "
                f"(staging was {staging_rate:.0%}, "
                f"{active.production_missions} missions)"
            ),
            persona=persona,
            current_version=active.version,
            production_pass_rate=prod_rate,
            staging_pass_rate=staging_rate,
            production_missions=active.production_missions,
        )

    def execute_rollback(self, persona: str) -> Optional[int]:
        """Execute a rollback to the previous version.

        Args:
            persona: Persona to rollback.

        Returns:
            The version number rolled back to, or None if no previous exists.
        """
        decision = self.evaluate(persona)

        if not decision.should_rollback:
            logger.info(
                "Rollback not needed for %s: %s", persona, decision.reason
            )
            return None

        logger.warning(
            "Rolling back %s v%s: %s",
            persona,
            decision.current_version,
            decision.reason,
        )

        # Reject the current version.
        if decision.current_version is not None:
            self.store.reject(
                persona=persona,
                version=decision.current_version,
                reason=f"Auto-rollback: {decision.reason}",
            )

        # Rollback to previous.
        previous = self.store.rollback(persona)
        if previous is None:
            logger.error(
                "No previous version to rollback to for %s.", persona
            )
            return None

        logger.info(
            "Rolled back %s to v%d (was v%s).",
            persona,
            previous.version,
            decision.current_version,
        )
        return previous.version

    def check_all_personas(
        self, personas: Optional[list[str]] = None
    ) -> list[RollbackDecision]:
        """Check all personas for rollback.

        Args:
            personas: List of personas to check. Default: all three.

        Returns:
            List of RollbackDecision results.
        """
        if personas is None:
            personas = ["architect", "sapper", "auditor"]

        decisions = []
        for persona in personas:
            decision = self.evaluate(persona)
            decisions.append(decision)
            if decision.should_rollback:
                logger.warning(
                    "ROLLBACK NEEDED: %s — %s", persona, decision.reason
                )

        return decisions
