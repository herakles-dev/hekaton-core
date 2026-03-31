"""Unit tests for war-room-gh200/memory/regression_detector.py.

Tests RegressionDetector in isolation — no DB, no ONNX, no network.
All four behaviours tested: normal operation, regression, recovery,
and threshold clamping at the hard bounds.
"""

from __future__ import annotations

import pytest

from memory.regression_detector import RegressionDetector, _clamp, _THRESHOLD_MIN, _THRESHOLD_MAX


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _fill(detector: RegressionDetector, outcomes: list[bool]) -> None:
    """Record a list of outcomes into a detector."""
    for outcome in outcomes:
        detector.record(outcome)


# ---------------------------------------------------------------------------
# Construction / validation
# ---------------------------------------------------------------------------

class TestConstruction:
    def test_defaults_accepted(self):
        d = RegressionDetector()
        assert d.baseline == 0.50
        assert d.margin == 0.15
        assert d.window_size == 10

    def test_custom_params(self):
        d = RegressionDetector(baseline=0.60, margin=0.10, window_size=5)
        assert d.baseline == 0.60
        assert d.margin == 0.10
        assert d.window_size == 5

    def test_invalid_baseline_raises(self):
        with pytest.raises(ValueError, match="baseline"):
            RegressionDetector(baseline=1.5)

    def test_invalid_margin_raises(self):
        with pytest.raises(ValueError, match="margin"):
            RegressionDetector(margin=-0.1)

    def test_invalid_window_size_raises(self):
        with pytest.raises(ValueError, match="window_size"):
            RegressionDetector(window_size=0)


# ---------------------------------------------------------------------------
# record() and current_rate()
# ---------------------------------------------------------------------------

class TestRecord:
    def test_empty_window_rate_is_none(self):
        d = RegressionDetector()
        assert d.current_rate() is None

    def test_all_pass_rate_is_one(self):
        d = RegressionDetector()
        _fill(d, [True, True, True])
        assert d.current_rate() == 1.0

    def test_all_fail_rate_is_zero(self):
        d = RegressionDetector()
        _fill(d, [False, False, False])
        assert d.current_rate() == 0.0

    def test_mixed_rate(self):
        d = RegressionDetector()
        _fill(d, [True, True, False, False])
        assert d.current_rate() == pytest.approx(0.5)

    def test_window_evicts_oldest(self):
        """With window_size=3, the 4th record should drop the first."""
        d = RegressionDetector(window_size=3)
        _fill(d, [True, True, True])
        d.record(False)
        # Window is now [True, True, False] — 2/3
        assert d.current_rate() == pytest.approx(2 / 3)

    def test_window_size_respected(self):
        d = RegressionDetector(window_size=5)
        _fill(d, [True] * 20)
        assert len(d._window) == 5


# ---------------------------------------------------------------------------
# Normal operation — no adjustment
# ---------------------------------------------------------------------------

class TestNormalOperation:
    """PASS rate within band → adjustment='none', threshold unchanged."""

    def test_rate_at_baseline_no_action(self):
        # baseline=0.50, margin=0.15 → band [0.35, 0.65]
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=4)
        _fill(d, [True, True, False, False])  # rate = 0.50

        rate, action, new_thresh = d.check(current_threshold=0.5)

        assert rate == pytest.approx(0.5)
        assert action == "none"
        assert new_thresh == pytest.approx(0.5)

    def test_rate_inside_upper_band_no_action(self):
        # band upper = 0.65; rate = 0.60 → inside
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=5)
        _fill(d, [True, True, True, False, False])  # 3/5 = 0.60

        _, action, _ = d.check(current_threshold=0.5)
        assert action == "none"

    def test_empty_window_returns_none_and_no_action(self):
        d = RegressionDetector()
        rate, action, new_thresh = d.check(current_threshold=0.6)

        assert rate is None
        assert action == "none"
        assert new_thresh == pytest.approx(0.6)


# ---------------------------------------------------------------------------
# Regression detection — threshold raise
# ---------------------------------------------------------------------------

