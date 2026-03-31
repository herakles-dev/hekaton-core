"""Meta-evaluation layer — runtime self-awareness for the War Room.

Tracks quality trends, detects loops, monitors progress, and auto-triggers
prompt evolution when performance degrades.

Part of Track 3, Phase 5 (Gate G15).

Usage:
    meta = MetaEval()
    meta.record_mission("WR-001", passed=True, score=0.85, rounds=2, artifact_hash="abc123")
    meta.record_mission("WR-002", passed=False, score=0.35, rounds=5, artifact_hash="def456")

    trend = meta.get_quality_trend()       # Sliding window PASS rate + direction
    loops = meta.check_loops()             # Detect repeated failures
    should_evolve = meta.should_trigger_evolution()  # Auto-OPRO check
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class MissionRecord:
    """Single mission outcome for trend tracking."""
    mission_id: str
    passed: bool
    score: float
    rounds: int
    artifact_hash: str  # Hash of Sapper's final output (for loop detection)
    timestamp: float = field(default_factory=time.time)
    target_type: str = ""
    formation: str = ""


@dataclass
class QualityTrend:
    """Quality trend analysis over a sliding window."""
    window_size: int
    total_missions: int
    pass_count: int
    pass_rate: float
    avg_score: float
    avg_rounds: float
    direction: str  # "improving", "stable", "degrading"
    score_delta: float  # Change vs previous window
    consecutive_failures: int


@dataclass
class LoopDetection:
    """Loop detection result."""
    is_looping: bool
    duplicate_hash: str | None = None
    duplicate_count: int = 0
    first_seen_mission: str | None = None
    recommendation: str = ""


class MetaEval:
    """Runtime self-awareness for the War Room.

    Maintains a sliding window of mission outcomes, detects quality
    trends, identifies loops (repeated identical outputs), and
    determines when to trigger OPRO prompt evolution.
    """

    def __init__(
        self,
        window_size: int = 10,
        evolution_threshold: float = 0.40,
        evolution_cooldown_missions: int = 10,
        loop_threshold: int = 2,
        degradation_delta: float = -0.15,
    ):
        self.window_size = window_size
        self.evolution_threshold = evolution_threshold
        self.evolution_cooldown_missions = evolution_cooldown_missions
        self.loop_threshold = loop_threshold
        self.degradation_delta = degradation_delta

        self._history: deque[MissionRecord] = deque(maxlen=200)
        self._artifact_hashes: dict[str, list[str]] = {}  # hash -> [mission_ids]
        self._last_evolution_idx: int = 0  # Index of last OPRO trigger
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record_mission(
        self,
        mission_id: str,
        passed: bool,
        score: float,
        rounds: int,
        artifact_hash: str | None = None,
        target_type: str = "",
        formation: str = "",
        artifact_preview: str = "",
    ):
        """Record a completed mission outcome."""
        if artifact_hash is None and artifact_preview:
            artifact_hash = hashlib.sha256(artifact_preview[:500].encode()).hexdigest()[:16]
        elif artifact_hash is None:
            artifact_hash = ""

        record = MissionRecord(
            mission_id=mission_id,
            passed=passed,
            score=score,
            rounds=rounds,
            artifact_hash=artifact_hash,
            target_type=target_type,
            formation=formation,
        )

        with self._lock:
            self._history.append(record)

            # Track artifact hashes for loop detection
            if artifact_hash:
                if artifact_hash not in self._artifact_hashes:
                    self._artifact_hashes[artifact_hash] = []
                self._artifact_hashes[artifact_hash].append(mission_id)

        logger.info(
            "MetaEval: recorded %s — %s (score=%.2f, rounds=%d, hash=%s)",
            mission_id, "PASS" if passed else "FAIL", score, rounds, artifact_hash[:8] if artifact_hash else "none",
        )

    # ------------------------------------------------------------------
    # Quality Trend Analysis
    # ------------------------------------------------------------------

    def get_quality_trend(self, window: int | None = None) -> QualityTrend:
        """Compute quality trend over the sliding window."""
        w = window or self.window_size

        with self._lock:
            recent = list(self._history)[-w:] if len(self._history) >= w else list(self._history)

        if not recent:
            return QualityTrend(
                window_size=w, total_missions=0, pass_count=0,
                pass_rate=0.0, avg_score=0.0, avg_rounds=0.0,
                direction="unknown", score_delta=0.0, consecutive_failures=0,
            )

        pass_count = sum(1 for r in recent if r.passed)
        pass_rate = pass_count / len(recent)
        avg_score = sum(r.score for r in recent) / len(recent)
        avg_rounds = sum(r.rounds for r in recent) / len(recent)

        # Consecutive failures (from most recent)
        consecutive_failures = 0
        for r in reversed(recent):
            if not r.passed:
                consecutive_failures += 1
            else:
                break

        # Direction: compare first half vs second half of window
        direction = "stable"
        score_delta = 0.0
        if len(recent) >= 4:
            mid = len(recent) // 2
            first_half = recent[:mid]
            second_half = recent[mid:]
            first_avg = sum(r.score for r in first_half) / len(first_half)
            second_avg = sum(r.score for r in second_half) / len(second_half)
            score_delta = second_avg - first_avg

            if score_delta > 0.10:
                direction = "improving"
            elif score_delta < -0.10:
                direction = "degrading"

        return QualityTrend(
            window_size=w,
            total_missions=len(recent),
            pass_count=pass_count,
            pass_rate=pass_rate,
            avg_score=avg_score,
            avg_rounds=avg_rounds,
            direction=direction,
            score_delta=score_delta,
            consecutive_failures=consecutive_failures,
        )

    # ------------------------------------------------------------------
    # Loop Detection
    # ------------------------------------------------------------------

    def check_loops(self, project_scope: str | None = None) -> LoopDetection:
        """Detect if the system is generating identical outputs repeatedly."""
        with self._lock:
            # Check recent artifact hashes for duplicates
            recent = list(self._history)[-self.window_size:]

        if not recent:
            return LoopDetection(is_looping=False)

        # Filter by project/target_type if scoped
        if project_scope:
            recent = [r for r in recent if r.target_type == project_scope]

        # Count hash occurrences in recent window
        hash_counts: dict[str, list[str]] = {}
        for r in recent:
            if r.artifact_hash:
                if r.artifact_hash not in hash_counts:
                    hash_counts[r.artifact_hash] = []
                hash_counts[r.artifact_hash].append(r.mission_id)

        # Find duplicates above threshold
        for h, missions in hash_counts.items():
            if len(missions) >= self.loop_threshold:
                return LoopDetection(
                    is_looping=True,
                    duplicate_hash=h,
                    duplicate_count=len(missions),
                    first_seen_mission=missions[0],
                    recommendation=(
                        f"Sapper generated identical output {len(missions)} times "
                        f"(hash {h[:8]}). Consider: escalate to API, modify prompt, "
                        f"or skip this target type."
                    ),
                )

        return LoopDetection(is_looping=False)

    # ------------------------------------------------------------------
    # Auto-OPRO Trigger
    # ------------------------------------------------------------------

    def should_trigger_evolution(self) -> bool:
        """Check if OPRO prompt evolution should be triggered.

        Returns True when:
        1. PASS rate drops below evolution_threshold (default 40%)
        2. At least window_size missions have been recorded
        3. Cooldown period has elapsed since last trigger
        """
        with self._lock:
            total = len(self._history)

        if total < self.window_size:
            return False  # Not enough data

        # Cooldown check
        missions_since_last = total - self._last_evolution_idx
        if missions_since_last < self.evolution_cooldown_missions:
            return False

        trend = self.get_quality_trend()

        if trend.pass_rate < self.evolution_threshold:
            logger.warning(
                "MetaEval: PASS rate %.1f%% < threshold %.1f%% — recommending OPRO evolution",
                trend.pass_rate * 100, self.evolution_threshold * 100,
            )
            return True

        # Also trigger on sustained degradation
        if trend.direction == "degrading" and trend.score_delta < self.degradation_delta:
            logger.warning(
                "MetaEval: Quality degrading (delta=%.3f) — recommending OPRO evolution",
                trend.score_delta,
            )
            return True

        return False

    def mark_evolution_triggered(self):
        """Record that OPRO was triggered (resets cooldown)."""
        with self._lock:
            self._last_evolution_idx = len(self._history)
        logger.info("MetaEval: OPRO evolution triggered at mission index %d", self._last_evolution_idx)

    # ------------------------------------------------------------------
    # Adaptive Timeout
    # ------------------------------------------------------------------

    def recommend_timeout(self, base_timeout_s: int = 300) -> int:
        """Recommend debate round timeout based on quality trends.

        If quality is improving and PASS rate is high, allow shorter timeouts.
        If quality is degrading, allow longer timeouts to give models more time.
        """
        trend = self.get_quality_trend()

        if trend.total_missions < 3:
            return base_timeout_s

        if trend.pass_rate >= 0.70 and trend.direction == "improving":
            # High quality — can tighten timeout
            return max(int(base_timeout_s * 0.8), 120)
        elif trend.pass_rate < 0.30 or trend.consecutive_failures >= 3:
            # Low quality — give more time
            return min(int(base_timeout_s * 1.5), 600)
        elif trend.direction == "degrading":
            return min(int(base_timeout_s * 1.3), 500)

        return base_timeout_s

    # ------------------------------------------------------------------
    # Progress Tracking
    # ------------------------------------------------------------------

    def get_session_progress(self) -> dict:
        """Get overall session progress summary."""
        with self._lock:
            all_records = list(self._history)

        if not all_records:
            return {"missions": 0, "pass_rate": 0.0, "status": "no_data"}

        total = len(all_records)
        passed = sum(1 for r in all_records if r.passed)
        pass_rate = passed / total

        # Per target-type breakdown
        by_type: dict[str, dict] = {}
        for r in all_records:
            tt = r.target_type or "unknown"
            if tt not in by_type:
                by_type[tt] = {"total": 0, "passed": 0}
            by_type[tt]["total"] += 1
            if r.passed:
                by_type[tt]["passed"] += 1

        trend = self.get_quality_trend()
        loops = self.check_loops()

        return {
            "missions": total,
            "passed": passed,
            "pass_rate": round(pass_rate, 3),
            "avg_score": round(trend.avg_score, 3),
            "avg_rounds": round(trend.avg_rounds, 1),
            "direction": trend.direction,
            "consecutive_failures": trend.consecutive_failures,
            "is_looping": loops.is_looping,
            "loop_detail": loops.recommendation if loops.is_looping else None,
            "evolution_recommended": self.should_trigger_evolution(),
            "by_target_type": by_type,
            "status": "healthy" if pass_rate >= 0.50 else "degraded" if pass_rate >= 0.25 else "critical",
        }

    # ------------------------------------------------------------------
    # Prometheus Metrics Export
    # ------------------------------------------------------------------

    def prometheus_metrics(self) -> str:
        """Generate Prometheus-format metrics for the meta-eval layer."""
        progress = self.get_session_progress()
        trend = self.get_quality_trend()
        lines = [
            "# HELP hekaton_meta_pass_rate PASS rate over sliding window",
            "# TYPE hekaton_meta_pass_rate gauge",
            f"hekaton_meta_pass_rate {trend.pass_rate:.4f}",
            "",
            "# HELP hekaton_meta_avg_score Average auditor score over window",
            "# TYPE hekaton_meta_avg_score gauge",
            f"hekaton_meta_avg_score {trend.avg_score:.4f}",
            "",
            "# HELP hekaton_meta_consecutive_failures Consecutive mission failures",
            "# TYPE hekaton_meta_consecutive_failures gauge",
            f"hekaton_meta_consecutive_failures {trend.consecutive_failures}",
            "",
            "# HELP hekaton_meta_total_missions Total missions recorded",
            "# TYPE hekaton_meta_total_missions counter",
            f"hekaton_meta_total_missions {progress['missions']}",
            "",
            "# HELP hekaton_meta_loop_detected Whether output loop is detected",
            "# TYPE hekaton_meta_loop_detected gauge",
            f"hekaton_meta_loop_detected {1 if progress['is_looping'] else 0}",
            "",
            "# HELP hekaton_meta_evolution_recommended Whether OPRO should trigger",
            "# TYPE hekaton_meta_evolution_recommended gauge",
            f"hekaton_meta_evolution_recommended {1 if progress['evolution_recommended'] else 0}",
            "",
        ]
        return "\n".join(lines)
