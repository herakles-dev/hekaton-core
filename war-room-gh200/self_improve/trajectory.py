"""Trajectory analyser for Hekaton self-improvement scaffold.

Parses mission logs from PostgreSQL (missions + debate_rounds tables)
to extract structured (prompt, action, outcome) triples with blame
attribution per persona. Identifies failure patterns that inform
prompt mutations.

Track 2 — Gate G10.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

import psycopg2
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)


class FailureCategory(str, Enum):
    """Taxonomy of mission failure types."""

    SYNTAX = "syntax"  # SyntaxError, IndentationError
    IMPORT = "import"  # ModuleNotFoundError, ImportError
    LOGIC = "logic"  # AssertionError, test failures
    TIMEOUT = "timeout"  # Execution timeout
    FRAMEWORK = "framework"  # Wrong library/framework choice
    TEST = "test"  # Test infrastructure (conftest, fixtures, runner)
    STRUCTURE = "structure"  # File layout, import paths
    FORMAT = "format"  # Output format violation
    UNKNOWN = "unknown"


@dataclass
class RoundDetail:
    """Per-round detail from a debate."""

    round_number: int
    persona: str
    content_preview: str  # First 200 chars
    verdict: Optional[str]  # PASS/FAIL (Auditor only)
    score: Optional[float]
    token_count: int
    latency_ms: Optional[int]


@dataclass
class TrajectoryRecord:
    """Structured trajectory for a single mission."""

    mission_id: str
    target: str
    target_type: str
    mode: str
    verdict: str  # PASS or FAIL
    final_score: Optional[float]
    rounds_taken: int
    runtime_seconds: Optional[int]
    round_details: list[RoundDetail] = field(default_factory=list)
    blame_persona: Optional[str] = None
    blame_reason: Optional[str] = None
    failure_category: Optional[FailureCategory] = None
    auditor_traces: list[str] = field(default_factory=list)
    score_trend: list[float] = field(default_factory=list)


@dataclass
class FailureCluster:
    """A cluster of related failures across missions."""

    category: FailureCategory
    count: int
    missions: list[str]  # mission_ids
    blame_persona: str
    common_patterns: list[str]  # Extracted error patterns
    sample_auditor_feedback: list[str]  # Auditor traces from these failures


# Patterns for categorising failures from Auditor verdict text.
_FAILURE_PATTERNS: list[tuple[FailureCategory, list[str]]] = [
    (FailureCategory.SYNTAX, ["syntaxerror", "indentationerror", "unexpected indent"]),
    (FailureCategory.IMPORT, ["modulenotfounderror", "importerror", "no module named"]),
    (FailureCategory.LOGIC, ["assertionerror", "assertion failed", "test failed"]),
    (FailureCategory.TIMEOUT, ["timeout", "timed out", "time limit"]),
    (FailureCategory.FRAMEWORK, ["not installed", "unknown package", "wrong framework"]),
    (FailureCategory.TEST, ["no tests found", "conftest", "test runner", "pytest", "unittest"]),
    (FailureCategory.STRUCTURE, ["file not found", "import path", "module path", "package.json"]),
    (FailureCategory.FORMAT, ["missing function", "incomplete", "output format", "parse error"]),
]


def _classify_failure(texts: list[str]) -> FailureCategory:
    """Classify failure category from Auditor verdict texts.

    Scans all verdict texts for known patterns and returns the most
    frequently matched category. Falls back to UNKNOWN.
    """
    combined = " ".join(texts).lower()
    scores: dict[FailureCategory, int] = {}

    for category, patterns in _FAILURE_PATTERNS:
        for pattern in patterns:
            if pattern in combined:
                scores[category] = scores.get(category, 0) + 1

    if not scores:
        return FailureCategory.UNKNOWN

    return max(scores, key=scores.get)  # type: ignore[arg-type]


def _extract_blame(
    rounds: list[RoundDetail],
    failure_category: FailureCategory,
) -> tuple[str, str]:
    """Determine which persona is most likely responsible for the failure.

    Blame attribution algorithm:
    1. TIMEOUT → blame sapper (couldn't produce passing code in time)
    2. IMPORT/SYNTAX → blame sapper (code quality)
    3. Score decreased across rounds → blame auditor (feedback not actionable)
    4. All rounds same error → blame sapper + category
    5. Default → blame sapper

    Returns:
        (blame_persona, blame_reason) tuple.
    """
    if failure_category == FailureCategory.TIMEOUT:
        return "sapper", "Execution timed out — code too complex or infinite loop"

    if failure_category in (FailureCategory.SYNTAX, FailureCategory.IMPORT):
        return "sapper", f"Code quality issue: {failure_category.value}"

    # Check if scores decreased across Auditor rounds (feedback not actionable).
    auditor_scores = [
        r.score for r in rounds if r.persona == "auditor" and r.score is not None
    ]
    if len(auditor_scores) >= 2 and auditor_scores[-1] < auditor_scores[0]:
        return "auditor", (
            f"Score degraded {auditor_scores[0]:.2f} → {auditor_scores[-1]:.2f} "
            "— feedback may not be actionable"
        )

    # Check if Architect gave ambiguous decomposition (heuristic: Sapper
    # output didn't change significantly between rounds = confused).
    sapper_contents = [r.content_preview for r in rounds if r.persona == "sapper"]
    if len(sapper_contents) >= 2:
        # Simple heuristic: if Sapper's output barely changed, it's stuck.
        overlap = len(set(sapper_contents[0].split()) & set(sapper_contents[-1].split()))
        total = max(len(sapper_contents[0].split()), 1)
        if overlap / total > 0.8:
            return "architect", "Sapper output unchanged between rounds — unclear task decomposition"

    return "sapper", f"Code generation failure: {failure_category.value}"


class TrajectoryAnalyser:
    """Analyse mission trajectories for self-improvement triggers.

    Usage::

        analyser = TrajectoryAnalyser(database_url="...")
        # Get recent trajectories
        trajectories = analyser.get_trajectories(limit=20)
        # Analyse failure patterns
        clusters = analyser.cluster_failures(trajectories)
        # Check if evolution should trigger
        should_evolve, cluster = analyser.should_trigger_evolution(
            window=5, threshold=0.30
        )
    """

    def __init__(self, database_url: str = "postgresql://hekaton@localhost:5470/hekaton"):
        self.database_url = database_url
        self._conn: Optional[psycopg2.extensions.connection] = None

    @property
    def conn(self) -> psycopg2.extensions.connection:
        """Lazy database connection."""
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.database_url)
            self._conn.autocommit = True
        return self._conn

    def get_trajectories(
        self,
        limit: int = 20,
        target_type: Optional[str] = None,
        verdict_filter: Optional[str] = None,
    ) -> list[TrajectoryRecord]:
        """Fetch recent mission trajectories with round details.

        Args:
            limit: Maximum number of missions to fetch.
            target_type: Filter by target type (None = all).
            verdict_filter: Filter by verdict: 'PASS', 'FAIL', or None (all).

        Returns:
            List of TrajectoryRecord, newest first.
        """
        conditions = ["m.completed_at IS NOT NULL"]
        params: list = []

        if target_type:
            conditions.append("m.target_type = %s")
            params.append(target_type)
        if verdict_filter:
            is_pass = verdict_filter.upper() == "PASS"
            conditions.append("m.success = %s")
            params.append(is_pass)

        where_clause = " AND ".join(conditions)
        params.append(limit)

        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""SELECT mission_id, target, target_type, mode, success,
                           final_auditor_score, debate_rounds_count, runtime_seconds
                    FROM missions m
                    WHERE {where_clause}
                    ORDER BY m.completed_at DESC
                    LIMIT %s""",
                params,
            )
            missions = cur.fetchall()

        trajectories = []
        for m in missions:
            rounds = self._get_round_details(m["mission_id"])
            verdict = "PASS" if m["success"] else "FAIL"

            # Extract Auditor traces and score trend.
            auditor_traces = []
            score_trend = []
            for r in rounds:
                if r.persona == "auditor":
                    if r.verdict == "FAIL":
                        auditor_traces.append(r.content_preview)
                    if r.score is not None:
                        score_trend.append(r.score)

            # Blame attribution for FAIL missions.
            blame_persona = None
            blame_reason = None
            failure_category = None
            if verdict == "FAIL":
                failure_category = _classify_failure(auditor_traces)
                blame_persona, blame_reason = _extract_blame(rounds, failure_category)

            trajectories.append(
                TrajectoryRecord(
                    mission_id=m["mission_id"],
                    target=m["target"],
                    target_type=m["target_type"] or "unknown",
                    mode=m["mode"],
                    verdict=verdict,
                    final_score=m["final_auditor_score"],
                    rounds_taken=m["debate_rounds_count"] or len(rounds),
                    runtime_seconds=m["runtime_seconds"],
                    round_details=rounds,
                    blame_persona=blame_persona,
                    blame_reason=blame_reason,
                    failure_category=failure_category,
                    auditor_traces=auditor_traces,
                    score_trend=score_trend,
                )
            )

        return trajectories

    def _get_round_details(self, mission_id: str) -> list[RoundDetail]:
        """Fetch debate round details for a mission."""
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """SELECT round_number, persona, content, verdict, score,
                          token_count, latency_ms
                   FROM debate_rounds
                   WHERE mission_id = %s
                   ORDER BY round_number, id""",
                (mission_id,),
            )
            rows = cur.fetchall()

        return [
            RoundDetail(
                round_number=r["round_number"],
                persona=r["persona"],
                content_preview=r["content"][:200] if r["content"] else "",
                verdict=r["verdict"],
                score=r["score"],
                token_count=r["token_count"],
                latency_ms=r["latency_ms"],
            )
            for r in rows
        ]

    def cluster_failures(
        self,
        trajectories: list[TrajectoryRecord],
    ) -> list[FailureCluster]:
        """Cluster FAIL trajectories by failure category.

        Groups failures by their classified category and returns clusters
        sorted by count (highest frequency first).

        Args:
            trajectories: List of trajectories (mix of PASS and FAIL).

        Returns:
            List of FailureCluster, one per distinct category found.
        """
        clusters: dict[FailureCategory, FailureCluster] = {}

        for t in trajectories:
            if t.verdict != "FAIL" or t.failure_category is None:
                continue

            cat = t.failure_category
            if cat not in clusters:
                clusters[cat] = FailureCluster(
                    category=cat,
                    count=0,
                    missions=[],
                    blame_persona=t.blame_persona or "sapper",
                    common_patterns=[],
                    sample_auditor_feedback=[],
                )

            cluster = clusters[cat]
            cluster.count += 1
            cluster.missions.append(t.mission_id)

            # Collect unique patterns from auditor traces.
            for trace in t.auditor_traces:
                if trace and trace not in cluster.sample_auditor_feedback:
                    cluster.sample_auditor_feedback.append(trace)
                    if len(cluster.sample_auditor_feedback) >= 5:
                        break

            if t.blame_reason and t.blame_reason not in cluster.common_patterns:
                cluster.common_patterns.append(t.blame_reason)

        result = sorted(clusters.values(), key=lambda c: c.count, reverse=True)
        return result

    def should_trigger_evolution(
        self,
        window: int = 5,
        threshold: float = 0.30,
        target_type: Optional[str] = None,
    ) -> tuple[bool, Optional[FailureCluster]]:
        """Check if prompt evolution should be triggered.

        Evolution triggers when FAIL rate exceeds threshold over the last
        N missions of the same target type.

        Args:
            window: Number of recent missions to check.
            threshold: FAIL rate threshold (0.0-1.0).
            target_type: Filter to specific target type (None = all).

        Returns:
            (should_evolve, dominant_failure_cluster) tuple.
        """
        trajectories = self.get_trajectories(
            limit=window, target_type=target_type
        )

        if len(trajectories) < window:
            logger.debug(
                "Only %d missions available (need %d) — skipping evolution check.",
                len(trajectories),
                window,
            )
            return False, None

        fail_count = sum(1 for t in trajectories if t.verdict == "FAIL")
        fail_rate = fail_count / len(trajectories)

        if fail_rate < threshold:
            logger.debug(
                "FAIL rate %.1f%% < threshold %.1f%% — no evolution needed.",
                fail_rate * 100,
                threshold * 100,
            )
            return False, None

        # Cluster the failures to find the dominant pattern.
        clusters = self.cluster_failures(trajectories)
        if not clusters:
            return False, None

        dominant = clusters[0]
        logger.info(
            "Evolution trigger: FAIL rate %.1f%% (%d/%d), dominant cluster: %s (%d failures, blame: %s).",
            fail_rate * 100,
            fail_count,
            len(trajectories),
            dominant.category.value,
            dominant.count,
            dominant.blame_persona,
        )

        return True, dominant

    def get_failure_summary(
        self,
        trajectories: Optional[list[TrajectoryRecord]] = None,
        limit: int = 10,
    ) -> str:
        """Generate a human-readable failure summary for the OPRO meta-prompt.

        Args:
            trajectories: Pre-fetched trajectories (or None to fetch).
            limit: How many missions to include.

        Returns:
            Formatted summary string for prompt generator input.
        """
        if trajectories is None:
            trajectories = self.get_trajectories(limit=limit, verdict_filter="FAIL")

        if not trajectories:
            return "No recent failures found."

        clusters = self.cluster_failures(trajectories)
        lines = [f"Recent failures ({len(trajectories)} missions analysed):"]

        for cluster in clusters[:3]:
            lines.append(
                f"\n  [{cluster.category.value}] {cluster.count} failures "
                f"(blame: {cluster.blame_persona})"
            )
            for pattern in cluster.common_patterns[:2]:
                lines.append(f"    - {pattern}")
            for feedback in cluster.sample_auditor_feedback[:2]:
                lines.append(f"    Auditor: \"{feedback[:150]}\"")

        return "\n".join(lines)

    def close(self) -> None:
        """Close the database connection."""
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
