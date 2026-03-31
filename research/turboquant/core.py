"""
TurboQuant two-stage KV cache quantizer.

Stage 1 — TurboQuantMSE:
    Random Haar rotation (orthogonal matrix via QR of Gaussian) then per-coordinate
    Lloyd-Max quantization. Minimizes MSE reconstruction error.

Stage 2 — TurboQuantProd:
    Uses (bits-1)-bit MSE quantizer + 1-bit QJL on residuals.
    Produces unbiased inner product estimates. Required for attention scoring
    (keys), where inner products matter more than raw reconstruction.

    API mirrors TurboQuantMSE (quantize/dequantize/rotation) for compatibility.

TurboQuantKVCache:
    Wrapper that applies TurboQuantProd for keys and TurboQuantMSE for values,
    mirroring the different requirements of the two tensors in attention.

    Constructor: TurboQuantKVCache(head_dim, num_kv_heads, bits, seed)
    Data shape convention: (num_kv_heads, seq_len, head_dim) throughout.
    get_values() returns (keys, values) tuple.
    Empty cache returns (empty_tensor, empty_tensor) from get_values().

Reference:
    "TurboQuant: Online Vector Quantization with Near-optimal Distortion Rate"
    Zandieh, Daliri, Hadian, Mirrokni — ICLR 2026
    https://openreview.net/forum?id=tO3ASKZlok

CPU-only implementation. No CUDA or Triton required for development and testing.
All random matrices registered as nn.Module buffers for device transfer.
"""

import math
from typing import Optional

import torch
import torch.nn as nn

from .lloyd_max import LloydMaxCodebook, build_codebook_cache


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _random_orthogonal_matrix(dim: int, seed: Optional[int] = None) -> torch.Tensor:
    """Generate a random orthogonal (Haar-distributed) matrix via QR decomposition.

    Args:
        dim: Matrix dimension.
        seed: Optional random seed for reproducibility.

    Returns:
        Orthogonal matrix of shape (dim, dim).
    """
    gen = torch.Generator()
    if seed is not None:
        gen.manual_seed(seed)
    G = torch.randn(dim, dim, generator=gen)
    Q, R = torch.linalg.qr(G)
    # Make the distribution Haar-uniform by fixing sign via diagonal of R
    signs = torch.sign(torch.diag(R))
    Q = Q * signs.unsqueeze(0)
    return Q


def _random_gaussian_matrix(
    rows: int, cols: int, seed: Optional[int] = None
) -> torch.Tensor:
    """Generate a random Gaussian projection matrix with i.i.d. N(0,1) entries.

    NOT normalized — the QJL correction formula (√(π/2)/m) assumes raw N(0,1)
    entries. Normalizing by 1/√m would make the correction term √m too weak,
    since sign(S@r) is scale-invariant but S@y is not.

    Args:
        rows: Number of rows (projection dimension m).
        cols: Number of columns (input dimension d).
        seed: Optional random seed.

    Returns:
        Tensor of shape (rows, cols) with i.i.d. N(0,1) entries.
    """
    gen = torch.Generator()
    if seed is not None:
        gen.manual_seed(seed)
    S = torch.randn(rows, cols, generator=gen)
    return S


# ---------------------------------------------------------------------------
# Stage 1: TurboQuantMSE
# ---------------------------------------------------------------------------


