"""Calibration module for Hekaton hybrid LLM router.

Scans past endurance/mission result directories, aggregates pass rates by
complexity bucket, language, and goal-type keyword, and computes the optimal
complexity threshold that achieves a target cost-reduction percentage.

Works standalone — no database or network required.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Goal-type keywords to extract from task strings
_GOAL_TYPE_KEYWORDS: list[str] = [
    "REST API",
    "Flask app",
    "FastAPI",
    "CRUD",
    "authentication",
    "JWT",
    "database",
    "websocket",
    "async",
    "calculator",
    "fibonacci",
    "hello world",
    "CLI tool",
    "test suite",
    "pytest",
    "data pipeline",
    "machine learning",
    "compiler",
    "distributed",
]

# Map complexity level labels (from ComplexityScorer) to expected score ranges
_LEVEL_RANGES: dict[str, tuple[float, float]] = {
    "trivial": (0.00, 0.20),
    "simple":  (0.20, 0.40),
    "medium":  (0.40, 0.60),
    "complex": (0.60, 0.80),
    "novel":   (0.80, 1.01),
}


def _extract_goal_types(task: str) -> list[str]:
    """Return goal-type keywords found in a task string (case-insensitive)."""
    task_lower = task.lower()
    return [kw for kw in _GOAL_TYPE_KEYWORDS if kw.lower() in task_lower]


def _infer_language(task: str, default: str = "python") -> str:
    """Infer the target language from a task string."""
    task_lower = task.lower()
    for lang in ("node.js", "nodejs", "javascript", "typescript", "rust",
                 "go", "java", "c++", "cpp", "c#", "ruby", "python"):
        if lang in task_lower:
            return lang
    return default


def _infer_complexity_level(score: Optional[float]) -> str:
    """Map a score (0–1) back to a complexity level label."""
    if score is None:
        return "medium"
    for level, (lo, hi) in _LEVEL_RANGES.items():
        if lo <= score < hi:
            return level
    return "novel"


class RouterCalibration:
    """Analyse past mission results to calibrate the routing threshold.

    Scans directories produced by the War Room endurance runner.  Each
    evidence JSON contains: task, final_verdict ("PASS"/"FAIL"), final_score,
    rounds_taken, and config details.

    Usage::

        cal = RouterCalibration()
        data = cal.calibrate_from_results(Path(os.environ.get("HEKATON_ROOT", ".")) / "results")
        threshold = cal.optimal_threshold(data, target_cost_reduction=0.40)
        cal.save(data, Path("calibration.json"))
    """

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def calibrate_from_results(self, results_dir: Path) -> dict:
        """Scan endurance result directories and aggregate pass-rate data.

        Recursively finds all evidence*.json files under results_dir.  Parses
        each for task, verdict, score, and rounds.  Aggregates statistics by
        complexity level, language, and goal-type keyword.

        Args:
            results_dir: Root results directory (e.g. Path("results/")).

        Returns:
            Calibration dict::

                {
                    "by_complexity": {
                        "simple": {"count": 12, "pass_rate": 0.83, "avg_score": 0.91},
                        ...
                    },
                    "by_language": {
                        "python": {"count": 40, "pass_rate": 0.72},
                        ...
                    },
                    "by_goal_type": {
                        "REST API": {"count": 18, "pass_rate": 0.72, "avg_score": 0.85},
                        ...
                    },
                    "total_missions": 55,
                    "overall_pass_rate": 0.65,
                }
        """
        evidence_files = list(results_dir.rglob("evidence*.json"))
        logger.info(
            "RouterCalibration: scanning %d evidence files in %s",
            len(evidence_files), results_dir,
        )

        records: list[dict] = []
        for ef in evidence_files:
            rec = self._parse_evidence(ef)
            if rec is not None:
                records.append(rec)

        if not records:
            logger.warning(
                "RouterCalibration: no parseable evidence files found under %s",
                results_dir,
            )
            return self._empty_calibration()

        return self._aggregate(records)

    def optimal_threshold(
        self,
        calibration: dict,
        target_cost_reduction: float = 0.40,
    ) -> float:
        """Find the complexity threshold that meets the cost-reduction target.

        Tasks below the threshold are routed local (free).  Tasks above are
        routed to API (paid).  Iterates candidate thresholds from 0.1 to 0.9
        in steps of 0.05 and picks the highest threshold where:

        - API fraction of calls <= (1 - target_cost_reduction)
        - PASS rate for local-routed tasks >= 50% (quality floor)

        If no threshold meets both constraints, returns 0.60 as a safe
        default (complex+ tasks go to API, simple/medium stay local).

        Args:
            calibration: Output of calibrate_from_results().
            target_cost_reduction: Fraction of API cost to save (0.40 = 40%).

        Returns:
            Optimal threshold float in [0.0, 1.0].
        """
        by_complexity = calibration.get("by_complexity", {})
        if not by_complexity:
            logger.warning(
                "RouterCalibration.optimal_threshold: no complexity data, "
                "returning default 0.60"
            )
            return 0.60

        # Build a sorted list of (midpoint_score, count, pass_rate) for each level
        level_stats: list[tuple[float, int, float]] = []
        for level, (lo, hi) in _LEVEL_RANGES.items():
            data = by_complexity.get(level, {})
            count = data.get("count", 0)
            pass_rate = data.get("pass_rate", 0.5)
            midpoint = (lo + hi) / 2.0
            level_stats.append((midpoint, count, pass_rate))

        level_stats.sort(key=lambda x: x[0])  # ascending by score midpoint
        total_count = sum(x[1] for x in level_stats)

        if total_count == 0:
            return 0.60

        best_threshold = 0.60
        candidates = [round(t * 0.05, 2) for t in range(2, 19)]  # 0.10 .. 0.90

        for threshold in candidates:
            # Calls above threshold → API (paid)
            api_calls = sum(c for (s, c, _) in level_stats if s > threshold)
            api_fraction = api_calls / total_count if total_count > 0 else 0.0
            cost_reduction = 1.0 - api_fraction

            # Pass rate for tasks routed local (score <= threshold)
            local_weighted_pass = sum(
                c * p for (s, c, p) in level_stats if s <= threshold
            )
            local_total = sum(c for (s, c, _) in level_stats if s <= threshold)
            local_pass_rate = (
                local_weighted_pass / local_total if local_total > 0 else 0.0
            )

            if cost_reduction >= target_cost_reduction and local_pass_rate >= 0.50:
                best_threshold = threshold

        logger.info(
            "RouterCalibration.optimal_threshold: selected %.2f "
            "(target cost reduction: %.0f%%)",
            best_threshold, target_cost_reduction * 100,
        )
        return best_threshold

    def save(self, calibration: dict, path: Path) -> None:
        """Save calibration data as JSON.

        Args:
            calibration: Output of calibrate_from_results().
            path: Destination JSON file path.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(calibration, f, indent=2)
        logger.info("RouterCalibration: saved to %s", path)

    def load(self, path: Path) -> dict:
        """Load calibration data from a JSON file.

        Args:
            path: Path to previously saved calibration JSON.

        Returns:
            Calibration dict, or an empty calibration dict if the file does
            not exist or is malformed.
        """
        if not path.exists():
            logger.warning("RouterCalibration.load: file not found: %s", path)
            return self._empty_calibration()
        try:
            with open(path) as f:
                data = json.load(f)
            logger.info(
                "RouterCalibration: loaded from %s (%d missions)",
                path, data.get("total_missions", 0),
            )
            return data
        except (json.JSONDecodeError, OSError) as exc:
            logger.error("RouterCalibration.load: failed to parse %s: %s", path, exc)
            return self._empty_calibration()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_evidence(self, path: Path) -> Optional[dict]:
        """Parse a single evidence JSON file into a normalised record dict.

        Returns None if the file is missing required fields.
        """
        try:
            with open(path) as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            logger.debug("RouterCalibration: skip %s (%s)", path, exc)
            return None

        # Support both "task" (G4+ format) and "objective" (G3 format)
        task = data.get("task") or data.get("objective") or ""
        if not task:
            return None

        verdict_raw = data.get("final_verdict", "")
        passed = verdict_raw.upper() == "PASS"

        final_score: Optional[float] = None
        raw_score = data.get("final_score")
        if raw_score is not None:
            try:
                final_score = float(raw_score)
            except (TypeError, ValueError):
                pass

        rounds_taken: Optional[int] = None
        raw_rounds = data.get("rounds_taken")
        if raw_rounds is not None:
            try:
                rounds_taken = int(raw_rounds)
            except (TypeError, ValueError):
                pass

        language = _infer_language(task)
        goal_types = _extract_goal_types(task)

        return {
            "task": task,
            "passed": passed,
            "final_score": final_score,
            "rounds_taken": rounds_taken,
            "language": language,
            "goal_types": goal_types,
        }

    def _aggregate(self, records: list[dict]) -> dict:
        """Aggregate parsed records into the calibration summary dict."""
        total = len(records)
        total_pass = sum(1 for r in records if r["passed"])
        overall_pass_rate = total_pass / total if total > 0 else 0.0

        # by_complexity — bucket tasks by their inferred complexity level
        # We use final_score as a proxy for actual complexity
        by_complexity: dict[str, dict] = {
            level: {"count": 0, "pass_count": 0, "total_score": 0.0}
            for level in _LEVEL_RANGES
        }
        for r in records:
            level = _infer_complexity_level(r.get("final_score"))
            entry = by_complexity[level]
            entry["count"] += 1
            entry["pass_count"] += int(r["passed"])
            if r.get("final_score") is not None:
                entry["total_score"] += r["final_score"]

        by_complexity_out: dict[str, dict] = {}
        for level, entry in by_complexity.items():
            cnt = entry["count"]
            if cnt == 0:
                continue
            pass_rate = entry["pass_count"] / cnt
            avg_score = entry["total_score"] / cnt
            by_complexity_out[level] = {
                "count": cnt,
                "pass_rate": round(pass_rate, 4),
                "avg_score": round(avg_score, 4),
            }

        # by_language
        lang_acc: dict[str, dict] = {}
        for r in records:
            lang = r.get("language", "python")
            if lang not in lang_acc:
                lang_acc[lang] = {"count": 0, "pass_count": 0}
            lang_acc[lang]["count"] += 1
            lang_acc[lang]["pass_count"] += int(r["passed"])

        by_language: dict[str, dict] = {
            lang: {
                "count": e["count"],
                "pass_rate": round(e["pass_count"] / e["count"], 4),
            }
            for lang, e in lang_acc.items()
            if e["count"] > 0
        }

        # by_goal_type
        goal_acc: dict[str, dict] = {}
        for r in records:
            for gt in r.get("goal_types", []):
                if gt not in goal_acc:
                    goal_acc[gt] = {"count": 0, "pass_count": 0, "total_score": 0.0}
                goal_acc[gt]["count"] += 1
                goal_acc[gt]["pass_count"] += int(r["passed"])
                if r.get("final_score") is not None:
                    goal_acc[gt]["total_score"] += r["final_score"]

        by_goal_type: dict[str, dict] = {}
        for gt, e in goal_acc.items():
            cnt = e["count"]
            if cnt == 0:
                continue
            pass_rate = e["pass_count"] / cnt
            avg_score = e["total_score"] / cnt
            by_goal_type[gt] = {
                "count": cnt,
                "pass_rate": round(pass_rate, 4),
                "avg_score": round(avg_score, 4),
            }

        return {
            "by_complexity": by_complexity_out,
            "by_language": by_language,
            "by_goal_type": by_goal_type,
            "total_missions": total,
            "overall_pass_rate": round(overall_pass_rate, 4),
        }

    @staticmethod
    def _empty_calibration() -> dict:
        """Return an empty calibration structure."""
        return {
            "by_complexity": {},
            "by_language": {},
            "by_goal_type": {},
            "total_missions": 0,
            "overall_pass_rate": 0.0,
        }
