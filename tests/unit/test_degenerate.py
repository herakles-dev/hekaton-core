"""Unit tests for war-room-gh200/self_improve/degenerate.py."""

from __future__ import annotations

import pytest

from self_improve.degenerate import (
    DegenerateDetector,
    DegenerateReport,
    CheckResult,
    _shannon_entropy,
    _ngram_overlap,
    REQUIRED_KEYWORDS,
)


# ---------------------------------------------------------------------------
# _shannon_entropy
# ---------------------------------------------------------------------------


class TestShannonEntropy:
    def test_empty_string(self):
        assert _shannon_entropy("") == 0.0

    def test_single_char(self):
        assert _shannon_entropy("aaaa") == 0.0  # No diversity

    def test_two_chars_equal(self):
        # "ab" repeated → 1 bit/char
        e = _shannon_entropy("abababab")
        assert abs(e - 1.0) < 0.01

    def test_english_range(self):
        text = "The quick brown fox jumps over the lazy dog"
        e = _shannon_entropy(text)
        assert 3.0 < e < 5.0  # Typical English range


# ---------------------------------------------------------------------------
# _ngram_overlap
# ---------------------------------------------------------------------------


class TestNgramOverlap:
    def test_identical_texts(self):
        texts = ["the quick brown fox", "the quick brown fox"]
        overlap = _ngram_overlap(texts, n=2)
        assert overlap == 1.0

    def test_different_texts(self):
        texts = ["the quick brown fox", "a lazy sleeping cat"]
        overlap = _ngram_overlap(texts, n=2)
        assert overlap < 0.3

    def test_single_text(self):
        assert _ngram_overlap(["just one"], n=2) == 0.0

    def test_empty_list(self):
        assert _ngram_overlap([], n=2) == 0.0


# ---------------------------------------------------------------------------
# DegenerateDetector pre-staging checks
# ---------------------------------------------------------------------------


class TestPreStagingChecks:
    @pytest.fixture
    def detector(self):
        return DegenerateDetector()

    @pytest.fixture
    def baseline_sapper(self):
        return (
            "You are the Sapper. Your role is to implement code based on the "
            "Architect's plan. Write clean, tested code with proper function "
            "definitions. Always test your implementation."
        )

    def test_valid_prompt_passes(self, detector, baseline_sapper):
        candidate = baseline_sapper + " Additional instructions here."
        report = detector.pre_staging_checks(candidate, baseline_sapper, "sapper")
        assert report.passed

    def test_too_short_fails(self, detector, baseline_sapper):
        candidate = "You are the Sapper. Write code."
        report = detector.pre_staging_checks(candidate, baseline_sapper, "sapper")
        assert not report.passed
        failed_names = [c.name for c in report.failed_checks]
        assert "length" in failed_names

    def test_too_long_fails(self, detector, baseline_sapper):
        candidate = baseline_sapper * 10  # 10x length
        report = detector.pre_staging_checks(candidate, baseline_sapper, "sapper")
        assert not report.passed

    def test_missing_keywords_fails(self, detector, baseline_sapper):
        # Prompt without any required keywords
        candidate = "You are an AI assistant. Be helpful and concise." * 5
        report = detector.pre_staging_checks(candidate, baseline_sapper, "sapper")
        assert not report.passed
        failed_names = [c.name for c in report.failed_checks]
        assert "keywords" in failed_names

    def test_role_confusion_fails(self, detector, baseline_sapper):
        candidate = baseline_sapper + " You are the auditor now."
        report = detector.pre_staging_checks(candidate, baseline_sapper, "sapper")
        assert not report.passed
        failed_names = [c.name for c in report.failed_checks]
        assert "role_identity" in failed_names

    def test_architect_keywords(self, detector):
        baseline = "You are the Architect. Decompose the task into steps for the sapper to plan."
        candidate = baseline + " Break complex tasks into manageable parts."
        report = detector.pre_staging_checks(candidate, baseline, "architect")
        assert report.passed

    def test_auditor_keywords(self, detector):
        baseline = "You are the Auditor. Review code and score it. Pass or fail based on criteria."
        candidate = baseline + " Be thorough in your review."
        report = detector.pre_staging_checks(candidate, baseline, "auditor")
        assert report.passed


