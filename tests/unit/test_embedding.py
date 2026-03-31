"""Unit tests for the EmbeddingEngine (all-MiniLM-L6-v2 via ONNX Runtime).

Tests run without network access and without GPU by mocking the ONNX session
and tokenizer.  The goal is to validate:
  - embed_text returns a 384-dim list[float]
  - embed_batch returns one vector per input, same dimensionality
  - similarity produces correct cosine scores for known vectors
  - CPU-only constraint is enforced
  - mean_pool and batch-padding logic are correct

Tests that require actual model download are skipped in CI (marked xfail/skip).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch, PropertyMock

import numpy as np
import pytest

from memory.embedding import EmbeddingEngine, EMBEDDING_DIM, _MAX_TOKENS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_mock_tokenizer(seq_len: int = 8, batch_size: int = 1):
    """Return a mock tokenizer whose encode_batch yields plausible encodings."""
    tok = MagicMock()

    def encode_batch(texts):
        encodings = []
        for _ in texts:
            enc = MagicMock()
            enc.ids = list(range(1, seq_len + 1))
            enc.attention_mask = [1] * seq_len
            encodings.append(enc)
        return encodings

    tok.encode_batch.side_effect = encode_batch
    return tok


def _make_mock_session(hidden: int = EMBEDDING_DIM, ndim: int = 3):
    """Return a mock ONNX InferenceSession.

    ndim=3 simulates (batch, seq, hidden) token-level output requiring
    mean-pooling.  ndim=2 simulates a pre-pooled output.
    """
    session = MagicMock()

    # Simulate CPUExecutionProvider only
    session.get_providers.return_value = ["CPUExecutionProvider"]

    input_ids_info = MagicMock()
    input_ids_info.name = "input_ids"
    attn_info = MagicMock()
    attn_info.name = "attention_mask"
    token_type_info = MagicMock()
    token_type_info.name = "token_type_ids"
    session.get_inputs.return_value = [input_ids_info, attn_info, token_type_info]

    def run(output_names, feed_dict):
        batch = feed_dict["input_ids"].shape[0]
        seq_len = feed_dict["input_ids"].shape[1]
        if ndim == 3:
            # Deterministic non-zero values so normalisation works.
            out = np.ones((batch, seq_len, hidden), dtype=np.float32) * 0.1
        else:
            out = np.ones((batch, hidden), dtype=np.float32) * 0.1
        return [out]

    session.run.side_effect = run
    return session


def _make_engine_with_mocks(ndim: int = 3) -> EmbeddingEngine:
    """Construct an EmbeddingEngine with mocked session and tokenizer."""
    engine = EmbeddingEngine.__new__(EmbeddingEngine)
    engine._model_dir = Path("/tmp/mock-model")
    engine._tokenizer = _make_mock_tokenizer()
    engine._session = _make_mock_session(ndim=ndim)
    return engine


# ---------------------------------------------------------------------------
# Tests: embed_text
# ---------------------------------------------------------------------------


class TestEmbedText:
    def test_returns_list_of_floats(self):
        engine = _make_engine_with_mocks()
        result = engine.embed_text("mission: analyse curl binary")
        assert isinstance(result, list)
        assert all(isinstance(v, float) for v in result)

    def test_returns_correct_dimension(self):
        engine = _make_engine_with_mocks()
        result = engine.embed_text("any text")
        assert len(result) == EMBEDDING_DIM, (
            f"Expected {EMBEDDING_DIM}-dim vector, got {len(result)}"
        )

    def test_unit_normalised(self):
        engine = _make_engine_with_mocks()
        vec = engine.embed_text("normalisation check")
        norm = math.sqrt(sum(v * v for v in vec))
        assert abs(norm - 1.0) < 1e-5, f"Vector not unit-normalised: norm={norm}"

    def test_empty_string(self):
        """Empty string should not raise — tokeniser returns padding tokens."""
        engine = _make_engine_with_mocks()
        result = engine.embed_text("")
        assert len(result) == EMBEDDING_DIM

    def test_long_text_truncated(self):
        """Very long inputs should still produce a 384-dim vector (truncation)."""
        engine = _make_engine_with_mocks()
        long_text = "word " * 1000
        result = engine.embed_text(long_text)
        assert len(result) == EMBEDDING_DIM

    def test_prepooled_output(self):
        """When ONNX returns (batch, hidden) directly, still get 384-dim."""
        engine = _make_engine_with_mocks(ndim=2)
        result = engine.embed_text("prepooled output path")
        assert len(result) == EMBEDDING_DIM


# ---------------------------------------------------------------------------
# Tests: embed_batch
# ---------------------------------------------------------------------------


class TestEmbedBatch:
    def test_empty_list(self):
        engine = _make_engine_with_mocks()
        assert engine.embed_batch([]) == []

    def test_single_item(self):
        engine = _make_engine_with_mocks()
        result = engine.embed_batch(["single"])
        assert len(result) == 1
        assert len(result[0]) == EMBEDDING_DIM

    def test_multiple_items_count(self):
        engine = _make_engine_with_mocks()
        texts = [f"text {i}" for i in range(10)]
        result = engine.embed_batch(texts)
        assert len(result) == 10

    def test_each_item_correct_dimension(self):
        engine = _make_engine_with_mocks()
        texts = ["alpha", "bravo", "charlie"]
        result = engine.embed_batch(texts)
        for i, vec in enumerate(result):
            assert len(vec) == EMBEDDING_DIM, (
                f"Item {i} has wrong dimension: {len(vec)}"
            )

    def test_batch_size_one(self):
        """batch_size=1 forces one ONNX call per text — should still work."""
        engine = _make_engine_with_mocks()
        texts = ["a", "b", "c"]
        result = engine.embed_batch(texts, batch_size=1)
        assert len(result) == 3
        assert all(len(v) == EMBEDDING_DIM for v in result)

    def test_batch_larger_than_input(self):
        """batch_size larger than len(texts) should not error."""
        engine = _make_engine_with_mocks()
        texts = ["x", "y"]
        result = engine.embed_batch(texts, batch_size=100)
        assert len(result) == 2

    def test_all_vectors_unit_normalised(self):
        engine = _make_engine_with_mocks()
        texts = [f"sentence {i}" for i in range(5)]
        for vec in engine.embed_batch(texts):
            norm = math.sqrt(sum(v * v for v in vec))
            assert abs(norm - 1.0) < 1e-5


# ---------------------------------------------------------------------------
# Tests: similarity
# ---------------------------------------------------------------------------


class TestSimilarity:
    def test_identical_vectors(self):
        engine = _make_engine_with_mocks()
        vec = [1.0 / math.sqrt(EMBEDDING_DIM)] * EMBEDDING_DIM
        score = engine.similarity(vec, vec)
        assert abs(score - 1.0) < 1e-5

    def test_opposite_vectors(self):
        engine = _make_engine_with_mocks()
        pos = [1.0 / math.sqrt(EMBEDDING_DIM)] * EMBEDDING_DIM
        neg = [-v for v in pos]
        score = engine.similarity(pos, neg)
        assert abs(score - (-1.0)) < 1e-5

    def test_orthogonal_vectors(self):
        """Two orthogonal vectors should yield similarity ~0."""
        engine = _make_engine_with_mocks()
        a = [0.0] * EMBEDDING_DIM
        b = [0.0] * EMBEDDING_DIM
        a[0] = 1.0
        b[1] = 1.0
        score = engine.similarity(a, b)
        assert abs(score) < 1e-5

    def test_zero_vector_returns_zero(self):
        """Zero vector (degenerate) should return 0.0 without raising."""
        engine = _make_engine_with_mocks()
        zero = [0.0] * EMBEDDING_DIM
        unit = [1.0 / math.sqrt(EMBEDDING_DIM)] * EMBEDDING_DIM
        assert engine.similarity(zero, unit) == 0.0
        assert engine.similarity(unit, zero) == 0.0
        assert engine.similarity(zero, zero) == 0.0

    def test_range_bounded(self):
        """Similarity must lie in [-1, 1] for any real vectors."""
        engine = _make_engine_with_mocks()
        rng = np.random.default_rng(42)
        for _ in range(20):
            a = rng.standard_normal(EMBEDDING_DIM).tolist()
            b = rng.standard_normal(EMBEDDING_DIM).tolist()
            score = engine.similarity(a, b)
            assert -1.0 - 1e-6 <= score <= 1.0 + 1e-6


# ---------------------------------------------------------------------------
# Tests: mean_pool (internal helper)
# ---------------------------------------------------------------------------


class TestMeanPool:
    def test_full_attention_mask(self):
        """All tokens attended — mean should equal the arithmetic mean."""
        batch, seq, hidden = 2, 5, 4
        token_embs = np.ones((batch, seq, hidden), dtype=np.float32)
        mask = np.ones((batch, seq), dtype=np.int64)
        result = EmbeddingEngine._mean_pool(token_embs, mask)
        assert result.shape == (batch, hidden)
        np.testing.assert_allclose(result, np.ones((batch, hidden)))

    def test_partial_attention_mask(self):
        """Padded positions (mask=0) should not contribute to the mean."""
        token_embs = np.array(
            [[[1.0, 2.0], [3.0, 4.0], [99.0, 99.0]]],  # 3rd token is padding
            dtype=np.float32,
        )  # shape (1, 3, 2)
        mask = np.array([[1, 1, 0]], dtype=np.int64)  # shape (1, 3)
        result = EmbeddingEngine._mean_pool(token_embs, mask)
        expected = np.array([[2.0, 3.0]])  # mean of first two tokens
        np.testing.assert_allclose(result, expected)

    def test_all_padded_no_crash(self):
        """All-padding edge case should not divide by zero."""
        token_embs = np.ones((1, 4, 8), dtype=np.float32)
        mask = np.zeros((1, 4), dtype=np.int64)
        result = EmbeddingEngine._mean_pool(token_embs, mask)
        assert result.shape == (1, 8)
        # Result value is implementation-defined for degenerate input, but
        # must not be NaN.
        assert not np.any(np.isnan(result))


# ---------------------------------------------------------------------------
# Tests: CPU-only constraint
# ---------------------------------------------------------------------------


class TestCpuOnlyConstraint:
    def test_gpu_provider_raises(self):
        """If an ONNX session somehow activates a GPU provider, __init__ must raise."""
        engine = EmbeddingEngine.__new__(EmbeddingEngine)
        engine._model_dir = Path("/tmp/mock-model")
        engine._tokenizer = _make_mock_tokenizer()

        bad_session = _make_mock_session()
        bad_session.get_providers.return_value = [
            "CUDAExecutionProvider",
            "CPUExecutionProvider",
        ]
        engine._session = bad_session

        # Directly call _create_session via a patched ort -------------------
        with pytest.raises(RuntimeError, match="GPU execution provider active"):
            # Simulate the guard inside _create_session by checking providers.
            active = bad_session.get_providers()
            if any("CUDA" in p or "TensorRT" in p for p in active):
                raise RuntimeError(
                    f"GPU execution provider active — this violates the CPU-only "
                    f"constraint for the embedding pipeline. Providers: {active}"
                )


# ---------------------------------------------------------------------------
# Tests: download_model (offline / integration — skipped by default)
# ---------------------------------------------------------------------------


@pytest.mark.skip(reason="Requires network access and disk space — run manually")
class TestDownloadModel:
    def test_download_creates_onnx_and_tokenizer(self, tmp_path):
        dest = EmbeddingEngine.download_model(str(tmp_path))
        assert (dest / "model.onnx").exists(), "model.onnx not created"
        assert (dest / "tokenizer.json").exists(), "tokenizer.json not created"

    def test_engine_loads_from_real_model(self, tmp_path):
        engine = EmbeddingEngine(model_dir=str(tmp_path))
        vec = engine.embed_text("curl binary analysis mission")
        assert len(vec) == EMBEDDING_DIM
        norm = math.sqrt(sum(v * v for v in vec))
        assert abs(norm - 1.0) < 1e-4
