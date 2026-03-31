"""Confidence-based autonomy system for the Hekaton War Room.

Implements V11 A0-A4 autonomy levels based on Auditor confidence scores
and false positive rates from mission history.

Levels:
    A0 (Manual):     Human-in-the-loop -- every SITREP requires approval
    A1 (Guided):     Auditor-gated -- avg score >= 0.75 auto-approves same-type missions
    A2 (Supervised): Confidence-gated -- avg score >= 0.85 AND avg FPR < 0.10
    A3 (Trusted):    Autonomous -- after G5 PASS (24hr endurance)
    A4 (Autonomous): Self-improving -- after G10 PASS (prompt evolution)
"""

from dataclasses import dataclass
from enum import IntEnum
from typing import Optional

import psycopg2


class AutonomyLevel(IntEnum):
    A0_MANUAL = 0
    A1_GUIDED = 1
    A2_SUPERVISED = 2
    A3_TRUSTED = 3
    A4_AUTONOMOUS = 4


@dataclass
class AutonomyDecision:
    """Result of an autonomy check."""
    level: AutonomyLevel
    auto_approve: bool
    reason: str
    avg_score: Optional[float] = None
    avg_fpr: Optional[float] = None
    mission_count: int = 0


def should_auto_approve(
    target_type: str,
    database_url: str = "postgresql://hekaton@localhost:5470/hekaton",
    min_missions_a1: int = 5,
    min_missions_a2: int = 10,
    score_threshold_a1: float = 0.75,
    score_threshold_a2: float = 0.85,
    fpr_threshold_a2: float = 0.10,
) -> AutonomyDecision:
    """Decide whether a mission for this target type can auto-approve.

    Queries the autonomy_state table for aggregated history. Falls back to
    querying missions table directly if autonomy_state has no entry.

    Args:
        target_type: Target classification (e.g., 'elf-binary')
        database_url: PostgreSQL connection string
        min_missions_a1: Minimum successful missions for A1
        min_missions_a2: Minimum successful missions for A2
        score_threshold_a1: Minimum avg Auditor score for A1
        score_threshold_a2: Minimum avg Auditor score for A2
        fpr_threshold_a2: Maximum avg FPR for A2

    Returns:
        AutonomyDecision with level, auto_approve flag, and reasoning.
    """
    try:
        conn = psycopg2.connect(database_url)
        conn.autocommit = True
    except psycopg2.Error:
        return AutonomyDecision(
            level=AutonomyLevel.A0_MANUAL,
            auto_approve=False,
            reason="Database unavailable -- defaulting to A0 (manual)",
        )

    try:
        with conn.cursor() as cur:
            # Check autonomy_state first
            cur.execute(
                """SELECT autonomy_level, total_missions, successful_missions,
                          avg_auditor_score, avg_fpr
                   FROM autonomy_state
                   WHERE target_type = %s""",
                (target_type,),
            )
            row = cur.fetchone()

            if row is None:
                # No history for this target type -- check missions table directly
                cur.execute(
                    """SELECT COUNT(*) as total,
                              COUNT(*) FILTER (WHERE success = true) as successful,
                              AVG(final_auditor_score) as avg_score
                       FROM missions
                       WHERE target_type = %s AND completed_at IS NOT NULL""",
                    (target_type,),
                )
                stats = cur.fetchone()
                total = stats[0] or 0
                successful = stats[1] or 0
                avg_score = stats[2]
                avg_fpr = None  # No FPR data without validation runs
            else:
                _level, total, successful, avg_score, avg_fpr = row

        if total == 0:
            return AutonomyDecision(
                level=AutonomyLevel.A0_MANUAL,
                auto_approve=False,
                reason=f"No mission history for target type '{target_type}' -- A0 (manual)",
                mission_count=0,
            )

        # A2 check: high confidence + low FPR + enough missions
        if (
            total >= min_missions_a2
            and avg_score is not None
            and avg_score >= score_threshold_a2
            and avg_fpr is not None
            and avg_fpr < fpr_threshold_a2
        ):
            return AutonomyDecision(
                level=AutonomyLevel.A2_SUPERVISED,
                auto_approve=True,
                reason=f"A2: {total} missions, avg_score={avg_score:.2f}, avg_fpr={avg_fpr:.2f}",
                avg_score=avg_score,
                avg_fpr=avg_fpr,
                mission_count=total,
            )

        # A1 check: decent score + enough missions
        if (
            total >= min_missions_a1
            and avg_score is not None
            and avg_score >= score_threshold_a1
        ):
            return AutonomyDecision(
                level=AutonomyLevel.A1_GUIDED,
                auto_approve=True,
                reason=f"A1: {total} missions, avg_score={avg_score:.2f}",
                avg_score=avg_score,
                avg_fpr=avg_fpr,
                mission_count=total,
            )

        # Not enough history or scores too low
        return AutonomyDecision(
            level=AutonomyLevel.A0_MANUAL,
            auto_approve=False,
            reason=f"A0: {total} missions (need {min_missions_a1}), avg_score={avg_score or 0:.2f}",
            avg_score=avg_score,
            avg_fpr=avg_fpr,
            mission_count=total,
        )

    finally:
        conn.close()


def update_autonomy_state(
    target_type: str,
    database_url: str = "postgresql://hekaton@localhost:5470/hekaton",
) -> None:
    """Refresh autonomy_state for a target type from mission history.

    Call after mission completion to update aggregated stats.

    Args:
        target_type: Target classification to refresh
        database_url: PostgreSQL connection string
    """
    conn = psycopg2.connect(database_url)
    conn.autocommit = False  # explicit transaction for atomic SELECT + upsert

    try:
        with conn:  # psycopg2 context manager = transaction (commit on exit, rollback on exception)
            with conn.cursor() as cur:
                # Aggregate from missions table
                cur.execute(
                    """SELECT COUNT(*) as total,
                              COUNT(*) FILTER (WHERE success = true) as successful,
                              AVG(final_auditor_score) as avg_score
                       FROM missions
                       WHERE target_type = %s AND completed_at IS NOT NULL""",
                    (target_type,),
                )
                stats = cur.fetchone()
                total = stats[0] or 0
                successful = stats[1] or 0
                avg_score = stats[2] or 0.0

                # Determine autonomy level
                decision = should_auto_approve(target_type, database_url)

                # Upsert autonomy_state
                cur.execute(
                    """INSERT INTO autonomy_state
                       (target_type, autonomy_level, total_missions, successful_missions,
                        avg_auditor_score, last_updated)
                       VALUES (%s, %s, %s, %s, %s, NOW())
                       ON CONFLICT (target_type)
                       DO UPDATE SET
                           autonomy_level = EXCLUDED.autonomy_level,
                           total_missions = EXCLUDED.total_missions,
                           successful_missions = EXCLUDED.successful_missions,
                           avg_auditor_score = EXCLUDED.avg_auditor_score,
                           last_updated = NOW()""",
                    (target_type, int(decision.level), total, successful, avg_score),
                )
    finally:
        conn.close()
