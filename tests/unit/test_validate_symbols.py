"""Tests for validate_symbols.py — hallucination detection."""
from unittest.mock import patch

from validate_symbols import extract_mentioned_symbols, validate, COMMON_WORDS


class TestExtractMentionedSymbols:
    def test_real_symbols_detected(self):
        ground_truth = {"curl_easy_init", "curl_easy_perform", "fopen", "malloc"}
        text = "The binary calls curl_easy_init to set up, then curl_easy_perform."
        real, hallucinated = extract_mentioned_symbols(text, ground_truth)
        assert "curl_easy_init" in real
        assert "curl_easy_perform" in real

    def test_hallucinated_symbols_flagged(self):
        ground_truth = {"curl_easy_init", "fopen"}
        text = "Uses fake_function_xyz and another_bogus_call."
        real, hallucinated = extract_mentioned_symbols(text, ground_truth)
        assert len(real) == 0
        assert "fake_function_xyz" in hallucinated
        assert "another_bogus_call" in hallucinated

    def test_common_words_excluded(self):
        ground_truth = {"curl_easy_init"}
        text = "The function performs analysis and uses curl_easy_init."
        real, hallucinated = extract_mentioned_symbols(text, ground_truth)
        assert "function" not in hallucinated
        assert "performs" not in hallucinated
        assert "analysis" not in hallucinated

    def test_short_tokens_excluded(self):
        ground_truth = {"curl_easy_init"}
        text = "It is an OK curl_easy_init call."
        real, hallucinated = extract_mentioned_symbols(text, ground_truth)
        # "is", "an", "OK" should be excluded (< 3 chars or no underscore)
        assert "is" not in hallucinated
        assert "an" not in hallucinated

    def test_underscore_required_for_non_ground_truth(self):
        ground_truth = {"curl_easy_init"}
        # "someword" has no underscore and isn't in ground truth → filtered
        text = "someword curl_easy_init"
        real, hallucinated = extract_mentioned_symbols(text, ground_truth)
        assert "someword" not in hallucinated
        assert "curl_easy_init" in real


class TestValidate:
    @patch("validate_symbols.get_ground_truth_symbols")
    def test_high_precision(self, mock_gt):
        mock_gt.return_value = {"curl_easy_init", "curl_easy_perform", "fopen", "malloc", "free"}
        text = "Uses curl_easy_init and curl_easy_perform. Also calls fopen."
        result = validate("/fake/binary", text)
        assert result["real_symbols_mentioned"] >= 3
        assert result["precision"] > 0.8
        assert result["g3_fpr_pass"] is True
        assert result["g3_min_real_symbols_pass"] is True

    @patch("validate_symbols.get_ground_truth_symbols")
    def test_high_hallucination(self, mock_gt):
        mock_gt.return_value = {"curl_easy_init"}
        text = "Uses fake_func_one, fake_func_two, bogus_call_three, and fake_func_four."
        result = validate("/fake/binary", text)
        assert result["hallucinated_symbols"] >= 3
        assert result["fpr_hallucination_rate"] > 0.5
        assert result["g3_fpr_pass"] is False

    @patch("validate_symbols.get_ground_truth_symbols")
    def test_empty_text(self, mock_gt):
        mock_gt.return_value = {"curl_easy_init", "fopen"}
        result = validate("/fake/binary", "")
        assert result["total_symbols_mentioned"] == 0
        assert result["tpr"] == 0.0

    @patch("validate_symbols.get_ground_truth_symbols")
    def test_empty_ground_truth(self, mock_gt):
        mock_gt.return_value = set()
        result = validate("/fake/binary", "uses curl_easy_init")
        assert result["ground_truth_count"] == 0
        assert result["tpr"] == 0.0
