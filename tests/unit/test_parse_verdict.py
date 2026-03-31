"""Tests for parse_verdict.py — Sapper/Auditor output parsing."""
from parse_verdict import parse_sapper_verdict, parse_auditor_verdict, is_pass, strip_thinking_tokens


# ── Auditor Tests ─────────────────────────────────────────────────────────────

class TestParseAuditorVerdict:
    def test_clean_pass(self):
        text = "VERDICT: PASS\nSCORE: 0.88\nGood implementation."
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "PASS"
        assert r["score"] == 0.88
        assert r["score_inferred"] is False

    def test_clean_fail(self):
        text = "VERDICT: FAIL\nSCORE: 0.42\nREASON: Crashes on empty list input."
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "FAIL"
        assert r["score"] == 0.42
        assert r["reason"] == "Crashes on empty list input."
        assert r["score_inferred"] is False

    def test_missing_score_defaults_to_zero(self):
        """C4 fix: missing score defaults to 0.0, not 0.80."""
        text = "VERDICT: PASS\nThe solution handles all edge cases."
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "PASS"
        assert r["score"] == 0.0
        assert r["score_inferred"] is True

    def test_missing_score_prevents_false_pass(self):
        """C4 fix: inferred score should fail is_pass threshold."""
        text = "VERDICT: PASS\nLooks good."
        r = parse_auditor_verdict(text)
        assert not is_pass(r, threshold=0.75)

    def test_unknown_verdict_fallback_to_pass(self):
        text = "I think the code is fine.\nPASS\n"
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "PASS"

    def test_unknown_verdict_fallback_to_fail(self):
        text = "This is wrong. Missing null check.\nFAIL\n"
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "FAIL"

    def test_score_clamped_to_unit(self):
        text = "VERDICT: PASS\nSCORE: 1.5"
        r = parse_auditor_verdict(text)
        assert r["score"] == 1.0

    def test_score_clamped_to_zero(self):
        text = "VERDICT: FAIL\nSCORE: -0.5"
        r = parse_auditor_verdict(text)
        assert r["score"] == 0.0

    def test_no_verdict_no_score(self):
        text = "Here is my analysis of the code. It seems okay."
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "UNKNOWN"
        assert r["score"] == 0.0
        assert r["score_inferred"] is True


class TestIsPass:
    def test_pass_above_threshold(self):
        assert is_pass({"verdict": "PASS", "score": 0.85}) is True

    def test_pass_below_threshold(self):
        assert is_pass({"verdict": "PASS", "score": 0.60}) is False

    def test_fail_high_score(self):
        assert is_pass({"verdict": "FAIL", "score": 0.90}) is False

    def test_custom_threshold(self):
        r = {"verdict": "PASS", "score": 0.60}
        assert is_pass(r, threshold=0.55) is True
        assert is_pass(r, threshold=0.75) is False


# ── Sapper Tests ──────────────────────────────────────────────────────────────

class TestParseSapperVerdict:
    def test_clean_pass_with_artifact(self):
        text = (
            "VERDICT: PASS\n"
            "ARTIFACT:\n"
            "def reverse(lst):\n"
            "    return lst[::-1]\n"
            "CHANGES: Added None guard."
        )
        r = parse_sapper_verdict(text)
        assert r["verdict"] == "PASS"
        assert "reverse" in r["artifact"]
        assert r["changes"] == "Added None guard."
        assert r["parse_failed"] is False

    def test_missing_verdict_fallback(self):
        text = "Here is the solution:\nARTIFACT:\nreturn x + 1\nPASS"
        r = parse_sapper_verdict(text)
        assert r["verdict"] == "PASS"

    def test_no_artifact_no_verdict_sets_parse_failed(self):
        """C3 fix: parse_failed flag set when no VERDICT and no ARTIFACT found."""
        text = "I'm not sure what to do here. Let me think about it."
        r = parse_sapper_verdict(text)
        assert r["parse_failed"] is True
        # Artifact should be raw text, capped at 2000 chars
        assert len(r["artifact"]) <= 2000

    def test_artifact_capped_at_2000_chars(self):
        """C3 fix: raw fallback is capped at 2000 characters."""
        huge_text = "x" * 5000
        r = parse_sapper_verdict(huge_text)
        assert r["parse_failed"] is True
        assert len(r["artifact"]) == 2000

    def test_revised_verdict(self):
        text = "VERDICT: REVISED\nARTIFACT:\nimproved code"
        r = parse_sapper_verdict(text)
        assert r["verdict"] == "REVISED"
        assert r["parse_failed"] is False


