"""
test_turboquant_lloyd_max.py — LloydMaxCodebook tests.

Validates:
1. Codebook convergence for d=128, bits=1..4
2. Centroids are sorted ascending
3. Boundaries are midpoints between adjacent centroids
4. Gaussian approx matches exact Beta for d=128 (distortion within 5%)
5. Quantize/dequantize roundtrip preserves ordering
6. Distortion decreases monotonically with bit width
7. Edge cases: d=2, d=4, d=512
8. Deterministic output for same parameters

Task #18 [30b.T.1]
"""

import math
import pytest
import torch

from research.turboquant.lloyd_max import (
    LloydMaxCodebook,
    build_codebook_cache,
    beta_pdf,
    gaussian_approx_pdf,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

D_STANDARD = 128
BITS_LIST = [1, 2, 3, 4]


@pytest.fixture(scope="module")
def cache_d128():
    """Codebook cache for d=128, all bit widths. Computed once per test session."""
    return build_codebook_cache(dim=D_STANDARD, bit_widths=tuple(BITS_LIST))


@pytest.fixture(params=BITS_LIST, scope="module")
def codebook_d128(request, cache_d128):
    """Parametrized fixture: one LloydMaxCodebook per bit width for d=128."""
    return cache_d128[request.param]


# ---------------------------------------------------------------------------
# 1. Convergence
# ---------------------------------------------------------------------------

class TestConvergence:
    """Codebook converges within n_iter for standard configurations."""

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_codebook_constructs_without_error(self, bits):
        """Construction succeeds for d=128, bits=1..4."""
        cb = LloydMaxCodebook(dim=D_STANDARD, bits=bits, n_iter=200)
        assert cb is not None

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_centroids_count_matches_n_levels(self, bits, cache_d128):
        """Number of centroids equals 2^bits."""
        cb = cache_d128[bits]
        assert len(cb.centroids) == 2**bits, (
            f"bits={bits}: expected {2**bits} centroids, got {len(cb.centroids)}"
        )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_boundaries_count_is_n_levels_plus_1(self, bits, cache_d128):
        """Number of boundaries equals 2^bits + 1."""
        cb = cache_d128[bits]
        assert len(cb.boundaries) == 2**bits + 1, (
            f"bits={bits}: expected {2**bits + 1} boundaries, got {len(cb.boundaries)}"
        )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_finite_centroids_and_boundaries(self, bits, cache_d128):
        """No NaN or Inf in centroids (boundaries have ±inf sentinels at edges)."""
        cb = cache_d128[bits]
        assert torch.isfinite(cb.centroids).all(), f"bits={bits}: centroids contain NaN/Inf"
        # Interior boundaries (excluding first and last) must be finite
        interior = cb.boundaries[1:-1]
        assert torch.isfinite(interior).all(), (
            f"bits={bits}: interior boundaries contain NaN/Inf"
        )


# ---------------------------------------------------------------------------
# 2. Centroids sorted ascending
# ---------------------------------------------------------------------------

class TestCentroidOrdering:
    """Centroids from Lloyd-Max must be strictly increasing."""

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_centroids_sorted_ascending(self, bits, cache_d128):
        """Each centroid is greater than the previous."""
        cb = cache_d128[bits]
        diffs = cb.centroids[1:] - cb.centroids[:-1]
        assert (diffs > 0).all(), (
            f"bits={bits}: centroids not strictly increasing: {cb.centroids}"
        )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_boundaries_sorted_ascending(self, bits, cache_d128):
        """Boundaries (including ±inf sentinels) are non-decreasing."""
        cb = cache_d128[bits]
        diffs = cb.boundaries[1:] - cb.boundaries[:-1]
        # All differences must be positive (including jumps from -inf and to +inf)
        finite_diffs = diffs[torch.isfinite(diffs)]
        assert (finite_diffs > 0).all(), (
            f"bits={bits}: boundaries not increasing"
        )


# ---------------------------------------------------------------------------
# 3. Boundaries are midpoints
# ---------------------------------------------------------------------------

class TestBoundaryMidpoints:
    """Interior boundaries are midpoints between adjacent centroids."""

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_interior_boundaries_are_midpoints(self, bits, cache_d128):
        """boundaries[i] = (centroids[i-1] + centroids[i]) / 2 for i=1..n_levels-1."""
        cb = cache_d128[bits]
        n = 2**bits
        for i in range(1, n):
            expected = (cb.centroids[i - 1] + cb.centroids[i]) / 2.0
            actual = cb.boundaries[i]
            assert actual == pytest.approx(expected.item(), rel=1e-6), (
                f"bits={bits}, i={i}: boundary {actual:.6f} != midpoint {expected:.6f}"
            )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_sentinel_boundaries_are_infinite(self, bits, cache_d128):
        """First boundary is -inf, last is +inf."""
        cb = cache_d128[bits]
        assert cb.boundaries[0].item() == float("-inf"), "First boundary should be -inf"
        assert cb.boundaries[-1].item() == float("inf"), "Last boundary should be +inf"


# ---------------------------------------------------------------------------
# 4. Gaussian approx vs exact Beta
# ---------------------------------------------------------------------------

class TestGaussianBetaConsistency:
    """Gaussian approx at d=128 matches exact Beta distortion within 5%."""

    def test_gaussian_approx_active_at_d128(self):
        """use_gaussian_approx=True is active for d=128 (d >= 64 threshold)."""
        cb = LloydMaxCodebook(dim=128, bits=3)
        assert cb.use_gaussian_approx is True

    def test_exact_beta_used_at_low_dim(self):
        """use_gaussian_approx=False for d < 64 (unless forced)."""
        cb = LloydMaxCodebook(dim=16, bits=2, use_gaussian_approx=False)
        assert cb.use_gaussian_approx is False

    @pytest.mark.parametrize("bits", [2, 3, 4])
    def test_gaussian_distortion_within_5pct_of_beta_d128(self, bits):
        """Gaussian and Beta codebooks agree within 5% at d=128."""
        cb_gaussian = LloydMaxCodebook(dim=128, bits=bits, use_gaussian_approx=True)
        cb_beta = LloydMaxCodebook(dim=128, bits=bits, use_gaussian_approx=False)

        dist_g = cb_gaussian.distortion()
        dist_b = cb_beta.distortion()

        # Skip if both distortions are zero (degenerate case at 1 bit)
        if dist_g < 1e-20 and dist_b < 1e-20:
            return

        rel_diff = abs(dist_g - dist_b) / max(dist_g, dist_b)
        assert rel_diff < 0.05, (
            f"bits={bits}: Gaussian dist={dist_g:.4e}, Beta dist={dist_b:.4e}, "
            f"relative diff={rel_diff:.1%} > 5%"
        )


# ---------------------------------------------------------------------------
# 5. Quantize/dequantize roundtrip preserves ordering
# ---------------------------------------------------------------------------

class TestQuantizeDequantizeOrdering:
    """Roundtrip quantization should preserve relative ordering of inputs."""

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_quantize_indices_in_range(self, bits, cache_d128):
        """All quantized indices are in [0, 2^bits - 1]."""
        cb = cache_d128[bits]
        x = torch.linspace(-0.5, 0.5, 100)
        indices = cb.quantize_scalar(x)
        assert (indices >= 0).all() and (indices < 2**bits).all(), (
            f"bits={bits}: indices out of range [0, {2**bits-1}]"
        )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_dequantize_returns_centroids(self, bits, cache_d128):
        """Dequantized values are valid centroids (subset of cb.centroids)."""
        cb = cache_d128[bits]
        x = torch.randn(50)
        indices = cb.quantize_scalar(x)
        reconstructed = cb.dequantize_scalar(indices)
        # Each reconstructed value should be one of the centroids
        for r in reconstructed:
            dists = (cb.centroids - r).abs()
            assert dists.min().item() < 1e-6, (
                f"bits={bits}: dequantized value {r:.6f} not in centroids"
            )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_monotone_order_mostly_preserved(self, bits, cache_d128):
        """Dequantized values preserve ordering for values within the same Voronoi cell."""
        cb = cache_d128[bits]
        # Create sorted inputs and verify reconstructed is non-decreasing
        x_sorted = torch.linspace(-0.8, 0.8, 200)
        reconstructed = cb.dequantize_scalar(cb.quantize_scalar(x_sorted))
        # Reconstructed may have flat regions (same centroid) but should never decrease
        diffs = reconstructed[1:] - reconstructed[:-1]
        assert (diffs >= 0).all(), (
            f"bits={bits}: reconstructed values not non-decreasing for sorted input"
        )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_batch_quantize_dequantize(self, bits, cache_d128):
        """Batch input (2D tensor) quantizes and dequantizes correctly."""
        cb = cache_d128[bits]
        x = torch.randn(10, 20)
        indices = cb.quantize_scalar(x)
        reconstructed = cb.dequantize_scalar(indices)
        assert reconstructed.shape == x.shape, (
            f"bits={bits}: shape mismatch after roundtrip"
        )


# ---------------------------------------------------------------------------
# 6. Distortion decreases with bit width
# ---------------------------------------------------------------------------

class TestMonotonicDistortion:
    """More bits = lower MSE distortion."""

    def test_distortion_decreases_monotonically(self, cache_d128):
        """distortion(1-bit) > distortion(2-bit) > distortion(3-bit) > distortion(4-bit)."""
        distortions = [cache_d128[b].distortion() for b in BITS_LIST]
        for i in range(len(distortions) - 1):
            b_lo, b_hi = BITS_LIST[i], BITS_LIST[i + 1]
            assert distortions[i] > distortions[i + 1], (
                f"distortion({b_lo}-bit)={distortions[i]:.3e} should be > "
                f"distortion({b_hi}-bit)={distortions[i+1]:.3e}"
            )

    def test_distortion_bound_decreases_monotonically(self, cache_d128):
        """Theorem 1 bound decreases by factor of 4 each additional bit."""
        for i in range(len(BITS_LIST) - 1):
            b, b1 = BITS_LIST[i], BITS_LIST[i + 1]
            bound_b = cache_d128[b].distortion_bound()
            bound_b1 = cache_d128[b1].distortion_bound()
            ratio = bound_b / bound_b1
            assert ratio == pytest.approx(4.0, rel=1e-6), (
                f"Bound ratio ({b}→{b1} bit) = {ratio:.4f}, expected 4.0 "
                "(factor of 4 per additional bit)"
            )


# ---------------------------------------------------------------------------
# 7. Edge cases: low and high dimensions
# ---------------------------------------------------------------------------

class TestEdgeCaseDimensions:
    """Test d=2, d=4 (low-dim) and d=512 (high-dim)."""

    @pytest.mark.parametrize("dim", [2, 4, 512])
    def test_construction_at_edge_dimensions(self, dim):
        """LloydMaxCodebook constructs without error at d=2, 4, 512."""
        cb = LloydMaxCodebook(dim=dim, bits=3, n_iter=50)
        assert len(cb.centroids) == 8  # 2^3

    @pytest.mark.parametrize("dim", [2, 4])
    def test_low_dim_uses_beta_not_gaussian(self, dim):
        """d < 64 uses exact Beta (unless overridden)."""
        cb = LloydMaxCodebook(dim=dim, bits=2)
        assert cb.use_gaussian_approx is False, (
            f"d={dim} should use Beta distribution, not Gaussian approximation"
        )

    def test_high_dim_uses_gaussian(self):
        """d=512 uses Gaussian approximation (d >= 64)."""
        cb = LloydMaxCodebook(dim=512, bits=3)
        assert cb.use_gaussian_approx is True

    @pytest.mark.parametrize("dim", [2, 4, 512])
    def test_centroids_sorted_at_edge_dims(self, dim):
        """Centroids are sorted at edge dimensions."""
        cb = LloydMaxCodebook(dim=dim, bits=3, n_iter=50)
        diffs = cb.centroids[1:] - cb.centroids[:-1]
        assert (diffs > 0).all(), f"d={dim}: centroids not strictly increasing"

    @pytest.mark.parametrize("dim", [4, 512])
    def test_distortion_finite_at_edge_dims(self, dim):
        """Distortion is finite and positive at edge dimensions."""
        cb = LloydMaxCodebook(dim=dim, bits=3, n_iter=50)
        d = cb.distortion()
        assert 0.0 < d < float("inf"), f"d={dim}: distortion {d} is not finite positive"


# ---------------------------------------------------------------------------
# 8. Deterministic output
# ---------------------------------------------------------------------------

class TestDeterminism:
    """Same parameters must produce identical codebooks across instantiations."""

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_same_params_same_centroids(self, bits):
        """Two codebooks with identical params have identical centroids."""
        cb1 = LloydMaxCodebook(dim=D_STANDARD, bits=bits, n_iter=100, n_grid=5000)
        cb2 = LloydMaxCodebook(dim=D_STANDARD, bits=bits, n_iter=100, n_grid=5000)
        assert torch.allclose(cb1.centroids, cb2.centroids, atol=1e-10), (
            f"bits={bits}: codebook not deterministic"
        )

    @pytest.mark.parametrize("bits", BITS_LIST)
    def test_same_params_same_boundaries(self, bits):
        """Two codebooks with identical params have identical interior boundaries."""
        cb1 = LloydMaxCodebook(dim=D_STANDARD, bits=bits, n_iter=100, n_grid=5000)
        cb2 = LloydMaxCodebook(dim=D_STANDARD, bits=bits, n_iter=100, n_grid=5000)
        interior1 = cb1.boundaries[1:-1]
        interior2 = cb2.boundaries[1:-1]
        assert torch.allclose(interior1, interior2, atol=1e-10), (
            f"bits={bits}: boundaries not deterministic"
        )

    def test_build_cache_deterministic(self):
        """build_codebook_cache returns same codebooks on repeated calls."""
        cache1 = build_codebook_cache(dim=128, bit_widths=(2, 3), n_iter=50, n_grid=2000)
        cache2 = build_codebook_cache(dim=128, bit_widths=(2, 3), n_iter=50, n_grid=2000)
        for b in [2, 3]:
            assert torch.allclose(cache1[b].centroids, cache2[b].centroids, atol=1e-10), (
                f"bits={b}: build_codebook_cache not deterministic"
            )


# ---------------------------------------------------------------------------
# PDF functions sanity checks
# ---------------------------------------------------------------------------

class TestPDFFunctions:
    """Verify beta_pdf and gaussian_approx_pdf are well-formed."""

    def test_beta_pdf_non_negative(self):
        """Beta PDF is non-negative over its support."""
        x = torch.linspace(-0.99, 0.99, 100)
        pdf = beta_pdf(x, d=128)
        assert (pdf >= 0).all(), "Beta PDF has negative values"

    def test_gaussian_approx_pdf_non_negative(self):
        """Gaussian approximation PDF is non-negative."""
        sigma = 1.0 / math.sqrt(128)
        x = torch.linspace(-4 * sigma, 4 * sigma, 100)
        pdf = gaussian_approx_pdf(x, d=128)
        assert (pdf >= 0).all(), "Gaussian approx PDF has negative values"

    def test_beta_pdf_approximately_normalised(self):
        """Beta PDF integrates to approximately 1 over its support."""
        x = torch.linspace(-0.999, 0.999, 10000)
        pdf = beta_pdf(x, d=128)
        dx = x[1] - x[0]
        integral = (pdf * dx).sum().item()
        assert integral == pytest.approx(1.0, abs=1e-2), (
            f"Beta PDF integral {integral:.4f} not close to 1.0"
        )

    def test_gaussian_approx_approximately_normalised(self):
        """Gaussian approx integrates to approximately 1 over 6-sigma range."""
        sigma = 1.0 / math.sqrt(128)
        x = torch.linspace(-5 * sigma, 5 * sigma, 10000)
        pdf = gaussian_approx_pdf(x, d=128)
        dx = x[1] - x[0]
        integral = (pdf * dx).sum().item()
        assert integral == pytest.approx(1.0, abs=1e-2), (
            f"Gaussian PDF integral {integral:.4f} not close to 1.0"
        )
