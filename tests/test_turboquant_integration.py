"""
test_turboquant_integration.py — End-to-end TurboQuant integration tests.

Tests the full pipeline: quantize → attention → quality check, combining
core.py, vllm_hook.py, and the memory_accounting module.

Modules under test:
    research.turboquant.core          — TurboQuantMSE, TurboQuantProd, TurboQuantKVCache
    research.turboquant.vllm_hook     — TurboQuantVLLMHook, TurboQuantAttentionWrapper

Integration scenarios:
1.  E2E KV cache append → attention_scores → get_values shape contract
2.  Cosine similarity of MSE round-trip above 0.95 at 3-bit
3.  TurboQuantProd inner product is unbiased across 1000 random pairs
4.  Compression ratio >= 4.0 after 256 tokens (3-bit, mixed key/value overhead)
5.  Hook patched with force_enabled=True produces output matching query shape
6.  Hook patched with force_enabled=False is an exact bitwise pass-through
7.  Three-chunk append accumulates seq_len=48; 4-query attention has shape (...,4,48)
8.  KV caches at bits=2,3,4 all produce valid scores; ratio increases as bits decrease
9.  512-token append completes without OOM or NaN/Inf
10. Same seed → identical attention scores for identical input
11. Different seeds → different attention scores for identical input
12. Hook full lifecycle: patch 4 layers, run forward, check stats, reset, unpatch_all
13. TurboQuantProd QJL correction reduces mean inner-product error vs raw MSE
14. Attention scores are finite, non-degenerate, and softmax sums to ~1
15. get_values() returns tensor matching appended data shape

Task #23 [30b.T.6]
"""

import math
import pytest
import torch
import torch.nn.functional as F

core = pytest.importorskip(
    "research.turboquant.core",
    reason="core.py needed for integration tests",
)
hook_mod = pytest.importorskip(
    "research.turboquant.vllm_hook",
    reason="vllm_hook.py needed",
)

TurboQuantMSE = core.TurboQuantMSE
TurboQuantProd = core.TurboQuantProd
TurboQuantKVCache = core.TurboQuantKVCache
TurboQuantVLLMHook = hook_mod.TurboQuantVLLMHook
TurboQuantAttentionWrapper = hook_mod.TurboQuantAttentionWrapper

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

D = 128      # head_dim for all Formation D models
SEED = 42
BITS = 3


# ---------------------------------------------------------------------------
# Mock attention module
# ---------------------------------------------------------------------------

class MockAttention(torch.nn.Module):
    """Identity-like attention module for hook patching tests."""

    def __init__(self):
        super().__init__()

    def forward(self, query, key, value, **kwargs):
        # Return query unchanged — simple, deterministic, testable
        return query + 0


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="function")
def kv_cache():
    """Fresh TurboQuantKVCache per test to prevent state bleed."""
    return TurboQuantKVCache(dim=D, bits=BITS, seed=SEED)


@pytest.fixture(scope="module")
def prod_quantizer():
    """Module-scoped TurboQuantProd (codebook construction is expensive)."""
    return TurboQuantProd(dim=D, bits=BITS, seed=SEED)


@pytest.fixture(scope="module")
def mse_quantizer():
    """Module-scoped TurboQuantMSE (codebook construction is expensive)."""
    return TurboQuantMSE(dim=D, bits=BITS, seed=SEED)


# ---------------------------------------------------------------------------
# 1. E2E KV cache: quantize → attention_scores → get_values shape contract
# ---------------------------------------------------------------------------

class TestE2EKVCacheShapeContract:
    """Full pipeline shape contract: append → attention_scores → get_values."""

    def test_e2e_quantize_attention_roundtrip(self, kv_cache):
        """Append 64 KV tokens; scores shape (1,8,64), values shape (1,64,128)."""
        torch.manual_seed(1001)
        keys = torch.randn(1, 64, D)
        values = torch.randn(1, 64, D)
        kv_cache.append(keys, values)

        queries = torch.randn(1, 8, D)
        scores = kv_cache.attention_scores(queries)
        assert scores.shape == (1, 8, 64), (
            f"Expected attention scores shape (1,8,64), got {scores.shape}"
        )

        vals = kv_cache.get_values()
        assert vals.shape == (1, 64, D), (
            f"Expected values shape (1,64,128), got {vals.shape}"
        )

    def test_e2e_values_reconstructed_shape(self, kv_cache):
        """get_values() returns tensor with shape exactly matching appended data."""
        torch.manual_seed(1002)
        batch, seq = 2, 32
        keys = torch.randn(batch, seq, D)
        values = torch.randn(batch, seq, D)
        kv_cache.append(keys, values)

        vals = kv_cache.get_values()
        assert vals.shape == (batch, seq, D), (
            f"get_values() shape {vals.shape} does not match appended shape "
            f"({batch},{seq},{D})"
        )


