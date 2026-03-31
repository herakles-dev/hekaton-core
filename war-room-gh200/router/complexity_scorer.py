"""Complexity scorer for Hekaton hybrid LLM router.

Classifies task complexity from a goal string using keyword heuristics
and optional calibration data from past mission results.

Calibration data format (produced by RouterCalibration.calibrate_from_results):
    {goal_keyword: {pass_rate: float, avg_score: float, count: int}}

All classes work standalone — no database or network required.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Keyword tables — ordered from most-specific to most-general within each tier
# ---------------------------------------------------------------------------

_TRIVIAL_KEYWORDS: list[str] = [
    "hello world",
    "fizzbuzz",
    "fizzb",
    "print hello",
    "reverse a string",
    "count words",
    "add two numbers",
]

_SIMPLE_KEYWORDS: list[str] = [
    "calculator",
    "fibonacci",
    "is_prime",
    "prime checker",
    "palindrome",
    "fahrenheit",
    "celsius",
    "temperature converter",
    "word count",
    "list sort",
    "basic script",
    "simple cli",
]

_MEDIUM_KEYWORDS: list[str] = [
    "rest api",
    "crud",
    "flask app",
    "fastapi",
    "test suite",
    "pytest",
    "unittest",
    "data pipeline",
    "csv parser",
    "json parser",
    "file processor",
    "command line tool",
    "cli tool",
    "argparse",
    "basic web",
    "simple api",
    "todo app",
    "note app",
    "bookmarks",
]

_COMPLEX_KEYWORDS: list[str] = [
    "authentication",
    "authorization",
    "jwt",
    "oauth",
    "database",
    "postgresql",
    "sqlite",
    "sqlalchemy",
    "multi-file",
    "multifile",
    "async",
    "asyncio",
    "websocket",
    "real-time",
    "caching",
    "redis",
    "celery",
    "task queue",
    "rate limit",
    "middleware",
    "deployment",
    "dockerfile",
    "docker compose",
    "kubernetes",
    "ci/cd",
    "pagination",
    "full-stack",
    "microservice",
    "event-driven",
    "react",
    "canvas",
    "browser game",
    "game",
    "minimax",
    "tower defense",
    "state management",
    "snapshot test",
]

_NOVEL_KEYWORDS: list[str] = [
    "machine learning",
    "neural network",
    "deep learning",
    "transformer",
    "llm",
    "language model",
    "compiler",
    "interpreter",
    "parser combinator",
    "distributed",
    "consensus",
    "raft",
    "blockchain",
    "cryptography",
    "formal verification",
    "proof",
    "theorem prover",
    "static analysis",
    "symbolic execution",
    "fuzzer",
    "exploit",
    "reverse engineering",
    "operating system",
    "kernel",
    "driver",
    "embedded",
]

# Language modifiers — our local models are strongest in Python
_LANGUAGE_MODIFIERS: dict[str, float] = {
    "python": -0.10,
    "javascript": +0.10,
    "node.js": +0.10,
    "nodejs": +0.10,
    "node": +0.10,
    "typescript": +0.10,
    "rust": +0.10,
    "go": +0.05,
    "java": +0.05,
    "c++": +0.10,
    "cpp": +0.10,
    "c#": +0.05,
    "ruby": +0.05,
}

# Map complexity level to base score midpoint
_LEVEL_SCORES: dict[str, float] = {
    "trivial": 0.10,
    "simple": 0.30,
    "medium": 0.50,
    "complex": 0.70,
    "novel": 0.90,
}


@dataclass
class ComplexityAssessment:
    """Output of ComplexityScorer.assess().

    Attributes:
        level: Coarse classification bucket.
        score: Continuous 0.0–1.0 score (higher = harder).
        signals: Human-readable list of what drove the score.
        historical_pass_rate: Measured pass rate from calibration data,
            or None if no calibration exists for this task type.
    """

    level: str
    score: float
    signals: list[str] = field(default_factory=list)
    historical_pass_rate: Optional[float] = None


class ComplexityScorer:
    """Keyword-based task complexity classifier with calibration override.

    Works standalone — no database, network, or external services required.
    Calibration data is optional; heuristics are used when absent.

    Args:
        calibration_data: Optional dict mapping goal keywords to historical
            performance data.  Format::

                {
                    "REST API": {"pass_rate": 0.72, "avg_score": 0.85, "count": 18},
                    "flask app": {"pass_rate": 0.80, "avg_score": 0.90, "count": 12},
                }
    """

    def __init__(self, calibration_data: Optional[dict] = None) -> None:
        self._calibration: dict = calibration_data or {}

    def assess(
        self,
        goal: str,
        language: str = "python",
        target_type: str = "dev-build",
    ) -> ComplexityAssessment:
        """Classify task complexity.

        Runs keyword matching against the goal, applies a language modifier,
        then optionally overrides using calibration data for this goal type.

        Args:
            goal: Free-text task description (e.g. "Build a Flask REST API…").
            language: Target programming language. Used for modifier lookup.
            target_type: Target category (e.g. "dev-build").  Currently used
                for calibration lookup but does not affect heuristics.

        Returns:
            ComplexityAssessment with level, score (0.0–1.0), signals, and
            optional historical_pass_rate.
        """
        goal_lower = goal.lower()
        lang_lower = language.lower()
        signals: list[str] = []

        # --- Step 1: keyword match to determine base level -------------------
        level, matched_keyword = self._keyword_level(goal_lower)
        base_score = _LEVEL_SCORES[level]

        if matched_keyword:
            signals.append(f"keyword match: '{matched_keyword}' -> {level}")
        else:
            signals.append(f"no keyword match -> default level: {level}")

        # --- Step 2: language modifier ----------------------------------------
        lang_mod = 0.0
        for lang_key, mod in _LANGUAGE_MODIFIERS.items():
            if lang_key in lang_lower:
                lang_mod = mod
                if mod != 0.0:
                    sign = "+" if mod >= 0 else ""
                    signals.append(f"language '{lang_key}': {sign}{mod:.2f}")
                break

        score = base_score + lang_mod

        # --- Step 3: calibration override ------------------------------------
        historical_pass_rate: Optional[float] = None
        cal_match = self._calibration_lookup(goal_lower, target_type)
        if cal_match is not None:
            cal_pass_rate = cal_match.get("pass_rate")
            cal_count = cal_match.get("count", 0)
            cal_keyword = cal_match.get("_matched_keyword", "")

            historical_pass_rate = cal_pass_rate

            if cal_pass_rate is not None and cal_count >= 3:
                # Low historical pass rate → harder than keywords suggest
                # High historical pass rate → easier than keywords suggest
                # Adjust score by ±0.2 based on deviation from expected
                expected_pass_rate = 1.0 - score
                deviation = expected_pass_rate - cal_pass_rate
                cal_adj = round(deviation * 0.2, 3)
                score += cal_adj
                if abs(cal_adj) >= 0.01:
                    signals.append(
                        f"calibration '{cal_keyword}' (n={cal_count}, "
                        f"pass_rate={cal_pass_rate:.0%}): adj {cal_adj:+.3f}"
                    )

        # --- Step 4: clamp, round, then reclassify level ----------------------
        # Round before level classification to avoid floating-point boundary
        # artefacts (e.g. 0.30 - 0.10 = 0.19999... < 0.20 → trivial).
        score = round(max(0.0, min(1.0, score)), 3)
        level = self._score_to_level(score)

        return ComplexityAssessment(
            level=level,
            score=score,
            signals=signals,
            historical_pass_rate=historical_pass_rate,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _keyword_level(self, goal_lower: str) -> tuple[str, str]:
        """Return (level, matched_keyword) for the highest-severity match."""
        # Check from hardest to easiest so the most specific severe match wins
        for keyword in _NOVEL_KEYWORDS:
            if keyword in goal_lower:
                return "novel", keyword
        for keyword in _COMPLEX_KEYWORDS:
            if keyword in goal_lower:
                return "complex", keyword
        for keyword in _MEDIUM_KEYWORDS:
            if keyword in goal_lower:
                return "medium", keyword
        for keyword in _SIMPLE_KEYWORDS:
            if keyword in goal_lower:
                return "simple", keyword
        for keyword in _TRIVIAL_KEYWORDS:
            if keyword in goal_lower:
                return "trivial", keyword
        # Default to medium — unknown tasks are not trivial
        return "medium", ""

    def _calibration_lookup(
        self, goal_lower: str, target_type: str
    ) -> Optional[dict]:
        """Find the best-matching calibration entry for this goal.

        Looks for goal-type keywords (from by_goal_type calibration) in the
        goal string.  Returns the matching entry dict (with _matched_keyword
        injected) or None.
        """
        if not self._calibration:
            return None

        # Prefer the by_goal_type sub-dict if present (from RouterCalibration)
        cal_source = self._calibration.get("by_goal_type", self._calibration)

        best: Optional[dict] = None
        best_len = 0

        for keyword, data in cal_source.items():
            if not isinstance(data, dict):
                continue
            kw_lower = keyword.lower()
            if kw_lower in goal_lower and len(kw_lower) > best_len:
                best = dict(data)
                best["_matched_keyword"] = keyword
                best_len = len(kw_lower)

        return best

    @staticmethod
    def _score_to_level(score: float) -> str:
        """Map continuous score back to coarse level label."""
        if score < 0.20:
            return "trivial"
        if score < 0.40:
            return "simple"
        if score < 0.60:
            return "medium"
        if score < 0.80:
            return "complex"
        return "novel"

    # Keep boundary inclusive on the lower end: 0.20 → simple, not trivial.
    # The check above is already correct (< 0.20 → trivial, else ≥ 0.20 may
    # fall into simple).  No change needed; documented for clarity.