class TurboQuantMSE(nn.Module):
    """Stage 1 TurboQuant quantizer: MSE-optimal using random Haar rotation + Lloyd-Max.

    After rotation, each coordinate follows Beta((d-1)/2, (d-1)/2) ≈ N(0, 1/d),
    enabling a precomputed scalar quantizer to achieve near-optimal distortion.

    Args:
        dim: Head dimension (128 for all Hekaton Formation D models).
        bits: Quantization bit width (1, 2, 3, or 4).
        seed: Random seed for the rotation matrix.
        n_iter: Lloyd-Max iteration count.
        n_grid: Grid resolution for codebook computation.
    """

    def __init__(
        self,
        dim: int = 128,
        bits: int = 3,
        seed: Optional[int] = 42,
        n_iter: int = 200,
        n_grid: int = 10000,
    ):
        super().__init__()
        self.dim = dim
        self.bits = bits
        self.seed = seed

        # Precompute Lloyd-Max codebook
        self.codebook = LloydMaxCodebook(
            dim=dim,
            bits=bits,
            n_iter=n_iter,
            n_grid=n_grid,
            use_gaussian_approx=(dim >= 64),
        )

        # Random orthogonal rotation matrix — registered as buffer for device transfer
        R = _random_orthogonal_matrix(dim, seed=seed)
        self.register_buffer("rotation", R)

    def _rotate(self, x: torch.Tensor) -> torch.Tensor:
        """Apply random rotation: x @ R^T  (batch-safe).

        Args:
            x: Input tensor of shape (..., dim).

        Returns:
            Rotated tensor of shape (..., dim).
        """
        return x @ self.rotation.T

    def _unrotate(self, x_rot: torch.Tensor) -> torch.Tensor:
        """Invert rotation: x_rot @ R.

        Args:
            x_rot: Rotated tensor of shape (..., dim).

        Returns:
            Original-space tensor of shape (..., dim).
        """
        return x_rot @ self.rotation

    def quantize(self, x: torch.Tensor) -> torch.Tensor:
        """Quantize vectors to codebook indices.

        Args:
            x: Input tensor of shape (batch, seq_len, dim), (seq_len, dim), or (dim,).

        Returns:
            Integer index tensor of same leading shape, last dim = dim.
            dtype: torch.int16 (supports up to 65535 levels, well above 4-bit=16).
        """
        x_rot = self._rotate(x.float())
        indices = self.codebook.quantize_scalar(x_rot)
        return indices.to(torch.int16)

    def dequantize(self, indices: torch.Tensor) -> torch.Tensor:
        """Reconstruct vectors from codebook indices.

        Args:
            indices: Integer tensor of shape (..., dim).

        Returns:
            Reconstructed tensor of shape (..., dim), float32.
        """
        x_rot_hat = self.codebook.dequantize_scalar(indices.long())
        return self._unrotate(x_rot_hat)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Quantize-dequantize round-trip (for testing / validation).

        Args:
            x: Input tensor of shape (..., dim).

        Returns:
            Reconstructed tensor of shape (..., dim).
        """
        return self.dequantize(self.quantize(x))

    def distortion(self) -> float:
        """Per-coordinate MSE distortion of the underlying codebook."""
        return self.codebook.distortion()

    def validate_distortion(self, tolerance_factor: float = 3.0) -> bool:
        """Check MSE distortion against Theorem 1 bound."""
        return self.codebook.validate_distortion(tolerance_factor)

    def memory_usage_bits(self, seq_len: int, batch_size: int = 1) -> int:
        """Compute storage bits for a quantized KV sequence.

        Args:
            seq_len: Number of tokens.
            batch_size: Batch size (or num_kv_heads).

        Returns:
            Total bits required.
        """
        return batch_size * seq_len * self.dim * self.bits


# ---------------------------------------------------------------------------
# Stage 2: TurboQuantProd
# ---------------------------------------------------------------------------


class TurboQuantProd(nn.Module):
    """Stage 2 TurboQuant quantizer: unbiased inner-product estimator.

    Combines:
    - (bits-1)-bit MSE quantization of the rotated vector
    - 1-bit Quantized Johnson-Lindenstrauss (QJL) on the residual

    This corrects the inner-product bias that plain MSE quantization introduces.
    Inner product estimate:

        <y, x̃> = <y, x̂_mse> + ||r||₂ · √(π/2) / m · <S@y, qjl_signs>

    where:
        r = x - x̂_mse  (residual)
        S ∈ ℝ^(m×d)  (random Gaussian projection, m = proj_dim)
        qjl_signs = sign(S @ r)  (1-bit quantization of residual)
        m = number of projection rows

    API compatibility:
        - .rotation: exposes MSE quantizer's rotation matrix
        - .quantize() / .dequantize(): MSE encode/decode (same as TurboQuantMSE)
        - .qjl_encode(x): returns sign(S @ (x - x̂_mse)) for a single vector
        - .compress(x): full compression returning dict of codes
        - .inner_product(query, compressed_key): unbiased inner product estimate

    Args:
        dim: Head dimension.
        bits: Total bit budget (bits-1 for MSE + 1 for QJL, requires bits >= 2).
        seed: Random seed.
        n_iter: Lloyd-Max iteration count.
        n_grid: Grid resolution for codebook.
        proj_dim: Projection dimension m for QJL (default = dim).
    """

    def __init__(
        self,
        dim: int = 128,
        bits: int = 3,
        seed: Optional[int] = 42,
        n_iter: int = 200,
        n_grid: int = 10000,
        proj_dim: Optional[int] = None,
    ):
        super().__init__()
        self.dim = dim
        self.bits = bits
        self.seed = seed
        self.proj_dim = proj_dim if proj_dim is not None else dim

        if bits < 2:
            raise ValueError(
                f"TurboQuantProd requires bits >= 2 (uses bits-1 for MSE + 1 for QJL). "
                f"Got bits={bits}."
            )

        # Stage 1: (bits-1)-bit MSE quantizer
        self.mse_quantizer = TurboQuantMSE(
            dim=dim,
            bits=bits - 1,
            seed=seed,
            n_iter=n_iter,
            n_grid=n_grid,
        )

        # QJL projection matrix S ∈ ℝ^(proj_dim × dim)
        # Seed offset ensures S != rotation matrix
        S = _random_gaussian_matrix(
            self.proj_dim, dim, seed=seed + 1 if seed is not None else None
        )
        self.register_buffer("proj_matrix", S)

    @property
    def rotation(self) -> torch.Tensor:
        """Expose MSE quantizer's rotation matrix for compatibility with tests."""
        return self.mse_quantizer.rotation

    def quantize(self, x: torch.Tensor) -> torch.Tensor:
        """Quantize via MSE path (same API as TurboQuantMSE.quantize).

        Returns codebook indices (int16) of shape matching x's leading dims + dim.
        """
        return self.mse_quantizer.quantize(x)

    def dequantize(self, indices: torch.Tensor) -> torch.Tensor:
        """Dequantize via MSE path (same API as TurboQuantMSE.dequantize)."""
        return self.mse_quantizer.dequantize(indices)

    def qjl_encode(self, x: torch.Tensor) -> torch.Tensor:
        """1-bit QJL encoding of the residual after MSE quantization.

        Computes sign(S @ r) where r = x - dequantize(quantize(x)).

        Args:
            x: 1D input vector of shape (dim,) or (..., dim).

        Returns:
            QJL signs tensor of shape (..., proj_dim) with values in {-1, +1}.
        """
        x_f = x.float()
        # MSE reconstruct
        codes = self.mse_quantizer.quantize(x_f)
        x_hat = self.mse_quantizer.dequantize(codes)
        residual = x_f - x_hat

        # Project residual: (..., dim) @ proj_matrix.T -> (..., proj_dim)
        projected = residual @ self.proj_matrix.T
        signs = torch.sign(projected).to(torch.int8)
        # Replace zeros (rare but possible for near-zero projections)
        signs[signs == 0] = 1
        return signs

    def compress(self, x: torch.Tensor) -> dict:
        """Full TurboQuantProd compression.

        Args:
            x: Input tensor of shape (..., dim).

        Returns:
            Dict with keys:
                mse_indices: int16 tensor (..., dim) — MSE quantization indices
                qjl_signs: int8 tensor (..., proj_dim) — 1-bit residual signs (+1/-1)
                residual_norms: float32 tensor (...,) — ||r||₂ per vector
        """
        x_f = x.float()

        # Stage 1: MSE quantize
        mse_indices = self.mse_quantizer.quantize(x_f)
        x_hat_mse = self.mse_quantizer.dequantize(mse_indices)

        # Residual
        residual = x_f - x_hat_mse  # (..., dim)

        # QJL: sign(S @ r) for each vector
        projected = residual @ self.proj_matrix.T  # (..., proj_dim)
        qjl_signs = torch.sign(projected).to(torch.int8)
        qjl_signs[qjl_signs == 0] = 1

        # Residual L2 norms
        residual_norms = torch.linalg.norm(residual.float(), dim=-1)

        return {
            "mse_indices": mse_indices,
            "qjl_signs": qjl_signs,
            "residual_norms": residual_norms,
        }

    def reconstruct(self, compressed: dict) -> torch.Tensor:
        """Reconstruct vectors from compressed representation (MSE path only)."""
        return self.mse_quantizer.dequantize(compressed["mse_indices"])

    def inner_product(
        self, query: torch.Tensor, compressed_key: dict
    ) -> torch.Tensor:
        """Compute unbiased inner product estimate between a query and compressed key.

        Formula:
            <y, x̃> = <y, x̂_mse> + ||r|| · √(π/2) / m · <S@y, qjl_signs>

        Args:
            query: Query tensor of shape (..., dim).
            compressed_key: Dict from compress() for the key vector.

        Returns:
            Inner product estimate of shape (...,).
        """
        y = query.float()

        # MSE component: <y, x̂_mse>
        x_hat_mse = self.mse_quantizer.dequantize(compressed_key["mse_indices"])
        ip_mse = (y * x_hat_mse).sum(dim=-1)  # (...,)

        # QJL correction: ||r|| · √(π/2)/m · <S@y, sign>
        m = float(self.proj_dim)
        Sy = y @ self.proj_matrix.T  # (..., proj_dim)
        qjl_signs = compressed_key["qjl_signs"].float()  # (..., proj_dim)
        qjl_dot = (Sy * qjl_signs).sum(dim=-1)  # (...,)

        residual_norms = compressed_key["residual_norms"].float()  # (...,)
        correction = residual_norms * math.sqrt(math.pi / 2.0) / m * qjl_dot

        return ip_mse + correction

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Round-trip: compress then reconstruct (MSE path only)."""
        return self.reconstruct(self.compress(x))

    def memory_usage_bits(self, seq_len: int, batch_size: int = 1) -> int:
        """Total storage bits for a quantized KV sequence.

        Breakdown:
            MSE indices: (bits-1) bits per coordinate × dim × seq_len
            QJL signs: 1 bit × proj_dim × seq_len
            Residual norms: 16 bits (fp16) × seq_len (one scalar per vector)
        """
        mse_bits = batch_size * seq_len * self.dim * (self.bits - 1)
        qjl_bits = batch_size * seq_len * self.proj_dim * 1
        norm_bits = batch_size * seq_len * 16  # one fp16 norm per token
        return mse_bits + qjl_bits + norm_bits


# ---------------------------------------------------------------------------
# TurboQuantKVCache
# ---------------------------------------------------------------------------


class TurboQuantKVCache(nn.Module):
    """TurboQuant-compressed KV cache for a single attention layer.

    Strategy:
        Keys: TurboQuantProd — attention scoring needs unbiased inner products.
        Values: TurboQuantMSE — value aggregation needs accurate reconstruction.

    Constructor accepts either `dim=` (simple usage) or `head_dim=` (explicit).
    The `num_kv_heads` argument is accepted for API compatibility but the actual
    memory accounting uses the shape of appended tensors.

    Data shape convention: (..., seq_len, dim) — the leading dimension(s) can be
    batch or num_kv_heads depending on usage.

    get_values() returns a single VALUE tensor of shape matching appended data.
    Empty cache raises RuntimeError from get_values().

    Args:
        dim: Head dimension. Alias: head_dim (either is accepted).
        num_kv_heads: Number of KV heads (accepted for API compatibility,
                      does not affect memory accounting — data shape is used).
        bits: Bit width for quantization (default 3).
        seed: Random seed for rotation/projection matrices.
        proj_dim: QJL projection dimension (default = dim).
    """

    def __init__(
        self,
        dim: Optional[int] = None,
        num_kv_heads: int = 1,
        bits: int = 3,
        seed: Optional[int] = 42,
        proj_dim: Optional[int] = None,
        head_dim: Optional[int] = None,  # alias for dim
    ):
        super().__init__()
        # Resolve dim from either `dim=` or `head_dim=` kwarg
        resolved_dim = dim if dim is not None else head_dim
        if resolved_dim is None:
            resolved_dim = 128  # default for all Formation D models
        self.head_dim = resolved_dim  # canonical name
        self.num_kv_heads = num_kv_heads
        self.bits = bits

        # Key quantizer: TurboQuantProd for inner-product fidelity
        self.key_quantizer = TurboQuantProd(
            dim=resolved_dim,
            bits=bits,
            seed=seed,
            proj_dim=proj_dim,
        )

        # Value quantizer: TurboQuantMSE for reconstruction fidelity
        self.val_quantizer = TurboQuantMSE(
            dim=resolved_dim,
            bits=bits,
            seed=seed + 100 if seed is not None else None,
        )

        # Cache storage: lists of per-chunk compressed representations.
        # Tensors have shape (leading_dims..., chunk_len, ...) where leading_dims
        # can be batch, num_kv_heads, etc. — we preserve whatever was appended.
        self._key_cache: list[dict] = []
        self._val_cache: list[torch.Tensor] = []  # MSE indices
        self._seq_len: int = 0
        self._leading_shape: Optional[tuple] = None  # shape before seq_len dim

    def reset(self):
        """Clear the cache (call at start of each sequence)."""
        self._key_cache = []
        self._val_cache = []
        self._seq_len = 0
        self._leading_shape = None

    def append(self, keys: torch.Tensor, values: torch.Tensor):
        """Compress and store new K/V pairs.

        Args:
            keys: New key vectors. Shape: (..., new_tokens, head_dim).
                  Leading dims (batch, num_heads, etc.) are preserved transparently.
            values: New value vectors, same shape as keys.
        """
        # Ensure at least 3D: (..., seq_len, head_dim)
        if keys.ndim == 2:
            keys = keys.unsqueeze(0)
            values = values.unsqueeze(0)

        # Track leading shape (everything except seq_len and head_dim)
        leading = keys.shape[:-2]
        if self._leading_shape is None:
            self._leading_shape = leading
        # seq_len is dim index -2
        new_seq = keys.shape[-2]

        # Compress keys with TurboQuantProd
        compressed_keys = self.key_quantizer.compress(keys)
        # Compress values with TurboQuantMSE
        val_indices = self.val_quantizer.quantize(values)

        self._key_cache.append(compressed_keys)
        self._val_cache.append(val_indices)
        self._seq_len += new_seq

    def _cat_key_cache(self) -> dict:
        """Concatenate all stored key chunks along the seq_len dimension (-2)."""
        if len(self._key_cache) == 0:
            raise RuntimeError("KV cache is empty. Call append() first.")
        if len(self._key_cache) == 1:
            return self._key_cache[0]

        # Tensors have shape (..., chunk_len, ...) — cat on dim=-2 for seq dim
        return {
            "mse_indices": torch.cat(
                [c["mse_indices"] for c in self._key_cache], dim=-2
            ),
            "qjl_signs": torch.cat(
                [c["qjl_signs"] for c in self._key_cache], dim=-2
            ),
            "residual_norms": torch.cat(
                [c["residual_norms"] for c in self._key_cache], dim=-1
            ),
        }

    def attention_scores(
        self, queries: torch.Tensor, scale: Optional[float] = None
    ) -> torch.Tensor:
        """Compute scaled dot-product attention scores using compressed keys.

        Args:
            queries: Query tensor of shape (..., num_queries, head_dim).
                     Must match leading shape of appended keys.
            scale: Attention scale factor (default: 1/sqrt(head_dim)).

        Returns:
            Attention logits of shape (..., num_queries, kv_seq_len).
        """
        if scale is None:
            scale = 1.0 / math.sqrt(self.head_dim)

        compressed_keys = self._cat_key_cache()
        seq_len_q = queries.shape[-2]
        leading_shape = queries.shape[:-2]
        seq_len_k = self._seq_len

        logits = torch.zeros(*leading_shape, seq_len_q, seq_len_k, device=queries.device)

        for q_idx in range(seq_len_q):
            query_slice = queries[..., q_idx : q_idx + 1, :]  # (..., 1, head_dim)
            # inner_product broadcasts query (..., 1, dim) against keys (..., seq_k, dim)
            # and returns (..., seq_k) via sum(-1) on the last dim
            ip = self.key_quantizer.inner_product(query_slice, compressed_keys)
            logits[..., q_idx, :] = ip

        return logits * scale

    def get_values(self) -> torch.Tensor:
        """Retrieve reconstructed value tensor.

        Returns:
            Values of shape (..., seq_len, head_dim) matching the shape of appended data.

        Raises:
            RuntimeError: If the cache is empty.
        """
        if self._seq_len == 0:
            raise RuntimeError(
                "KV cache is empty. Call append() before get_values()."
            )

        all_val_indices = torch.cat(self._val_cache, dim=-2)
        return self.val_quantizer.dequantize(all_val_indices)

    def memory_usage_bits(self) -> int:
        """Total storage bits for current cache contents.

        Computed from actual data shape (leading_dims × seq_len).
        """
        if self._seq_len == 0:
            return 0

        # Determine effective batch size from leading shape
        leading = self._leading_shape or ()
        leading_count = 1
        for s in leading:
            leading_count *= s

        key_bits = self.key_quantizer.memory_usage_bits(self._seq_len, leading_count)
        val_bits = self.val_quantizer.memory_usage_bits(self._seq_len, leading_count)
        return key_bits + val_bits

    def memory_usage_gb(self) -> float:
        """Convenience: memory in gigabytes."""
        return self.memory_usage_bits() / (8 * 1024**3)

    def fp16_equivalent_bits(self) -> int:
        """Storage if this cache were stored in FP16 (for comparison).

        Uses actual appended data shape.
        """
        leading = self._leading_shape or ()
        leading_count = 1
        for s in leading:
            leading_count *= s
        return 2 * leading_count * self._seq_len * self.head_dim * 16

    def compression_ratio(self) -> float:
        """Actual compression ratio vs FP16."""
        fp16 = self.fp16_equivalent_bits()
        if fp16 == 0:
            return 0.0
        return fp16 / self.memory_usage_bits()

    @property
    def seq_len(self) -> int:
        """Current number of cached tokens."""
        return self._seq_len

    def __repr__(self) -> str:
        return (
            f"TurboQuantKVCache(head_dim={self.head_dim}, "
            f"num_kv_heads={self.num_kv_heads}, bits={self.bits}, "
            f"seq_len={self._seq_len})"
        )