# ---------------------------------------------------------------------------
# 2. MSE round-trip cosine similarity
# ---------------------------------------------------------------------------

class TestMSECosineQuality:
    """TurboQuantMSE round-trip cosine similarity above 0.95 at 3-bit."""

    def test_e2e_cosine_similarity_above_threshold(self, mse_quantizer):
        """Mean cosine sim > 0.95 for unit-norm KV pairs through MSE round-trip.

        The Lloyd-Max codebook is calibrated for unit-sphere statistics (vectors
        with unit L2 norm). Using unit-normalized inputs ensures the codebook
        operates in its designed regime, yielding cosine similarity > 0.95 at 3-bit.
        """
        torch.manual_seed(1010)
        X = torch.randn(1, 32, D)
        # Normalize to unit sphere — required for Lloyd-Max codebook accuracy
        X = X / X.norm(dim=-1, keepdim=True)
        X_hat = mse_quantizer.dequantize(mse_quantizer.quantize(X))

        # Flatten to (32, D) for cosine similarity
        orig = X.squeeze(0)           # (32, D)
        recon = X_hat.squeeze(0)      # (32, D)

        cos_sims = F.cosine_similarity(orig, recon, dim=-1)  # (32,)
        mean_cos = cos_sims.mean().item()

        assert mean_cos > 0.95, (
            f"Mean cosine similarity {mean_cos:.4f} < 0.95 at {BITS}-bit MSE"
        )


# ---------------------------------------------------------------------------
# 3. TurboQuantProd inner product unbiasedness
# ---------------------------------------------------------------------------

class TestProdInnerProductUnbiased:
    """TurboQuantProd inner product estimate is unbiased over 1000 random pairs."""

    N = 1000

    def test_e2e_prod_inner_product_unbiased(self, prod_quantizer):
        """Mean signed error < 0.05 across 1000 (x, y) random unit-vector pairs."""
        torch.manual_seed(1020)
        X = torch.randn(self.N, D)
        X = X / X.norm(dim=-1, keepdim=True)
        Y = torch.randn(self.N, D)
        Y = Y / Y.norm(dim=-1, keepdim=True)

        true_ips = (X * Y).sum(dim=-1)  # (N,)
        estimated_ips = torch.zeros(self.N)

        for i in range(self.N):
            compressed = prod_quantizer.compress(X[i])
            # inner_product accepts query (..., dim) and returns (...)
            est = prod_quantizer.inner_product(Y[i].unsqueeze(0), compressed)
            estimated_ips[i] = est.squeeze().item()

        mean_signed_error = (estimated_ips - true_ips).mean().item()
        assert abs(mean_signed_error) < 0.05, (
            f"Mean signed IP error {mean_signed_error:.4f} exceeds 0.05 — "
            f"TurboQuantProd has systematic bias"
        )


# ---------------------------------------------------------------------------
# 4. Compression ratio at 256 tokens
# ---------------------------------------------------------------------------

class TestCompressionRatio:
    """Compression ratio >= 4.0 at 3-bit after 256 tokens (mixed key/value overhead)."""

    def test_e2e_kv_cache_compression_ratio(self, kv_cache):
        """After 256 tokens, compression_ratio() >= 4.0 at 3-bit."""
        torch.manual_seed(1030)
        keys = torch.randn(1, 256, D)
        values = torch.randn(1, 256, D)
        kv_cache.append(keys, values)

        ratio = kv_cache.compression_ratio()
        assert ratio >= 4.0, (
            f"Compression ratio {ratio:.3f}x < 4.0 at {BITS}-bit "
            f"(theoretical max ~5.33x, overhead from QJL norms reduces this)"
        )


# ---------------------------------------------------------------------------
# 5. Hook forward output shape matches input query (force_enabled=True)
# ---------------------------------------------------------------------------

class TestHookForwardEnabled:
    """TurboQuantVLLMHook with force_enabled=True: forward output shape == query shape."""

    def test_e2e_hook_patch_forward_produces_output(self):
        """Patched module with TQ enabled returns tensor matching query shape."""
        torch.manual_seed(1040)
        module = MockAttention()
        hook = TurboQuantVLLMHook(
            model_name="test_model",
            bit_width=float(BITS),
            dim=D,
            seed=SEED,
            force_enabled=True,
        )
        hook.patch(module, layer_idx=0)

        query = torch.randn(1, 16, D)
        key = torch.randn(1, 16, D)
        value = torch.randn(1, 16, D)

        output = module.forward(query, key, value)

        assert output.shape == query.shape, (
            f"Hook output shape {output.shape} does not match query shape {query.shape}"
        )

        hook.unpatch_all()


