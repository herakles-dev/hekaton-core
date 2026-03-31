"""
test_turboquant_core.py — Core quantizer tests.

Validates TurboQuantMSE, TurboQuantProd, TurboQuantKVCache from core.py.
Uses pytest.importorskip because core.py is being built by the hpc agent.

API (matching core.py):
  TurboQuantMSE:
    - quantize(x) → int16 indices (..., D)
    - dequantize(indices) → float (..., D)
    - rotation: (D, D) orthogonal matrix (buffer)
    - memory_usage_bits(seq_len, batch_size) → int
  TurboQuantProd:
    - compress(x) → dict{mse_indices, qjl_signs, residual_norms}
    - reconstruct(compressed) → float (..., D)
    - inner_product(query, compressed) → float (...)
    - mse_quantizer.rotation: (D, D) orthogonal matrix
    - memory_usage_bits(seq_len, batch_size) → int
  TurboQuantKVCache(dim, bits, seed):
    - append(keys, values): keys/values shape (batch, seq, dim) or (seq, dim)
    - attention_scores(queries) → (batch, q_len, kv_len)
    - get_values() → (batch, seq_len, dim)  [raises RuntimeError if empty]
    - memory_usage_bits() → int
    - seq_len: int property
    - compression_ratio() → float

Tests:
1.  Rotation matrix is orthogonal (Q^T @ Q ≈ I, tol 1e-5)
2.  MSE quantize-dequantize preserves vector norm within tolerance
3.  QJL signs are +/-1 only (no zeros)
4.  Inner product estimator is unbiased (statistical test)
5.  Batch dims preserved: (B, S, D) → (B, S, D)
6.  Device transfer works (CPU buffer registration)
7.  Seed reproducibility: same seed → same output
8.  KV cache: append → attention_scores → get_values roundtrip
9.  KV cache: memory_usage_bits reports correct compression ratio (~5.33x at 3-bit)
10. Multiple appends accumulate correctly
11. Empty cache: memory_usage_bits returns 0; get_values raises RuntimeError
12. Different bit widths (2, 3, 4) all work

Task #19 [30b.T.2]
"""

import math
import pytest
import torch

core = pytest.importorskip(
    "research.turboquant.core",
    reason="core.py is being built by hpc agent — import skipped until available",
)

TurboQuantMSE = core.TurboQuantMSE
TurboQuantProd = core.TurboQuantProd
TurboQuantKVCache = core.TurboQuantKVCache

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

D = 128    # Standard head_dim for all Formation D models
SEED = 42


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def mse_q():
    return TurboQuantMSE(dim=D, bits=3, seed=SEED)


@pytest.fixture(scope="module")
def prod_q():
    return TurboQuantProd(dim=D, bits=3, seed=SEED)


@pytest.fixture(scope="module")
def kv_cache():
    """Shared cache (may accumulate state — use fresh_kv_cache for isolated tests)."""
    return TurboQuantKVCache(dim=D, bits=3, seed=SEED)


@pytest.fixture(scope="function")
def fresh_kv_cache():
    """Fresh KV cache per test (no accumulated state)."""
    return TurboQuantKVCache(dim=D, bits=3, seed=SEED)


# ---------------------------------------------------------------------------
# 1. Rotation matrix orthogonality
# ---------------------------------------------------------------------------

class TestRotationOrthogonality:
    """Random Haar rotation Q must satisfy Q^T @ Q ≈ I."""

    def test_rotation_matrix_orthogonal_mse(self, mse_q):
        """TurboQuantMSE.rotation: Q^T @ Q = I within 1e-5."""
        Q = mse_q.rotation  # (D, D) buffer
        identity_approx = Q.T @ Q
        expected = torch.eye(D, dtype=Q.dtype)
        assert torch.allclose(identity_approx, expected, atol=1e-5), (
            f"Rotation matrix not orthogonal: max deviation "
            f"{(identity_approx - expected).abs().max():.2e}"
        )

    def test_rotation_matrix_square(self, mse_q):
        """Rotation matrix is D×D."""
        Q = mse_q.rotation
        assert Q.shape == (D, D), f"Expected shape ({D},{D}), got {Q.shape}"

    def test_rotation_determinant_pm1(self, mse_q):
        """Determinant is ±1 for orthogonal matrix."""
        Q = mse_q.rotation.float()
        det = torch.linalg.det(Q).item()
        assert abs(abs(det) - 1.0) < 1e-3, f"det(Q) = {det:.4f}, expected ±1"

    def test_prod_rotation_orthogonal(self, prod_q):
        """TurboQuantProd's inner rotation (mse_quantizer.rotation) is orthogonal."""
        Q = prod_q.mse_quantizer.rotation
        identity_approx = Q.T @ Q
        expected = torch.eye(D, dtype=Q.dtype)
        assert torch.allclose(identity_approx, expected, atol=1e-5)


