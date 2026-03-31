"""Unit tests for war_room_gh200.formations.sapper_context.build_sapper_context.

Covers:
- 0–2 rounds (identity / no summary)
- 5 rounds (old rounds summarised, recent verbatim)
- goal always preserved
- token budget enforcement
- empty conversation
- error pattern extraction from Auditor feedback
"""

from __future__ import annotations

import pytest

from sapper_context import build_sapper_context, _summarise_feedback


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_conversation(n_feedbacks: int) -> list[str]:
    """Build a conversation with a directive + n_feedbacks feedback strings."""
    directive = "Build a Flask REST API with tests."
    feedbacks = [
        f"Auditor FAIL (round {i}): Test failed: AssertionError in test_app.py line {10 + i}"
        for i in range(1, n_feedbacks + 1)
    ]
    return [directive] + feedbacks


# ---------------------------------------------------------------------------
# Identity behaviour (0–2 feedbacks — no summary needed)
# ---------------------------------------------------------------------------

class TestIdentityBehaviour:
    def test_empty_conversation_returns_directive_only(self):
        conv = ["Build a thing."]
        result = build_sapper_context("Build a thing.", conv, round_n=1)
        assert result == ["Build a thing."]

    def test_one_feedback_no_summary(self):
        conv = _make_conversation(1)
        result = build_sapper_context(conv[0], conv, round_n=2)
        assert result == conv, "With 1 feedback, conversation must be returned unchanged"

    def test_two_feedbacks_no_summary(self):
        conv = _make_conversation(2)
        result = build_sapper_context(conv[0], conv, round_n=3)
        assert result == conv, "With 2 feedbacks, conversation must be returned unchanged"

    def test_empty_feedbacks_list(self):
        # Just a directive, no feedbacks at all
        conv = ["Do something."]
        result = build_sapper_context("Do something.", conv, round_n=1)
        assert result == conv


# ---------------------------------------------------------------------------
# Summary behaviour (3+ feedbacks)
# ---------------------------------------------------------------------------

class TestSummaryBehaviour:
    def test_three_feedbacks_one_summarised(self):
        conv = _make_conversation(3)
        result = build_sapper_context(conv[0], conv, round_n=4)
        # Should be: [directive, summary_block, verbatim_round2, verbatim_round3]
        assert len(result) == 4
        assert result[0] == conv[0], "Directive must be preserved"
        assert "Round 1" in result[1], "Summary block must mention round 1"
        assert result[2] == conv[2], "Second-to-last verbatim feedback must be exact"
        assert result[3] == conv[3], "Last verbatim feedback must be exact"

    def test_five_feedbacks_three_summarised_two_verbatim(self):
        conv = _make_conversation(5)
        result = build_sapper_context(conv[0], conv, round_n=6)
        # [directive, summary(rounds 1-3), verbatim_4, verbatim_5]
        assert len(result) == 4
        assert result[0] == conv[0]
        # summary block should cover rounds 1, 2, 3
        for r in range(1, 4):
            assert f"Round {r}" in result[1], f"Summary must mention round {r}"
        # verbatim
        assert result[2] == conv[4], "Round 4 feedback must be verbatim"
        assert result[3] == conv[5], "Round 5 feedback must be verbatim"

    def test_goal_always_preserved_in_first_position(self):
        for n in range(0, 7):
            conv = _make_conversation(n)
            result = build_sapper_context(conv[0], conv, round_n=n + 1)
            assert result[0] == conv[0], (
                f"Directive must always be first (n={n})"
            )

    def test_verbatim_feedbacks_are_exact(self):
        conv = _make_conversation(4)
        result = build_sapper_context(conv[0], conv, round_n=5)
        # Last 2 feedbacks verbatim
        assert result[-1] == conv[-1]
        assert result[-2] == conv[-2]

    def test_summary_block_is_single_string(self):
        conv = _make_conversation(4)
        result = build_sapper_context(conv[0], conv, round_n=5)
        assert isinstance(result[1], str), "Summary block must be a string"

    def test_summary_block_contains_header(self):
        conv = _make_conversation(4)
        result = build_sapper_context(conv[0], conv, round_n=5)
        assert "Conversation summary" in result[1]

    def test_custom_max_verbatim_rounds(self):
        conv = _make_conversation(5)
        # Keep only 1 verbatim
        result = build_sapper_context(conv[0], conv, round_n=6, max_verbatim_rounds=1)
        # [directive, summary(rounds 1-4), verbatim_5]
        assert len(result) == 3
        assert result[-1] == conv[-1]
        for r in range(1, 5):
            assert f"Round {r}" in result[1]


