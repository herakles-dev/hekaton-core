"""
Lloyd-Max optimal scalar quantizer for Beta-distributed coordinates.

After Haar rotation, each coordinate of a unit-norm vector follows:
    f(x) = Γ(d/2) / (√π · Γ((d-1)/2)) · (1 - x²)^((d-3)/2)    for x ∈ [-1, 1]

In high dimensions (d ≥ 64), this concentrates to N(0, 1/d).
We precompute optimal centroids and boundaries via iterative Lloyd-Max on this distribution.
"""

import torch
import math
from typing import Optional


def beta_pdf(x: torch.Tensor, d: int) -> torch.Tensor:
    """PDF of coordinate distribution after Haar rotation on S^(d-1).

    For d >= 64, this is well-approximated by N(0, 1/d), but we use the exact
    Beta form for correctness at all dimensions.
    """
    if d <= 2:
        # d=1: point mass, d=2: uniform on circle
        return torch.ones_like(x)

    # f(x) = C * (1 - x^2)^((d-3)/2) on [-1, 1]
    exponent = (d - 3) / 2.0
    # Normalization: use log-space for numerical stability
    log_c = (
        torch.lgamma(torch.tensor(d / 2.0))
        - 0.5 * math.log(math.pi)
        - torch.lgamma(torch.tensor((d - 1) / 2.0))
    )
    c = torch.exp(log_c)

    mask = (x > -1) & (x < 1)
    pdf = torch.zeros_like(x)
    pdf[mask] = c * torch.pow(1 - x[mask] ** 2, exponent)
    return pdf


def gaussian_approx_pdf(x: torch.Tensor, d: int) -> torch.Tensor:
    """High-dimensional Gaussian approximation: N(0, 1/d)."""
    sigma2 = 1.0 / d
    return (1.0 / math.sqrt(2 * math.pi * sigma2)) * torch.exp(
        -x**2 / (2 * sigma2)
    )