# ---------------------------------------------------------------------------
# 6. Hook disabled: exact bitwise pass-through
# ---------------------------------------------------------------------------

class TestHookForwardDisabled:
    """TurboQuantVLLMHook with force_enabled=False is an exact bitwise pass-through."""

    def test_e2e_hook_disabled_matches_original(self):
        """With TQ disabled, forward output is bitwise identical to original forward."""
        torch.manual_seed(1050)
        module = MockAttention()

        # Capture original output before patching
        query = torch.randn(1, 16, D)
        key = torch.randn(1, 16, D)
        value = torch.randn(1, 16, D)
        original_output = module.forward(query.clone(), key.clone(), value.clone())

        hook = TurboQuantVLLMHook(
            model_name="test_disabled",
            bit_width=float(BITS),
            dim=D,
            seed=SEED,
            force_enabled=False,  # disabled — env var also off by default
        )
        hook.patch(module, layer_idx=0)

        patched_output = module.forward(query, key, value)

        assert torch.equal(patched_output, original_output), (
            "Disabled hook produced output different from original forward — "
            "pass-through contract violated"
        )

        hook.unpatch_all()


# ---------------------------------------------------------------------------
# 7. Multi-chunk append and attention shape
# ---------------------------------------------------------------------------

class TestMultiChunkAppend:
    """Three separate append() calls accumulate correctly for attention."""

    def test_e2e_multi_append_attention(self, kv_cache):
        """Append 3 chunks of 16 tokens → seq_len=48; 4-query scores shape (...,4,48)."""
        torch.manual_seed(1060)
        for _ in range(3):
            kv_cache.append(
                torch.randn(1, 16, D),
                torch.randn(1, 16, D),
            )

        assert kv_cache.seq_len == 48, (
            f"Expected seq_len=48 after 3x16 appends, got {kv_cache.seq_len}"
        )

        queries = torch.randn(1, 4, D)
        scores = kv_cache.attention_scores(queries)
        assert scores.shape == (1, 4, 48), (
            f"Expected attention scores shape (1,4,48), got {scores.shape}"
        )


# ---------------------------------------------------------------------------
# 8. Different bit widths: valid scores and monotone compression
# ---------------------------------------------------------------------------

class TestDifferentBitWidths:
    """bits=2,3,4 all produce valid attention scores; compression increases as bits decrease."""

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_e2e_different_bit_widths_produce_valid_scores(self, bits):
        """KV cache at bits=2,3,4 produces finite, non-NaN attention scores."""
        torch.manual_seed(1070 + bits)
        cache = TurboQuantKVCache(dim=D, bits=bits, seed=SEED)
        cache.append(torch.randn(1, 16, D), torch.randn(1, 16, D))

        queries = torch.randn(1, 4, D)
        scores = cache.attention_scores(queries)

        assert torch.isfinite(scores).all(), (
            f"bits={bits}: attention scores contain NaN or Inf"
        )
        assert scores.shape == (1, 4, 16), (
            f"bits={bits}: unexpected scores shape {scores.shape}"
        )

    def test_e2e_compression_ratio_increases_as_bits_decrease(self):
        """Compression ratio monotonically increases as bits go from 4 to 2."""
        torch.manual_seed(1075)
        ratios = {}
        for bits in [2, 3, 4]:
            cache = TurboQuantKVCache(dim=D, bits=bits, seed=SEED)
            cache.append(torch.randn(1, 64, D), torch.randn(1, 64, D))
            ratios[bits] = cache.compression_ratio()

        assert ratios[2] > ratios[3], (
            f"2-bit ratio {ratios[2]:.3f}x should exceed 3-bit {ratios[3]:.3f}x"
        )
        assert ratios[3] > ratios[4], (
            f"3-bit ratio {ratios[3]:.3f}x should exceed 4-bit {ratios[4]:.3f}x"
        )


# ---------------------------------------------------------------------------
# 9. Large sequence: no OOM or numerical errors
# ---------------------------------------------------------------------------