# ---------------------------------------------------------------------------
# Token budget enforcement
# ---------------------------------------------------------------------------

class TestTokenBudget:
    def test_very_low_budget_truncates_summary(self):
        # 10 long feedbacks, budget of 30 tokens (~120 chars) — not all can fit
        long_fb = "Auditor FAIL: " + "x" * 200
        conv = ["goal"] + [long_fb] * 10
        result = build_sapper_context("goal", conv, round_n=11, max_summary_tokens=30)
        # Summary block must still exist but mention budget truncation
        assert "omitted" in result[1] or "token budget" in result[1]

    def test_adequate_budget_includes_all_old_rounds(self):
        conv = _make_conversation(5)
        result = build_sapper_context(
            conv[0], conv, round_n=6, max_summary_tokens=2000
        )
        for r in range(1, 4):
            assert f"Round {r}" in result[1]

    def test_zero_budget_still_produces_output(self):
        conv = _make_conversation(5)
        # Should not raise; truncation notice expected
        result = build_sapper_context("g", conv, round_n=6, max_summary_tokens=0)
        assert isinstance(result, list)
        assert len(result) >= 3  # directive + something + verbatim


# ---------------------------------------------------------------------------
# Error pattern extraction
# ---------------------------------------------------------------------------

class TestErrorPatternExtraction:
    def test_error_pattern_detected(self):
        feedback = (
            "Auditor FAIL (round 2): "
            "AssertionError in test_api.py: response.status_code 500 != 200"
        )
        summary = _summarise_feedback(feedback, 2)
        assert "AssertionError" in summary

    def test_file_name_extracted(self):
        feedback = "Sapper created app.py and wrote tests/test_app.py. Auditor found error."
        summary = _summarise_feedback(feedback, 1)
        assert "app.py" in summary

    def test_fix_attempt_extracted(self):
        feedback = "Fixed the import error in utils.py. Still failing on test_login."
        summary = _summarise_feedback(feedback, 3)
        assert "Fixed" in summary or "fix" in summary.lower()

    def test_fallback_on_no_pattern_match(self):
        feedback = "qqq zzz bbb"
        summary = _summarise_feedback(feedback, 1)
        # Should still return something with "Round 1"
        assert "Round 1" in summary
        assert len(summary) > 0

    def test_multiple_errors_capped(self):
        # Many errors — should not include all of them (cap at 2)
        errors = " | ".join([f"Error{i}: bad" for i in range(10)])
        feedback = f"Auditor FAIL: {errors}"
        summary = _summarise_feedback(feedback, 2)
        # The result should not be excessively long
        assert len(summary) < 600

    def test_test_failure_pattern_detected(self):
        feedback = "test_api.py FAILED: assert response.json()['status'] == 'ok'"
        summary = _summarise_feedback(feedback, 3)
        assert "FAILED" in summary or "fail" in summary.lower()

    def test_import_error_detected(self):
        feedback = "ImportError: No module named 'flask' in app.py"
        summary = _summarise_feedback(feedback, 1)
        assert "ImportError" in summary


# ---------------------------------------------------------------------------
# Backwards compatibility guard
# ---------------------------------------------------------------------------

class TestBackwardsCompatibility:
    """Ensure existing 0-2 feedback callers see identical output."""

    def test_zero_feedbacks_identical(self):
        conv = ["directive only"]
        assert build_sapper_context(conv[0], conv, round_n=1) == conv

    def test_one_feedback_identical(self):
        conv = ["d", "f1"]
        assert build_sapper_context(conv[0], conv, round_n=2) == conv

    def test_two_feedbacks_identical(self):
        conv = ["d", "f1", "f2"]
        assert build_sapper_context(conv[0], conv, round_n=3) == conv