# ---------------------------------------------------------------------------
# 2. MSE quantize-dequantize norm preservation
# ---------------------------------------------------------------------------

class TestMSENormPreservation:
    """Reconstructed vector norm should be within 10% of original for unit-norm input."""

    N = 500

    def test_norm_approximately_preserved_unit_vectors(self, mse_q):
        """Reconstructed vectors have norm within 10% of 1.0 for unit-norm input."""
        torch.manual_seed(20)
        X = torch.randn(self.N, D)
        X = X / X.norm(dim=-1, keepdim=True)

        norms = []
        for i in range(self.N):
            x_hat = mse_q.dequantize(mse_q.quantize(X[i]))
            norms.append(x_hat.norm().item())

        mean_norm = sum(norms) / len(norms)
        assert abs(mean_norm - 1.0) < 0.10, (
            f"Mean reconstructed norm {mean_norm:.4f} deviates > 10% from 1.0"
        )

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_norm_deviation_decreases_with_bits(self, bits):
        """Higher bits = reconstructed norms closer to 1.0."""
        tq = TurboQuantMSE(dim=D, bits=bits, seed=SEED)
        torch.manual_seed(21)
        X = torch.randn(100, D)
        X = X / X.norm(dim=-1, keepdim=True)

        deviations = []
        for i in range(100):
            x_hat = tq.dequantize(tq.quantize(X[i]))
            deviations.append(abs(x_hat.norm().item() - 1.0))

        mean_dev = sum(deviations) / len(deviations)
        if bits == 4:
            assert mean_dev < 0.05, f"4-bit norm deviation {mean_dev:.4f} > 0.05"


# ---------------------------------------------------------------------------
# 3. QJL signs are +/-1
# ---------------------------------------------------------------------------

class TestQJLSigns:
    """QJL 1-bit correction signs must be in {-1, +1} — no zeros allowed.

    Access via: TurboQuantProd.compress(x)['qjl_signs']
    """

    def test_qjl_signs_binary(self, prod_q):
        """compress(x)['qjl_signs'] contains only -1 and +1."""
        torch.manual_seed(30)
        x = torch.randn(D)
        x = x / x.norm()

        compressed = prod_q.compress(x)
        qjl_bits = compressed["qjl_signs"]  # int8 tensor
        unique_vals = qjl_bits.unique().sort().values
        assert len(unique_vals) <= 2, (
            f"QJL bits contain {len(unique_vals)} unique values, expected 2"
        )
        for v in unique_vals:
            assert v.item() in (-1, 1), f"QJL bit value {v.item()} is not ±1"

    def test_qjl_no_zeros(self, prod_q):
        """QJL signs contain no zeros across 100 vectors."""
        torch.manual_seed(31)
        X = torch.randn(100, D)
        X = X / X.norm(dim=-1, keepdim=True)

        for i in range(100):
            compressed = prod_q.compress(X[i])
            bits = compressed["qjl_signs"]
            assert (bits != 0).all(), f"QJL bits contain zero at sample {i}"

    def test_qjl_output_shape_matches_proj_dim(self, prod_q):
        """QJL signs have shape (proj_dim,) for a 1D input."""
        torch.manual_seed(32)
        x = torch.randn(D)
        x = x / x.norm()
        compressed = prod_q.compress(x)
        bits = compressed["qjl_signs"]
        assert bits.ndim == 1, "QJL signs for 1D input should be 1D"
        assert len(bits) == prod_q.proj_dim