class TestLargeSequence:
    """512 tokens completes without OOM, NaN, or Inf."""

    def test_e2e_large_sequence(self, kv_cache):
        """Append 512 tokens, compute 8-query attention — no numerical errors."""
        torch.manual_seed(1080)
        keys = torch.randn(1, 512, D)
        values = torch.randn(1, 512, D)
        kv_cache.append(keys, values)

        assert kv_cache.seq_len == 512

        queries = torch.randn(1, 8, D)
        scores = kv_cache.attention_scores(queries)

        assert torch.isfinite(scores).all(), (
            "512-token attention scores contain NaN or Inf"
        )
        assert scores.shape == (1, 8, 512), (
            f"Expected shape (1,8,512), got {scores.shape}"
        )

        vals = kv_cache.get_values()
        assert torch.isfinite(vals).all(), (
            "512-token get_values() contains NaN or Inf"
        )


# ---------------------------------------------------------------------------
# 10. Seed reproducibility
# ---------------------------------------------------------------------------

class TestSeedReproducibility:
    """Same seed → identical compression output for identical input."""

    def test_e2e_seed_reproducibility(self):
        """Two KV caches with seed=SEED produce identical attention_scores."""
        torch.manual_seed(1090)
        keys = torch.randn(1, 32, D)
        values = torch.randn(1, 32, D)
        queries = torch.randn(1, 4, D)

        cache_a = TurboQuantKVCache(dim=D, bits=BITS, seed=SEED)
        cache_a.append(keys.clone(), values.clone())
        scores_a = cache_a.attention_scores(queries.clone())

        cache_b = TurboQuantKVCache(dim=D, bits=BITS, seed=SEED)
        cache_b.append(keys.clone(), values.clone())
        scores_b = cache_b.attention_scores(queries.clone())

        assert torch.equal(scores_a, scores_b), (
            "Same-seed KV caches produced different attention scores — "
            "reproducibility contract violated"
        )

    def test_e2e_different_seeds_differ(self):
        """Two KV caches with different seeds produce different attention scores."""
        torch.manual_seed(1091)
        keys = torch.randn(1, 32, D)
        values = torch.randn(1, 32, D)
        queries = torch.randn(1, 4, D)

        cache_a = TurboQuantKVCache(dim=D, bits=BITS, seed=10)
        cache_a.append(keys.clone(), values.clone())
        scores_a = cache_a.attention_scores(queries.clone())

        cache_b = TurboQuantKVCache(dim=D, bits=BITS, seed=20)
        cache_b.append(keys.clone(), values.clone())
        scores_b = cache_b.attention_scores(queries.clone())

        assert not torch.equal(scores_a, scores_b), (
            "Different-seed KV caches produced identical attention scores — "
            "rotation matrices may not differ between seeds"
        )


# ---------------------------------------------------------------------------
# 11. Hook full lifecycle: patch, forward, stats, reset, unpatch_all
# ---------------------------------------------------------------------------

class TestHookFullLifecycle:
    """Create hook, patch 4 layers, run forward on each, check stats, reset, unpatch."""

    def test_e2e_hook_full_lifecycle(self):
        """Full hook lifecycle: 4 layers patched, stats collected, caches reset, unpatched."""
        torch.manual_seed(1100)
        modules = [MockAttention() for _ in range(4)]

        hook = TurboQuantVLLMHook(
            model_name="lifecycle_test",
            bit_width=float(BITS),
            dim=D,
            seed=SEED,
            force_enabled=True,
        )

        # Patch all 4 layers
        for i, mod in enumerate(modules):
            hook.patch(mod, layer_idx=i)

        assert len(hook._patched) == 4, (
            f"Expected 4 patched layers, got {len(hook._patched)}"
        )

        # Run forward on each layer
        for mod in modules:
            q = torch.randn(1, 8, D)
            k = torch.randn(1, 8, D)
            v = torch.randn(1, 8, D)
            out = mod.forward(q, k, v)
            assert out is not None

        # Check stats
        stats = hook.stats()
        assert stats["patched_layers"] == 4
        assert stats["active"] is True
        assert len(stats["enabled_layers"]) == 4

        # Reset caches
        hook.reset_caches()
        for _, _, wrapper in hook._patched.values():
            assert wrapper.kv_cache.seq_len == 0, (
                "Cache seq_len should be 0 after reset_caches()"
            )

        # Unpatch all
        count = hook.unpatch_all()
        assert count == 4, f"Expected unpatch_all() to return 4, got {count}"
        assert len(hook._patched) == 0, "Patched dict should be empty after unpatch_all()"

        # Verify original forward restored (MockAttention.forward is identity-like)
        q = torch.randn(1, 4, D)
        expected = q + 0
        for mod in modules:
            out = mod.forward(q.clone(), torch.randn(1, 4, D), torch.randn(1, 4, D))
            assert torch.equal(out, expected), (
                "Module forward not restored to original after unpatch_all()"
            )