class TestStricterVerdictFallback:
    """Sprint 5.7 M3: stricter keyword fallback prevents false positives."""

    def test_no_false_positive_on_failure_analysis(self):
        """'failure analysis' should NOT trigger FAIL verdict."""
        text = "The failure analysis shows the code handles edge cases. Passing this along."
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "UNKNOWN", f"Expected UNKNOWN, got {r['verdict']}"

    def test_no_false_positive_on_passing_comment(self):
        """'passing comment' should NOT trigger PASS verdict."""
        text = "This is just a passing comment about the implementation quality."
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "UNKNOWN", f"Expected UNKNOWN, got {r['verdict']}"

    def test_standalone_pass_on_line(self):
        """Standalone 'PASS' on its own line should still work."""
        text = "After reviewing the code:\nPASS\n"
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "PASS"

    def test_standalone_fail_on_line(self):
        """Standalone 'FAIL' on its own line should still work."""
        text = "The code does not compile.\nFAIL\n"
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "FAIL"

    def test_sapper_no_false_positive_on_failure_word(self):
        """Sapper: 'failure' in prose should NOT trigger FAIL."""
        text = "The failure mode is handled correctly in the error handler."
        r = parse_sapper_verdict(text)
        # Should be UNKNOWN since no structured VERDICT: line
        assert r["verdict"] == "UNKNOWN", f"Expected UNKNOWN, got {r['verdict']}"

    def test_sapper_standalone_pass_works(self):
        """Sapper: standalone PASS on a line should work."""
        text = "ARTIFACT:\ndef foo(): return 1\nPASS\n"
        r = parse_sapper_verdict(text)
        assert r["verdict"] == "PASS"


# ── T3: ### FILE: multi-file format tests ──────────────────────────────────────

class TestNewFileFormat:
    def test_new_file_format_single_file(self):
        """### FILE: format with a single file is parsed correctly."""
        text = (
            "VERDICT: PASS\n"
            "### FILE: app.py\n"
            "def hello(): return 'hello'\n"
            "--- end files ---\n"
            "TEST: python -m pytest tests/\n"
        )
        r = parse_sapper_verdict(text)
        assert r["verdict"] == "PASS"
        assert "app.py" in r["files"], f"files={r['files']}"
        assert "hello" in r["files"]["app.py"]

    def test_new_file_format_multiple_files(self):
        """### FILE: format with multiple files — all paths extracted."""
        text = (
            "VERDICT: PASS\n"
            "### FILE: src/app.py\n"
            "from flask import Flask\napp = Flask(__name__)\n"
            "### FILE: tests/test_app.py\n"
            "def test_root(): pass\n"
            "--- end files ---\n"
        )
        r = parse_sapper_verdict(text)
        assert "src/app.py" in r["files"], f"files={list(r['files'].keys())}"
        assert "tests/test_app.py" in r["files"]
        assert "Flask" in r["files"]["src/app.py"]

    def test_new_file_format_with_test_line(self):
        """TEST: line is extracted from ### FILE: format output."""
        text = (
            "VERDICT: PASS\n"
            "### FILE: calc.py\n"
            "def add(a, b): return a + b\n"
            "--- end files ---\n"
            "TEST: python -m pytest tests/ -v\n"
        )
        r = parse_sapper_verdict(text)
        assert r["test_cmd"] == "python -m pytest tests/ -v"

    def test_mixed_old_new_format(self):
        """Old --- path: --- format still works alongside new ### FILE: format."""
        old_fmt = (
            "VERDICT: PASS\n"
            "--- path: app.py ---\n"
            "x = 1\n"
            "--- end files ---\n"
        )
        r = parse_sapper_verdict(old_fmt)
        assert "app.py" in r["files"] or "app.py" in r["artifact"]