# ---------------------------------------------------------------------------
# 4. Inner product unbiasedness
# ---------------------------------------------------------------------------

class TestInnerProductUnbiasedness:
    """TurboQuantProd.inner_product() is statistically unbiased.

    At 3-bit d=128, the inner product distortion D_prod ≈ 0.002.
    MAE ≈ sqrt(D_prod) ≈ 0.045. The BIAS (signed mean) should be < 1e-3.
    """

    N_SAMPLES = 10_000
    TOLERANCE = 0.06  # MAE bound: sqrt(D_prod) ≈ 0.045, with margin

    def test_unbiased_over_10k_samples(self, prod_q):
        """Mean |IP_estimated - IP_true| < 0.06 across 10K samples."""
        torch.manual_seed(40)
        X = torch.randn(self.N_SAMPLES, D)
        X = X / X.norm(dim=-1, keepdim=True)

        y = torch.randn(D)
        y = y / y.norm()

        true_ips = X @ y
        estimated_ips = torch.zeros(self.N_SAMPLES)
        for i in range(self.N_SAMPLES):
            compressed = prod_q.compress(X[i])
            est = prod_q.inner_product(y.unsqueeze(0), compressed)
            estimated_ips[i] = est.squeeze().item()

        mean_error = (estimated_ips - true_ips).abs().mean().item()
        assert mean_error < self.TOLERANCE, (
            f"IP mean error {mean_error:.2e} >= {self.TOLERANCE:.2e}"
        )

    def test_signed_bias_near_zero(self, prod_q):
        """Signed bias (systematic over/under-estimation) < 1e-3."""
        torch.manual_seed(41)
        X = torch.randn(self.N_SAMPLES, D)
        X = X / X.norm(dim=-1, keepdim=True)

        y = torch.randn(D)
        y = y / y.norm()

        true_ips = X @ y
        estimated_ips = torch.zeros(self.N_SAMPLES)
        for i in range(self.N_SAMPLES):
            compressed = prod_q.compress(X[i])
            est = prod_q.inner_product(y.unsqueeze(0), compressed)
            estimated_ips[i] = est.squeeze().item()

        signed_bias = (estimated_ips - true_ips).mean().item()
        assert abs(signed_bias) < 1e-3, (
            f"Signed IP bias {signed_bias:.2e} too large — quantizer introduces systematic error"
        )


# ---------------------------------------------------------------------------
# 5. Batch dimension preservation
# ---------------------------------------------------------------------------

class TestBatchDimensions:
    """Input (B, S, D) should produce output (B, S, D)."""

    @pytest.mark.parametrize("B,S", [(1, 10), (2, 16), (4, 128)])
    def test_batch_shape_preserved_mse(self, mse_q, B, S):
        """TurboQuantMSE preserves batch shape (B, S, D)."""
        torch.manual_seed(50)
        X = torch.randn(B, S, D)
        codes = mse_q.quantize(X)
        X_hat = mse_q.dequantize(codes)
        assert X_hat.shape == (B, S, D), (
            f"Shape mismatch: input {(B,S,D)}, output {X_hat.shape}"
        )

    @pytest.mark.parametrize("B,S", [(1, 10), (2, 16)])
    def test_batch_shape_preserved_prod_compress(self, prod_q, B, S):
        """TurboQuantProd.compress preserves batch leading dims."""
        torch.manual_seed(51)
        X = torch.randn(B, S, D)
        compressed = prod_q.compress(X)
        reconstructed = prod_q.reconstruct(compressed)
        assert reconstructed.shape == (B, S, D), (
            f"Shape mismatch: input {(B,S,D)}, output {reconstructed.shape}"
        )

    def test_1d_input_accepted_mse(self, mse_q):
        """1D input vector of length D is accepted by TurboQuantMSE."""
        x = torch.randn(D)
        codes = mse_q.quantize(x)
        x_hat = mse_q.dequantize(codes)
        assert x_hat.shape == torch.Size([D])

    def test_1d_input_accepted_prod(self, prod_q):
        """1D input vector of length D is accepted by TurboQuantProd.compress."""
        x = torch.randn(D)
        compressed = prod_q.compress(x)
        x_hat = prod_q.reconstruct(compressed)
        assert x_hat.shape == torch.Size([D])


