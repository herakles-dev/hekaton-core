"""Regression detector for Hekaton memory retrieval.

Monitors memory-augmented PASS rate against a configurable baseline.
When PASS rate drops below (baseline - margin), raises min_similarity
to reduce retrieval noise from irrelevant episodes.

G7 finding: 1/7 retrieval regression (R19) — when irrelevant episodes
are retrieved, they hurt more than help.

Usage::

    detector = RegressionDetector(baseline=0.50, margin=0.15)
    detector.record(passed=True)
    detector.record(passed=False)

    rate, adjustment, new_threshold = detector.check(current_threshold=0.5)
    # adjustment is one of: "raise", "lower", "none"
    # new_threshold is the recommended min_similarity after adjustment

Design notes
------------
* Window size is configurable (default 10).  Only the most recent N
  missions are considered so the detector responds to trend reversals
  rather than accumulating stale history.
* Threshold adjustments are intentionally asymmetric: regression raises
  by 0.05 (fast tightening), recovery lowers by 0.02 (slow relaxation).
  This mirrors a conservative P-I controller with I=0 — quick to tighten,
  slow to re-open.
* The threshold is clamped to [0.3, 0.9].  Below 0.3 the retrieval is so
  permissive it will pull in off-topic episodes.  Above 0.9 nothing will
  match and the system degrades to memoryless mode.
"""

from __future__ import annotations

import collections
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Hard bounds for min_similarity.
_THRESHOLD_MIN: float = 0.3
_THRESHOLD_MAX: float = 0.9

# Adjustment magnitudes.
_RAISE_STEP: float = 0.05
_LOWER_STEP: float = 0.02


class RegressionDetector:
    """Monitors PASS rate and recommends min_similarity adjustments.

    Args:
        baseline:    Expected PASS rate for memory-augmented missions.
                     Default 0.50 comes from G5 endurance (Track 1 baseline).
        margin:      How far below baseline triggers a threshold raise.
                     Default 0.15 — i.e., raise when rate < 0.35.
        window_size: Number of most-recent missions to consider.
                     Default 10 — balances responsiveness vs noise.

    Example::

        detector = RegressionDetector(baseline=0.50, margin=0.15)
        for passed in mission_outcomes:
            detector.record(passed)
        rate, action, threshold = detector.check(current_threshold=0.5)
    """

    def __init__(
        self,
        baseline: float = 0.50,
        margin: float = 0.15,
        window_size: int = 10,
    ) -> None:
        if not 0.0 <= baseline <= 1.0:
            raise ValueError(f"baseline must be in [0, 1], got {baseline}")
        if not 0.0 <= margin <= 1.0:
            raise ValueError(f"margin must be in [0, 1], got {margin}")
        if window_size < 1:
            raise ValueError(f"window_size must be >= 1, got {window_size}")

        self.baseline = baseline
        self.margin = margin
        self.window_size = window_size

        # Deque automatically drops the oldest entry when full.
        self._window: collections.deque[bool] = collections.deque(maxlen=window_size)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def record(self, passed: bool) -> None:
        """Record the outcome of one memory-augmented mission.

        Args:
            passed: True if the Auditor issued PASS for this mission.
        """
        self._window.append(bool(passed))
        logger.debug(
            "RegressionDetector: recorded %s — window now %d/%d",
            "PASS" if passed else "FAIL",
            len(self._window),
            self.window_size,
        )

    def current_rate(self) -> Optional[float]:
        """Return the current PASS rate within the window.

        Returns:
            Float in [0, 1], or None if the window is empty.
        """
        if not self._window:
            return None
        return sum(self._window) / len(self._window)

    def check(
        self,
        current_threshold: float,
    ) -> tuple[Optional[float], str, float]:
        """Evaluate the current window and recommend a threshold adjustment.

        Compares the recent PASS rate against the configured baseline ±
        margin and returns a recommendation:

        * ``"raise"``  — PASS rate < baseline - margin → increase threshold
          to reduce retrieval noise (tighter filtering).
        * ``"lower"``  — PASS rate > baseline + margin → decrease threshold
          to allow broader retrieval (more aggressive).
        * ``"none"``   — PASS rate within acceptable band → no change.

        In all cases the returned *new_threshold* is clamped to
        [``_THRESHOLD_MIN``, ``_THRESHOLD_MAX``].

        Args:
            current_threshold: The min_similarity value currently in use by
                               :class:`~memory.retrieval.MemoryRetriever`.

        Returns:
            A 3-tuple of:
            * ``rate``          — current PASS rate (None if window empty).
            * ``adjustment``    — one of ``"raise"``, ``"lower"``, ``"none"``.
            * ``new_threshold`` — recommended threshold after adjustment.
        """
        rate = self.current_rate()

        # If the window is empty there is nothing to act on.
        if rate is None:
            logger.debug("RegressionDetector.check: window empty, no action")
            return None, "none", current_threshold

        lower_bound = self.baseline - self.margin
        upper_bound = self.baseline + self.margin

        if rate < lower_bound:
            new_threshold = _clamp(current_threshold + _RAISE_STEP)
            action = "raise"
            logger.warning(
                "RegressionDetector: PASS rate %.2f < %.2f (baseline %.2f − margin %.2f) "
                "— raising min_similarity %.3f → %.3f",
                rate, lower_bound, self.baseline, self.margin,
                current_threshold, new_threshold,
            )
        elif rate > upper_bound:
            new_threshold = _clamp(current_threshold - _LOWER_STEP)
            action = "lower"
            logger.info(
                "RegressionDetector: PASS rate %.2f > %.2f (baseline %.2f + margin %.2f) "
                "— lowering min_similarity %.3f → %.3f",
                rate, upper_bound, self.baseline, self.margin,
                current_threshold, new_threshold,
            )
        else:
            new_threshold = _clamp(current_threshold)
            action = "none"
            logger.debug(
                "RegressionDetector: PASS rate %.2f within band [%.2f, %.2f] — no change",
                rate, lower_bound, upper_bound,
            )

        return rate, action, new_threshold

    def reset(self) -> None:
        """Clear the observation window.

        Call this after a deliberate system change (e.g., corpus refresh)
        to avoid stale history influencing new adjustments.
        """
        self._window.clear()
        logger.info("RegressionDetector: window cleared")

    def state(self) -> dict:
        """Return a snapshot of current detector state for logging/debugging.

        Returns:
            Dict with keys: baseline, margin, window_size, observations,
            current_rate, lower_bound, upper_bound.
        """
        rate = self.current_rate()
        return {
            "baseline": self.baseline,
            "margin": self.margin,
            "window_size": self.window_size,
            "observations": len(self._window),
            "current_rate": rate,
            "lower_bound": self.baseline - self.margin,
            "upper_bound": self.baseline + self.margin,
        }


# ------------------------------------------------------------------
# Internal helpers
# ------------------------------------------------------------------

def _clamp(value: float) -> float:
    """Clamp a threshold value to the allowed [0.3, 0.9] range."""
    return max(_THRESHOLD_MIN, min(_THRESHOLD_MAX, value))