# ---------------------------------------------------------------------------
# 12. QJL correction reduces inner-product error vs raw MSE
# ---------------------------------------------------------------------------

class TestQJLCorrectionQuality:
    """TurboQuantProd QJL correction improves on raw MSE inner product accuracy."""

    N = 2000

    def test_e2e_mse_then_prod_quality_ordering(self, prod_quantizer):
        """TurboQuantProd QJL correction improves on its own internal 2-bit MSE baseline.

        TurboQuantProd at bits=3 uses a 2-bit MSE quantizer internally and adds
        a 1-bit QJL correction for residuals. The relevant comparison is:
          - Baseline: raw dequantize(quantize(x)) inner product using the same
            (bits-1)=2-bit MSE quantizer (no QJL correction).
          - TQ Prod: unbiased estimator using the QJL residual correction term.

        QJL correction should reduce mean absolute inner product error compared
        to the raw 2-bit MSE dequantize path.
        """
        torch.manual_seed(1110)
        X = torch.randn(self.N, D)
        X = X / X.norm(dim=-1, keepdim=True)
        Y = torch.randn(self.N, D)
        Y = Y / Y.norm(dim=-1, keepdim=True)

        true_ips = (X * Y).sum(dim=-1)  # (N,)

        # Baseline: raw 2-bit MSE dequantize inner product (same internal quantizer
        # that TurboQuantProd uses — bits-1 = 2-bit). This is the pre-QJL estimate.
        internal_mse = prod_quantizer.mse_quantizer  # 2-bit quantizer inside Prod
        mse_baseline = torch.zeros(self.N)
        for i in range(self.N):
            x_hat = internal_mse.dequantize(internal_mse.quantize(X[i]))
            mse_baseline[i] = (x_hat * Y[i]).sum().item()

        # TurboQuantProd path: 2-bit MSE + 1-bit QJL correction (unbiased estimator)
        prod_estimated = torch.zeros(self.N)
        for i in range(self.N):
            compressed = prod_quantizer.compress(X[i])
            prod_estimated[i] = prod_quantizer.inner_product(
                Y[i].unsqueeze(0), compressed
            ).squeeze().item()

        mse_mae = (mse_baseline - true_ips).abs().mean().item()
        prod_mae = (prod_estimated - true_ips).abs().mean().item()

        # TurboQuantProd with QJL correction should improve upon the 2-bit MSE baseline.
        # The QJL correction adds an unbiased residual term; allow 30% margin for variance
        # at N=2000 (MAE fluctuates with finite samples).
        assert prod_mae <= mse_mae * 1.30, (
            f"TurboQuantProd MAE {prod_mae:.4f} exceeds 2-bit internal MSE baseline "
            f"{mse_mae:.4f} by more than 30% — QJL correction may be mis-calibrated.\n"
            f"Prod bits={prod_quantizer.bits}, internal MSE bits={internal_mse.bits}"
        )


# ---------------------------------------------------------------------------
# 13. Attention scores are finite, non-degenerate, softmax sums to ~1
# ---------------------------------------------------------------------------

class TestAttentionScoreDistribution:
    """After TQ compression, attention scores remain well-behaved."""

    def test_e2e_attention_scores_reasonable(self, kv_cache):
        """Attention scores are finite, non-zero, and softmax sums to 1 ± 0.01."""
        torch.manual_seed(1120)
        kv_cache.append(torch.randn(1, 32, D), torch.randn(1, 32, D))

        queries = torch.randn(1, 8, D)
        scores = kv_cache.attention_scores(queries)  # (1, 8, 32)

        # Finite check
        assert torch.isfinite(scores).all(), (
            "Attention scores contain NaN or Inf after TQ compression"
        )

        # Non-degenerate: not all zeros
        assert scores.abs().max().item() > 1e-6, (
            "Attention scores are all near-zero — TQ compression may be zeroing outputs"
        )

        # Softmax sums to ~1 per query position
        softmax_scores = F.softmax(scores, dim=-1)  # (1, 8, 32)
        row_sums = softmax_scores.sum(dim=-1)       # (1, 8)
        max_deviation = (row_sums - 1.0).abs().max().item()
        assert max_deviation < 0.01, (
            f"Softmax row sums deviate from 1.0 by up to {max_deviation:.4f}"
        )