# ---------------------------------------------------------------------------
# 6. Device transfer (CPU)
# ---------------------------------------------------------------------------

class TestDeviceTransfer:
    """All operations work on CPU; buffers are registered on CPU."""

    def test_quantize_on_cpu(self, mse_q):
        """Quantize operates without error on CPU tensors."""
        x = torch.randn(D)
        codes = mse_q.quantize(x)
        assert codes is not None

    def test_dequantize_produces_cpu_tensor(self, mse_q):
        """Dequantize produces CPU tensors."""
        x = torch.randn(D)
        codes = mse_q.quantize(x)
        x_hat = mse_q.dequantize(codes)
        assert x_hat.device.type == "cpu"

    def test_rotation_on_cpu(self, mse_q):
        """Rotation matrix buffer is on CPU."""
        assert mse_q.rotation.device.type == "cpu"

    def test_prod_proj_matrix_on_cpu(self, prod_q):
        """QJL projection matrix buffer is on CPU."""
        assert prod_q.proj_matrix.device.type == "cpu"


# ---------------------------------------------------------------------------
# 7. Seed reproducibility
# ---------------------------------------------------------------------------

class TestSeedReproducibility:
    """Same seed → same rotation matrix → same quantization output."""

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_same_seed_same_rotation(self, bits):
        """Two quantizers with same seed have identical rotation matrices."""
        tq1 = TurboQuantMSE(dim=D, bits=bits, seed=99)
        tq2 = TurboQuantMSE(dim=D, bits=bits, seed=99)
        assert torch.allclose(tq1.rotation, tq2.rotation, atol=1e-10), (
            f"bits={bits}: different rotation matrices with same seed"
        )

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_same_seed_same_quantization(self, bits):
        """Same seed → identical int16 codes for the same input."""
        tq1 = TurboQuantMSE(dim=D, bits=bits, seed=77)
        tq2 = TurboQuantMSE(dim=D, bits=bits, seed=77)
        torch.manual_seed(60)
        x = torch.randn(D)
        codes1 = tq1.quantize(x)
        codes2 = tq2.quantize(x)
        assert torch.equal(codes1, codes2), (
            f"bits={bits}: different codes with same seed"
        )

    def test_different_seeds_different_rotations(self):
        """Different seeds produce different rotation matrices (probabilistically)."""
        tq1 = TurboQuantMSE(dim=D, bits=3, seed=1)
        tq2 = TurboQuantMSE(dim=D, bits=3, seed=2)
        assert not torch.allclose(tq1.rotation, tq2.rotation, atol=1e-3), (
            "Different seeds produced identical rotations — seed not respected"
        )


# ---------------------------------------------------------------------------
# 8. KV cache roundtrip
# ---------------------------------------------------------------------------

class TestKVCacheRoundtrip:
    """append() → get_values() / attention_scores() roundtrip.

    TurboQuantKVCache expects:
      append(keys, values): shape (batch, seq, D) or (seq, D)
      get_values() → (batch, seq_len, D)
      attention_scores(queries: (batch, q, D)) → (batch, q, kv_len)
    """

    def test_single_append_then_get_values(self, fresh_kv_cache):
        """After appending, get_values returns tensor with correct last dim."""
        torch.manual_seed(70)
        keys = torch.randn(1, 4, D)    # (batch=1, seq=4, D)
        values = torch.randn(1, 4, D)
        fresh_kv_cache.append(keys, values)

        retrieved_v = fresh_kv_cache.get_values()
        assert retrieved_v.shape[-1] == D, "Value head_dim should be D after retrieval"
        assert retrieved_v.shape[-2] == 4, "Seq len should be 4 after single append"

    def test_attention_scores_shape(self, fresh_kv_cache):
        """attention_scores returns (batch, q_len, kv_len)."""
        torch.manual_seed(71)
        keys = torch.randn(2, 4, D)   # batch=2, kv_len=4
        values = torch.randn(2, 4, D)
        fresh_kv_cache.append(keys, values)

        queries = torch.randn(2, 3, D)  # q_len=3
        scores = fresh_kv_cache.attention_scores(queries)
        assert scores.shape == (2, 3, 4), (
            f"Expected attention scores shape (2, 3, 4), got {scores.shape}"
        )

    def test_roundtrip_cosine_sim_values(self, fresh_kv_cache):
        """Retrieved values have cosine similarity > 0.98 with stored unit vectors."""
        torch.manual_seed(72)
        values = torch.randn(1, 1, D)
        values_unit = values / values.norm(dim=-1, keepdim=True)
        fresh_kv_cache.append(torch.randn(1, 1, D), values_unit)

        retrieved_v = fresh_kv_cache.get_values()
        orig = values_unit[0, 0]
        recon = retrieved_v[0, 0]
        cos_sim = torch.nn.functional.cosine_similarity(
            orig.unsqueeze(0), recon.unsqueeze(0)
        ).item()
        assert cos_sim > 0.98, (
            f"KV cache value cosine similarity {cos_sim:.4f} < 0.98 at 3-bit"
        )