class TestRegressionDetection:
    """PASS rate < baseline - margin → adjustment='raise'."""

    def test_all_fail_triggers_raise(self):
        # rate=0.0 << 0.35 (lower bound)
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=5)
        _fill(d, [False] * 5)

        rate, action, new_thresh = d.check(current_threshold=0.5)

        assert rate == pytest.approx(0.0)
        assert action == "raise"
        assert new_thresh == pytest.approx(0.55)

    def test_raise_step_is_0_05(self):
        d = RegressionDetector(window_size=2)
        _fill(d, [False, False])  # rate=0.0

        _, _, new_thresh = d.check(current_threshold=0.6)
        assert new_thresh == pytest.approx(0.65)

    def test_just_below_lower_bound_triggers_raise(self):
        # lower_bound = 0.35; need rate < 0.35
        # 3 PASS + 6 FAIL out of 10 → 0.30 < 0.35
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=10)
        _fill(d, [True] * 3 + [False] * 7)

        _, action, _ = d.check(current_threshold=0.5)
        assert action == "raise"

    def test_exactly_at_lower_bound_no_raise(self):
        # rate == lower_bound (0.35) — not strictly less, so no raise
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=20)
        _fill(d, [True] * 7 + [False] * 13)  # 7/20 = 0.35

        _, action, _ = d.check(current_threshold=0.5)
        assert action == "none"

    def test_multiple_raises_accumulate(self):
        d = RegressionDetector(window_size=5)
        _fill(d, [False] * 5)

        _, _, t1 = d.check(current_threshold=0.5)   # 0.55
        _, _, t2 = d.check(current_threshold=t1)     # 0.60
        assert t2 == pytest.approx(0.60)


# ---------------------------------------------------------------------------
# Recovery — threshold lower
# ---------------------------------------------------------------------------

class TestRecovery:
    """PASS rate > baseline + margin → adjustment='lower'."""

    def test_all_pass_triggers_lower(self):
        # rate=1.0 >> 0.65 (upper bound)
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=5)
        _fill(d, [True] * 5)

        rate, action, new_thresh = d.check(current_threshold=0.7)

        assert rate == pytest.approx(1.0)
        assert action == "lower"
        assert new_thresh == pytest.approx(0.68)

    def test_lower_step_is_0_02(self):
        d = RegressionDetector(window_size=3)
        _fill(d, [True] * 3)  # rate=1.0

        _, _, new_thresh = d.check(current_threshold=0.8)
        assert new_thresh == pytest.approx(0.78)

    def test_just_above_upper_bound_triggers_lower(self):
        # upper_bound = 0.65; need rate > 0.65
        # 7 PASS + 3 FAIL out of 10 → 0.70 > 0.65
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=10)
        _fill(d, [True] * 7 + [False] * 3)

        _, action, _ = d.check(current_threshold=0.6)
        assert action == "lower"

    def test_exactly_at_upper_bound_no_lower(self):
        # rate == upper_bound (0.65) — not strictly greater, so no lower
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=20)
        _fill(d, [True] * 13 + [False] * 7)  # 13/20 = 0.65

        _, action, _ = d.check(current_threshold=0.5)
        assert action == "none"


# ---------------------------------------------------------------------------
# Clamping to [0.3, 0.9]
# ---------------------------------------------------------------------------