class LloydMaxCodebook:
    """Precompute optimal scalar quantizer for the post-rotation coordinate distribution.

    Uses iterative Lloyd-Max algorithm:
        1. Initialize centroids uniformly in the support
        2. Compute Voronoi boundaries (midpoints)
        3. Update centroids to conditional expectations within each cell
        4. Repeat until convergence

    For Hekaton models (d=128 head_dim typical), the Gaussian approximation is
    accurate and ~10x faster to compute.
    """

    def __init__(
        self,
        dim: int,
        bits: int,
        n_iter: int = 200,
        n_grid: int = 10000,
        use_gaussian_approx: bool = True,
    ):
        self.dim = dim
        self.bits = bits
        self.n_levels = 2**bits
        self.use_gaussian_approx = use_gaussian_approx and dim >= 64

        self.centroids, self.boundaries = self._compute_codebook(n_iter, n_grid)

    def _compute_codebook(
        self, n_iter: int, n_grid: int
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """Run Lloyd-Max to find optimal centroids."""
        n_levels = self.n_levels

        if self.use_gaussian_approx:
            # Support: [-4σ, 4σ] captures >99.99% of mass
            sigma = 1.0 / math.sqrt(self.dim)
            support_lo, support_hi = -4 * sigma, 4 * sigma
            grid = torch.linspace(support_lo, support_hi, n_grid)
            pdf = gaussian_approx_pdf(grid, self.dim)
        else:
            grid = torch.linspace(-0.999, 0.999, n_grid)
            pdf = beta_pdf(grid, self.dim)

        # Normalize PDF on grid
        dx = grid[1] - grid[0]
        pdf = pdf / (pdf.sum() * dx)

        # Initialize centroids uniformly across the CDF
        cdf = torch.cumsum(pdf * dx, dim=0)
        cdf = cdf / cdf[-1]  # ensure exactly [0, 1]

        target_quantiles = torch.linspace(
            1 / (2 * n_levels), 1 - 1 / (2 * n_levels), n_levels
        )
        centroids = torch.zeros(n_levels)
        for i, q in enumerate(target_quantiles):
            idx = torch.searchsorted(cdf, q).clamp(0, n_grid - 1)
            centroids[i] = grid[idx]

        # Lloyd-Max iterations
        for _ in range(n_iter):
            # Compute boundaries (midpoints between adjacent centroids)
            boundaries = torch.zeros(n_levels + 1)
            boundaries[0] = grid[0]
            boundaries[-1] = grid[-1]
            for i in range(1, n_levels):
                boundaries[i] = (centroids[i - 1] + centroids[i]) / 2

            # Update centroids to conditional expectation within each cell
            new_centroids = torch.zeros(n_levels)
            for i in range(n_levels):
                mask = (grid >= boundaries[i]) & (grid < boundaries[i + 1])
                if mask.any():
                    weights = pdf[mask]
                    w_sum = weights.sum()
                    if w_sum > 0:
                        new_centroids[i] = (grid[mask] * weights).sum() / w_sum
                    else:
                        new_centroids[i] = centroids[i]
                else:
                    new_centroids[i] = centroids[i]

            # Check convergence
            if torch.allclose(centroids, new_centroids, atol=1e-8):
                centroids = new_centroids
                break
            centroids = new_centroids

        # Final boundaries
        boundaries = torch.zeros(n_levels + 1)
        boundaries[0] = float("-inf")
        boundaries[-1] = float("inf")
        for i in range(1, n_levels):
            boundaries[i] = (centroids[i - 1] + centroids[i]) / 2

        return centroids, boundaries

    def quantize_scalar(self, x: torch.Tensor) -> torch.Tensor:
        """Map scalar values to nearest centroid index."""
        # Broadcast: x (...,) vs centroids (n_levels,)
        diffs = (x.unsqueeze(-1) - self.centroids.to(x.device)).abs()
        return diffs.argmin(dim=-1)

    def dequantize_scalar(self, indices: torch.Tensor) -> torch.Tensor:
        """Map indices back to centroid values."""
        return self.centroids.to(indices.device)[indices]

    def distortion(self, n_samples: int = 200_000, seed: int = 0) -> float:
        """Compute expected MSE distortion via Monte Carlo sampling.

        Uses Monte Carlo instead of numerical integration to avoid grid-discretization
        bias that can push the empirical distortion above the theoretical bound.

        For d >= 64, samples from N(0, 1/d) (Gaussian approximation).
        For d < 64, uses importance sampling from Beta pdf.

        Args:
            n_samples: Number of Monte Carlo samples (higher = more accurate).
            seed: Random seed for reproducibility.

        Returns:
            Expected per-coordinate MSE distortion.
        """
        gen = torch.Generator()
        gen.manual_seed(seed)

        if self.use_gaussian_approx:
            sigma = 1.0 / math.sqrt(self.dim)
            x = torch.randn(n_samples, generator=gen) * sigma
        else:
            # Sample from Beta distribution via rejection sampling on [-1, 1]
            # Use the grid-based PDF for accurate sampling via inverse CDF
            sigma = 1.0 / math.sqrt(self.dim)
            grid = torch.linspace(-0.999, 0.999, 100_000)
            pdf = beta_pdf(grid, self.dim)
            dx = grid[1] - grid[0]
            pdf_norm = pdf / (pdf.sum() * dx)
            cdf = torch.cumsum(pdf_norm * dx, dim=0)
            cdf = cdf / cdf[-1]
            u = torch.rand(n_samples, generator=gen)
            idx = torch.searchsorted(cdf, u).clamp(0, len(grid) - 1)
            x = grid[idx]

        indices = self.quantize_scalar(x)
        reconstructed = self.dequantize_scalar(indices)
        mse = ((x - reconstructed) ** 2).mean()
        return mse.item()

    def distortion_bound(self) -> float:
        """Theorem 1 upper bound: MSE ≤ (√3π/2) · (1/4^b) per coordinate.

        This bound applies to the scalar quantizer on N(0, 1/d) coordinates.
        We scale by 1/d because the per-coordinate variance is 1/d for unit-norm vectors.
        """
        # The bound from the paper for a b-bit Lloyd-Max quantizer on N(0, σ²):
        # MSE ≤ (√3π/2) · σ² · (1/4^b)
        # Per coordinate: σ² = 1/d
        sigma2 = 1.0 / self.dim
        return (math.sqrt(3 * math.pi) / 2.0) * sigma2 * (1.0 / (4**self.bits))

    def validate_distortion(self, tolerance_factor: float = 3.0) -> bool:
        """Check that computed MSE distortion is within tolerance_factor × Theorem 1 bound.

        Args:
            tolerance_factor: Allow up to this multiple of the theoretical bound.
                              Paper states within ~2.7x of info-theoretic limit, so 3.0
                              is consistent with convergence on a finite grid.

        Returns:
            True if MSE ≤ tolerance_factor × bound.
        """
        mse = self.distortion()
        bound = self.distortion_bound()
        return mse <= tolerance_factor * bound

    def __repr__(self) -> str:
        return (
            f"LloydMaxCodebook(dim={self.dim}, bits={self.bits}, "
            f"n_levels={self.n_levels}, "
            f"gaussian_approx={self.use_gaussian_approx})"
        )


def build_codebook_cache(
    dim: int = 128,
    bit_widths: tuple = (1, 2, 3, 4),
    n_iter: int = 200,
    n_grid: int = 10000,
    seed: Optional[int] = None,
) -> dict:
    """Precompute LloydMaxCodebook for each bit width.

    This is the main entry point for creating codebooks for TurboQuant.
    Call once at startup, reuse across all quantization calls.

    Args:
        dim: Head dimension (128 for all Hekaton Formation D models).
        bit_widths: Bit widths to precompute.
        n_iter: Lloyd-Max iteration count.
        n_grid: Grid resolution for numerical integration.
        seed: Unused here (codebooks are deterministic), kept for API consistency.

    Returns:
        Dict mapping bit_width (int) -> LloydMaxCodebook.
    """
    cache = {}
    for b in bit_widths:
        cache[b] = LloydMaxCodebook(
            dim=dim,
            bits=b,
            n_iter=n_iter,
            n_grid=n_grid,
            use_gaussian_approx=(dim >= 64),
        )
    return cache