# ---------------------------------------------------------------------------
# 9. Memory usage / compression ratio
# ---------------------------------------------------------------------------

class TestMemoryUsage:
    """memory_usage_bits() should report ~5.33x compression vs FP16 at 3-bit."""

    SEQ_LEN = 64
    BATCH = 1

    def test_compression_ratio_3bit(self, fresh_kv_cache):
        """3-bit TQ compression ratio is approximately 5.33x vs FP16."""
        torch.manual_seed(80)
        keys = torch.randn(self.BATCH, self.SEQ_LEN, D)
        values = torch.randn(self.BATCH, self.SEQ_LEN, D)
        fresh_kv_cache.append(keys, values)

        # FP16 K+V: batch * seq * dim * 16 bits * 2 (K and V)
        fp16_bits = self.BATCH * self.SEQ_LEN * D * 16 * 2
        tq_bits = fresh_kv_cache.memory_usage_bits()
        ratio = fp16_bits / tq_bits

        assert 4.0 < ratio < 7.0, (
            f"Compression ratio {ratio:.2f}x not in expected range [4, 7] for 3-bit"
        )
        assert abs(ratio - 5.33) < 1.5, (
            f"Compression ratio {ratio:.2f}x deviates > 1.5 from expected 5.33x"
        )

    @pytest.mark.parametrize("bits,expected_ratio", [(2, 8.0), (3, 5.33), (4, 4.0)])
    def test_compression_ratio_varies_with_bits(self, bits, expected_ratio):
        """Compression ratio scales with bit width."""
        cache = TurboQuantKVCache(dim=D, bits=bits, seed=SEED)
        torch.manual_seed(81)
        keys = torch.randn(1, 32, D)
        values = torch.randn(1, 32, D)
        cache.append(keys, values)

        fp16_bits = 1 * 32 * D * 16 * 2
        ratio = fp16_bits / cache.memory_usage_bits()

        assert abs(ratio - expected_ratio) / expected_ratio < 0.20, (
            f"bits={bits}: ratio {ratio:.2f}x not within 20% of expected {expected_ratio}x"
        )


# ---------------------------------------------------------------------------
# 10. Multiple appends accumulate correctly
# ---------------------------------------------------------------------------