# ── T4: strip_thinking_tokens tests ───────────────────────────────────────────

class TestStripThinkingTokens:
    def test_strip_closed_think_block(self):
        """Closed <think>...</think> block is removed."""
        text = "<think>internal reasoning</think>actual output"
        assert strip_thinking_tokens(text) == "actual output"

    def test_strip_open_think_block(self):
        """Unclosed <think> tag strips to end of string."""
        text = "preamble<think>reasoning that never closes"
        assert strip_thinking_tokens(text) == "preamble"

    def test_strip_multiline_think(self):
        """Multi-line think block is stripped entirely."""
        text = "<think>\nline 1\nline 2\n</think>clean output"
        assert strip_thinking_tokens(text) == "clean output"

    def test_no_think_passthrough(self):
        """Text without think blocks passes through unchanged."""
        text = "VERDICT: PASS\nSCORE: 0.88"
        assert strip_thinking_tokens(text) == text

    def test_think_with_auditor_verdict(self):
        """False PASS inside think block does not pollute auditor verdict."""
        text = (
            "<think>I think VERDICT: PASS but maybe not...</think>"
            "VERDICT: FAIL\nSCORE: 0.30\nREASON: missing error handling"
        )
        r = parse_auditor_verdict(text)
        assert r["verdict"] == "FAIL"
        assert r["score"] == 0.30


# ── T5: DEPENDS_ON / FILES_PRODUCED / INTEGRATION_TEST fields ─────────────────

class TestSapperExtendedFields:
    """Tests for parse_sapper_verdict fields: test_cmd, setup_cmd, files, parse_failed."""

    def test_depends_on_extracted(self):
        """DEPENDS_ON is not a native field — confirm test_cmd covers dependency hints."""
        text = (
            "VERDICT: PASS\n"
            "### FILE: app.py\n"
            "import flask\n"
            "--- end files ---\n"
            "TEST: python -m pytest tests/\n"
            "SETUP: pip install flask\n"
        )
        r = parse_sapper_verdict(text)
        # setup_cmd carries dependency installation info
        assert r["setup_cmd"] is not None
        assert "flask" in r["setup_cmd"].lower()

    def test_files_produced_extracted(self):
        """File paths from ### FILE: blocks are extracted into r['files'] dict."""
        text = (
            "VERDICT: PASS\n"
            "### FILE: models/user.py\n"
            "class User: pass\n"
            "### FILE: routes/auth.py\n"
            "from flask import Blueprint\nbp = Blueprint('auth', __name__)\n"
            "--- end files ---\n"
        )
        r = parse_sapper_verdict(text)
        assert "models/user.py" in r["files"]
        assert "routes/auth.py" in r["files"]
        assert len(r["files"]) == 2

    def test_integration_test_extracted(self):
        """TEST: line maps to test_cmd field."""
        text = (
            "VERDICT: PASS\n"
            "ARTIFACT:\ndef foo(): return 1\n"
            "TEST: python -m pytest tests/ --tb=short\n"
        )
        r = parse_sapper_verdict(text)
        assert r["test_cmd"] == "python -m pytest tests/ --tb=short"

    def test_missing_new_fields_defaults_empty(self):
        """When no multi-file format, files is empty dict and test_cmd is None."""
        text = "VERDICT: PASS\nARTIFACT:\ndef foo(): return 1\n"
        r = parse_sapper_verdict(text)
        assert r["files"] == {}
        assert r["test_cmd"] is None
        assert r["setup_cmd"] is None
        assert r["parse_failed"] is False