class TestClamping:
    """Threshold must never leave [_THRESHOLD_MIN, _THRESHOLD_MAX]."""

    def test_raise_clamps_at_max(self):
        # Start at 0.88; raise step=0.05 → would be 0.93, clamped to 0.9
        d = RegressionDetector(window_size=3)
        _fill(d, [False] * 3)  # force raise

        _, _, new_thresh = d.check(current_threshold=0.88)
        assert new_thresh == pytest.approx(_THRESHOLD_MAX)

    def test_already_at_max_stays_at_max(self):
        d = RegressionDetector(window_size=3)
        _fill(d, [False] * 3)

        _, _, new_thresh = d.check(current_threshold=_THRESHOLD_MAX)
        assert new_thresh == pytest.approx(_THRESHOLD_MAX)

    def test_lower_clamps_at_min(self):
        # Start at 0.31; lower step=0.02 → would be 0.29, clamped to 0.3
        d = RegressionDetector(window_size=3)
        _fill(d, [True] * 3)  # force lower

        _, _, new_thresh = d.check(current_threshold=0.31)
        assert new_thresh == pytest.approx(_THRESHOLD_MIN)

    def test_already_at_min_stays_at_min(self):
        d = RegressionDetector(window_size=3)
        _fill(d, [True] * 3)

        _, _, new_thresh = d.check(current_threshold=_THRESHOLD_MIN)
        assert new_thresh == pytest.approx(_THRESHOLD_MIN)

    def test_clamp_helper_lower_bound(self):
        assert _clamp(0.1) == pytest.approx(_THRESHOLD_MIN)

    def test_clamp_helper_upper_bound(self):
        assert _clamp(0.99) == pytest.approx(_THRESHOLD_MAX)

    def test_clamp_helper_within_range(self):
        assert _clamp(0.6) == pytest.approx(0.6)

    def test_no_action_still_clamps_out_of_range_input(self):
        """Even 'none' path clamps an out-of-range current_threshold."""
        d = RegressionDetector(window_size=4)
        _fill(d, [True, True, False, False])  # rate=0.5, in band

        _, action, new_thresh = d.check(current_threshold=0.95)  # above max
        assert action == "none"
        assert new_thresh == pytest.approx(_THRESHOLD_MAX)


# ---------------------------------------------------------------------------
# reset()
# ---------------------------------------------------------------------------

class TestReset:
    def test_reset_clears_window(self):
        d = RegressionDetector()
        _fill(d, [True, True, True])
        d.reset()
        assert d.current_rate() is None
        assert len(d._window) == 0

    def test_reset_allows_fresh_recording(self):
        d = RegressionDetector(window_size=3)
        _fill(d, [False, False, False])
        d.reset()
        _fill(d, [True, True, True])
        assert d.current_rate() == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# state()
# ---------------------------------------------------------------------------

class TestState:
    def test_state_keys_present(self):
        d = RegressionDetector(baseline=0.60, margin=0.10, window_size=7)
        s = d.state()
        assert "baseline" in s
        assert "margin" in s
        assert "window_size" in s
        assert "observations" in s
        assert "current_rate" in s
        assert "lower_bound" in s
        assert "upper_bound" in s

    def test_state_values_correct(self):
        d = RegressionDetector(baseline=0.60, margin=0.10, window_size=7)
        _fill(d, [True, True, False])  # 3 observations, rate=2/3
        s = d.state()

        assert s["baseline"] == pytest.approx(0.60)
        assert s["margin"] == pytest.approx(0.10)
        assert s["window_size"] == 7
        assert s["observations"] == 3
        assert s["current_rate"] == pytest.approx(2 / 3)
        assert s["lower_bound"] == pytest.approx(0.50)
        assert s["upper_bound"] == pytest.approx(0.70)

    def test_state_rate_none_when_empty(self):
        d = RegressionDetector()
        assert d.state()["current_rate"] is None


# ---------------------------------------------------------------------------
# Integration: simulate a regression → adjust → recover cycle
# ---------------------------------------------------------------------------

class TestRegressionRecoveryCycle:
    """End-to-end scenario: normal → regression → raised threshold → recovery."""

    def test_full_cycle(self):
        d = RegressionDetector(baseline=0.50, margin=0.15, window_size=5)
        threshold = 0.5

        # Phase 1: normal operation (5 missions, 3 PASS = 0.60 in band)
        _fill(d, [True, True, True, False, False])
        rate, action, threshold = d.check(threshold)
        assert action == "none"
        assert threshold == pytest.approx(0.5)

        # Phase 2: regression — replace window with 5 FAILs
        d.reset()
        _fill(d, [False] * 5)
        rate, action, threshold = d.check(threshold)
        assert action == "raise"
        assert threshold == pytest.approx(0.55)

        # Phase 3: recovery — replace window with all PASSes
        d.reset()
        _fill(d, [True] * 5)
        rate, action, threshold = d.check(threshold)
        assert action == "lower"
        assert threshold == pytest.approx(0.53)