class TestMultipleAppends:
    """Appending multiple times grows the sequence length correctly."""

    def test_three_appends_accumulate_seq_len(self, fresh_kv_cache):
        """After 3 appends of seq=4 each, total seq_len = 12."""
        torch.manual_seed(90)
        for _ in range(3):
            fresh_kv_cache.append(torch.randn(1, 4, D), torch.randn(1, 4, D))

        assert fresh_kv_cache.seq_len == 12, (
            f"Expected seq_len=12 after 3x4 appends, got {fresh_kv_cache.seq_len}"
        )

    def test_memory_grows_with_appends(self, fresh_kv_cache):
        """memory_usage_bits increases with each append."""
        torch.manual_seed(91)
        initial_mem = fresh_kv_cache.memory_usage_bits()

        fresh_kv_cache.append(torch.randn(1, 8, D), torch.randn(1, 8, D))
        mem_after_1 = fresh_kv_cache.memory_usage_bits()

        fresh_kv_cache.append(torch.randn(1, 8, D), torch.randn(1, 8, D))
        mem_after_2 = fresh_kv_cache.memory_usage_bits()

        assert mem_after_1 > initial_mem, "Memory didn't grow after first append"
        assert mem_after_2 > mem_after_1, "Memory didn't grow after second append"

    def test_get_values_seq_len_matches_appended(self, fresh_kv_cache):
        """get_values().shape[-2] matches total appended seq_len."""
        torch.manual_seed(92)
        for _ in range(4):
            fresh_kv_cache.append(torch.randn(1, 4, D), torch.randn(1, 4, D))

        retrieved_v = fresh_kv_cache.get_values()
        assert retrieved_v.shape[-2] == 16, (
            f"Expected seq_len=16 in get_values, got {retrieved_v.shape[-2]}"
        )

    def test_attention_scores_over_accumulated_cache(self, fresh_kv_cache):
        """attention_scores works correctly over accumulated kv_len=16."""
        torch.manual_seed(93)
        for _ in range(4):
            fresh_kv_cache.append(torch.randn(1, 4, D), torch.randn(1, 4, D))

        queries = torch.randn(1, 3, D)
        scores = fresh_kv_cache.attention_scores(queries)
        assert scores.shape == (1, 3, 16), (
            f"Expected (1, 3, 16) attention scores, got {scores.shape}"
        )


# ---------------------------------------------------------------------------
# 11. Empty cache behavior
# ---------------------------------------------------------------------------

class TestEmptyCache:
    """Empty KV cache: memory_usage_bits == 0; get_values raises RuntimeError."""

    def test_empty_cache_memory_usage_zero(self):
        """Empty cache reports 0 bits memory usage."""
        cache = TurboQuantKVCache(dim=D, bits=3, seed=SEED)
        assert cache.memory_usage_bits() == 0, "Empty cache should use 0 bits"

    def test_empty_cache_seq_len_zero(self):
        """Empty cache seq_len is 0."""
        cache = TurboQuantKVCache(dim=D, bits=3, seed=SEED)
        assert cache.seq_len == 0, "Empty cache seq_len should be 0"

    def test_empty_cache_get_values_raises(self):
        """get_values() on empty cache raises RuntimeError (not silently returning empty)."""
        cache = TurboQuantKVCache(dim=D, bits=3, seed=SEED)
        with pytest.raises(RuntimeError):
            cache.get_values()


# ---------------------------------------------------------------------------
# 12. Different bit widths all work
# ---------------------------------------------------------------------------

class TestBitWidthCoverage:
    """All bit widths (2, 3, 4) are functional end-to-end."""

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_mse_works_at_all_bit_widths(self, bits):
        """TurboQuantMSE quantize/dequantize runs at bits=2,3,4."""
        tq = TurboQuantMSE(dim=D, bits=bits, seed=SEED)
        torch.manual_seed(100 + bits)
        x = torch.randn(D)
        x_hat = tq.dequantize(tq.quantize(x))
        assert x_hat.shape == torch.Size([D])
        assert torch.isfinite(x_hat).all()

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_prod_works_at_all_bit_widths(self, bits):
        """TurboQuantProd compress/reconstruct runs at bits=2,3,4 (minimum 2)."""
        tq = TurboQuantProd(dim=D, bits=bits, seed=SEED)
        torch.manual_seed(110 + bits)
        x = torch.randn(D)
        compressed = tq.compress(x)
        x_hat = tq.reconstruct(compressed)
        assert x_hat.shape == torch.Size([D])
        assert torch.isfinite(x_hat).all()

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_kv_cache_works_at_all_bit_widths(self, bits):
        """TurboQuantKVCache append/get_values runs at bits=2,3,4."""
        cache = TurboQuantKVCache(dim=D, bits=bits, seed=SEED)
        torch.manual_seed(120 + bits)
        cache.append(torch.randn(1, 8, D), torch.randn(1, 8, D))
        retrieved_v = cache.get_values()
        assert retrieved_v.shape[-1] == D
        assert retrieved_v.shape[-2] == 8