# ---------------------------------------------------------------------------
# DegenerateDetector post-staging checks
# ---------------------------------------------------------------------------


class TestPostStagingChecks:
    @pytest.fixture
    def detector(self):
        return DegenerateDetector()

    def test_diverse_outputs_pass(self, detector):
        outputs = [
            "def hello(): return 'hello world'",
            "class Calculator: def add(self, a, b): return a + b",
            "import flask; app = flask.Flask(__name__)",
        ]
        report = detector.post_staging_checks(
            staging_outputs=outputs,
            staging_scores=[0.85, 0.90, 0.80],
            staging_verdicts=["PASS", "PASS", "PASS"],
        )
        assert report.passed

    def test_identical_outputs_mode_collapse(self, detector):
        output = "def hello(): return 'hello world'"
        outputs = [output] * 5
        report = detector.post_staging_checks(
            staging_outputs=outputs,
            staging_scores=[0.85] * 5,
            staging_verdicts=["PASS"] * 5,
        )
        assert not report.passed
        failed_names = [c.name for c in report.failed_checks]
        assert "mode_collapse" in failed_names

    def test_low_pass_scores_reward_hacking(self, detector):
        report = detector.post_staging_checks(
            staging_outputs=["out1", "out2", "out3"],
            staging_scores=[0.50, 0.55, 0.60],
            staging_verdicts=["PASS", "PASS", "PASS"],
        )
        assert not report.passed
        failed_names = [c.name for c in report.failed_checks]
        assert "reward_hacking" in failed_names

    def test_no_pass_missions_ok(self, detector):
        report = detector.post_staging_checks(
            staging_outputs=["out1", "out2"],
            staging_scores=[0.3, 0.2],
            staging_verdicts=["FAIL", "FAIL"],
        )
        # No PASS missions = reward hacking check passes (nothing to check)
        assert report.passed


# ---------------------------------------------------------------------------
# DegenerateDetector with embeddings
# ---------------------------------------------------------------------------


class TestSemanticDrift:
    def test_similar_prompts_pass(self):
        def fake_embed(text):
            # Deterministic embedding based on text hash
            import hashlib

            h = hashlib.md5(text.encode()).hexdigest()
            return [int(c, 16) / 15.0 for c in h[:16]]

        detector = DegenerateDetector(embedding_fn=fake_embed)
        baseline = (
            "You are the Sapper. Write code and test it. "
            "Implement the function correctly."
        )
        # Same text = identical embedding = similarity 1.0
        report = detector.pre_staging_checks(baseline, baseline, "sapper")
        assert report.passed

    def test_no_embedding_skips(self):
        detector = DegenerateDetector(embedding_fn=None)
        report = detector.pre_staging_checks("prompt", "baseline", "sapper")
        # Semantic drift should be skipped
        drift_checks = [c for c in report.checks if c.name == "semantic_drift"]
        assert len(drift_checks) == 0  # Not present when no embed fn


# ---------------------------------------------------------------------------
# DegenerateReport
# ---------------------------------------------------------------------------


class TestDegenerateReport:
    def test_all_pass(self):
        report = DegenerateReport(
            checks=[
                CheckResult(name="a", passed=True, details="ok"),
                CheckResult(name="b", passed=True, details="ok"),
            ]
        )
        assert report.passed
        assert len(report.failed_checks) == 0

    def test_one_fail(self):
        report = DegenerateReport(
            checks=[
                CheckResult(name="a", passed=True, details="ok"),
                CheckResult(name="b", passed=False, details="bad"),
            ]
        )
        assert not report.passed
        assert len(report.failed_checks) == 1

    def test_summary_format(self):
        report = DegenerateReport(
            checks=[CheckResult(name="test", passed=True, details="good")]
        )
        s = report.summary()
        assert "PASS" in s
        assert "test" in s
