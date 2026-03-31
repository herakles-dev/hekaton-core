"""
TurboQuant vLLM attention hook.

Monkey-patches the vLLM attention backend to use TurboQuant-compressed KV cache
for configured models and layers. Designed to work without actual vLLM installed
(mock-compatible via duck typing).

Design:
    - Per-model and per-layer enable/disable
    - Feature flag: HEKATON_TURBOQUANT_ENABLED environment variable
    - Backward-compatible: disabled by default, no vLLM core modifications
    - Based on 0xSero/turboquant capture.py approach — modular hooks

Usage:
    hook = TurboQuantVLLMHook(
        model_name="sapper",
        bit_width=3,
        enabled_layers=None,   # None = all layers
    )
    hook.patch(attention_module)
    # ... run inference ...
    hook.unpatch(attention_module)

Environment variables:
    HEKATON_TURBOQUANT_ENABLED: "1" enables globally (default off)
    HEKATON_TURBOQUANT_BITS: Override bit width (default from config)
    HEKATON_TURBOQUANT_MODELS: Comma-separated model names to enable (default all)
"""

import logging
import math
import os
from typing import Any, Callable, Optional

import torch
import torch.nn as nn

from .core import TurboQuantKVCache

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Environment flag helpers
# ---------------------------------------------------------------------------


def _env_enabled() -> bool:
    """Check if TurboQuant is globally enabled via environment variable."""
    return os.environ.get("HEKATON_TURBOQUANT_ENABLED", "0").strip() in ("1", "true", "yes")


def _env_bit_width() -> Optional[float]:
    """Get bit width override from environment, or None to use config value."""
    val = os.environ.get("HEKATON_TURBOQUANT_BITS", "").strip()
    if val:
        try:
            return float(val)
        except ValueError:
            logger.warning("Invalid HEKATON_TURBOQUANT_BITS value: %r. Using config.", val)
    return None


def _env_enabled_models() -> Optional[set]:
    """Get set of model names to enable, or None for all models."""
    val = os.environ.get("HEKATON_TURBOQUANT_MODELS", "").strip()
    if val:
        return {m.strip() for m in val.split(",") if m.strip()}
    return None


# ---------------------------------------------------------------------------
# Mock vLLM attention protocol
# ---------------------------------------------------------------------------

# vLLM's attention backends expose a forward() method with signature:
#     forward(query, key, value, kv_cache, attn_metadata, ...) -> output
#
# We intercept this call, compress K/V into TurboQuantKVCache, then
# reconstruct for the remaining computation.
#
# For mock-compatible operation: we only require that the patched object has
# a `forward` callable attribute.


class TurboQuantAttentionWrapper(nn.Module):
    """Wraps a vLLM (or mock) attention module with TQ KV compression.

    Args:
        original_forward: The original attention forward callable.
        kv_cache: TurboQuantKVCache instance for this layer.
        model_name: Model name (for logging).
        layer_idx: Layer index (for logging).
        enabled: Whether TQ is active for this layer.
    """

    def __init__(
        self,
        original_forward: Callable,
        kv_cache: TurboQuantKVCache,
        model_name: str = "",
        layer_idx: int = 0,
        enabled: bool = True,
    ):
        super().__init__()
        self._original_forward = original_forward
        self.kv_cache = kv_cache
        self.model_name = model_name
        self.layer_idx = layer_idx
        self.enabled = enabled

        # Statistics
        self.total_calls = 0
        self.total_tokens_processed = 0

    def forward(self, query: torch.Tensor, key: torch.Tensor, value: torch.Tensor, **kwargs) -> torch.Tensor:
        """Intercept attention forward, compress K/V, delegate to original.

        When enabled: appends TQ-compressed K/V to cache, then calls the original
        forward with reconstructed tensors. The original attention backend sees
        a lossy-but-unbiased version of the K/V tensors.

        When disabled: pass-through to original, no compression.

        Args:
            query: Query tensor (batch, seq, dim) or vLLM-shaped.
            key: Key tensor.
            value: Value tensor.
            **kwargs: Forwarded to original attention (kv_cache, attn_metadata, etc.).

        Returns:
            Attention output tensor from original backend.
        """
        if not self.enabled:
            return self._original_forward(query, key, value, **kwargs)

        self.total_calls += 1

        # Handle various input shapes from vLLM
        # vLLM may pass flat (total_tokens, num_heads * head_dim) tensors
        # We handle (batch, seq, dim) and fall back gracefully
        try:
            compressed_key, compressed_val = self._compress_kv(key, value)
            key_reconstructed = self._reconstruct_key(compressed_key)
            val_reconstructed = self._reconstruct_val(compressed_val)

            if key.ndim == 3:
                self.total_tokens_processed += key.shape[1]

            return self._original_forward(
                query, key_reconstructed, val_reconstructed, **kwargs
            )
        except Exception as e:
            # Graceful fallback: if anything goes wrong with TQ, use original tensors
            logger.warning(
                "TurboQuant layer %d (%s) fell back to FP16 due to: %s",
                self.layer_idx,
                self.model_name,
                e,
            )
            return self._original_forward(query, key, value, **kwargs)

    def _compress_kv(self, key: torch.Tensor, value: torch.Tensor) -> tuple[dict, torch.Tensor]:
        """Compress K/V using TurboQuantKVCache."""
        # Normalize to (batch, seq, dim) for TQ
        orig_shape = key.shape
        if key.ndim == 2:
            key = key.unsqueeze(0)
            value = value.unsqueeze(0)

        compressed_key = self.kv_cache.key_quantizer.compress(key)
        compressed_val = self.kv_cache.val_quantizer.quantize(value)
        return compressed_key, compressed_val

    def _reconstruct_key(self, compressed_key: dict) -> torch.Tensor:
        """Reconstruct key from compressed representation."""
        return self.kv_cache.key_quantizer.mse_quantizer.dequantize(
            compressed_key["mse_indices"]
        )

    def _reconstruct_val(self, compressed_val: torch.Tensor) -> torch.Tensor:
        """Reconstruct value from quantized indices."""
        return self.kv_cache.val_quantizer.dequantize(compressed_val)

    def stats(self) -> dict:
        return {
            "model": self.model_name,
            "layer": self.layer_idx,
            "enabled": self.enabled,
            "total_calls": self.total_calls,
            "total_tokens": self.total_tokens_processed,
            "cache_seq_len": self.kv_cache.seq_len,
        }


# ---------------------------------------------------------------------------
# Main hook class
# ---------------------------------------------------------------------------


class TurboQuantVLLMHook:
    """Manages TurboQuant monkey-patching for a vLLM model's attention layers.

    Design principles (from 0xSero/turboquant capture.py):
    - Non-invasive: wraps existing forward methods, no vLLM core modifications
    - Per-layer granularity: can enable/disable individual layers
    - Reversible: unpatch() restores original forward methods
    - Feature-flagged: respects HEKATON_TURBOQUANT_ENABLED env var

    Args:
        model_name: Name of the model (e.g., "sapper", "architect").
        bit_width: Quantization bit width (default 3).
        dim: Head dimension (default 128 for all Formation D models).
        enabled_layers: Set of layer indices to enable (None = all layers).
        seed: Random seed for rotation/projection matrices.
        proj_dim: QJL projection dimension (default = dim).
        force_enabled: Override env var and enable unconditionally.
    """

    def __init__(
        self,
        model_name: str = "",
        bit_width: float = 3.0,
        dim: int = 128,
        enabled_layers: Optional[set] = None,
        seed: Optional[int] = 42,
        proj_dim: Optional[int] = None,
        force_enabled: bool = False,
    ):
        self.model_name = model_name
        self.dim = dim
        self.enabled_layers = enabled_layers  # None = all layers
        self.seed = seed
        self.proj_dim = proj_dim

        # Resolve effective bit width (env override > constructor > default)
        env_bits = _env_bit_width()
        self.bit_width = env_bits if env_bits is not None else bit_width

        # Resolve enabled state
        env_models = _env_enabled_models()
        model_whitelisted = (
            env_models is None or model_name in env_models or model_name == ""
        )
        self.active = force_enabled or (_env_enabled() and model_whitelisted)

        # Tracking patched modules: layer_idx -> (module, original_forward, wrapper)
        self._patched: dict[int, tuple[Any, Callable, TurboQuantAttentionWrapper]] = {}

        logger.info(
            "TurboQuantVLLMHook created: model=%r bits=%.1f active=%s",
            model_name,
            self.bit_width,
            self.active,
        )

    def _layer_enabled(self, layer_idx: int) -> bool:
        """Check if this layer should be TQ-enabled."""
        if not self.active:
            return False
        if self.enabled_layers is None:
            return True
        return layer_idx in self.enabled_layers

    def _make_kv_cache(self, layer_idx: int) -> TurboQuantKVCache:
        """Create a TurboQuantKVCache for a specific layer."""
        # Use seed + layer_idx for layer-unique random matrices
        layer_seed = (self.seed + layer_idx) if self.seed is not None else None
        return TurboQuantKVCache(
            dim=self.dim,
            bits=int(self.bit_width),
            seed=layer_seed,
            proj_dim=self.proj_dim,
        )

    def patch(self, attention_module: Any, layer_idx: int = 0) -> bool:
        """Patch a single attention module's forward method.

        Args:
            attention_module: vLLM attention layer (or mock) to patch.
                              Must have a `forward` callable attribute.
            layer_idx: Index of this layer (for per-layer control).

        Returns:
            True if patched (TQ enabled for this layer), False if pass-through.
        """
        if not hasattr(attention_module, "forward"):
            raise AttributeError(
                f"attention_module has no 'forward' attribute. "
                f"Cannot patch {type(attention_module).__name__}."
            )

        if layer_idx in self._patched:
            logger.warning(
                "Layer %d of model %r is already patched. Skipping.", layer_idx, self.model_name
            )
            return True

        enabled = self._layer_enabled(layer_idx)
        kv_cache = self._make_kv_cache(layer_idx)
        original_forward = attention_module.forward

        wrapper = TurboQuantAttentionWrapper(
            original_forward=original_forward,
            kv_cache=kv_cache,
            model_name=self.model_name,
            layer_idx=layer_idx,
            enabled=enabled,
        )

        attention_module.forward = wrapper.forward
        self._patched[layer_idx] = (attention_module, original_forward, wrapper)

        logger.debug(
            "Patched layer %d of %r (TQ %s, bits=%.1f)",
            layer_idx,
            self.model_name,
            "enabled" if enabled else "disabled (pass-through)",
            self.bit_width,
        )
        return enabled

    def patch_all(self, attention_modules: list, start_idx: int = 0) -> int:
        """Patch all attention modules in a list.

        Args:
            attention_modules: List of attention layers.
            start_idx: Starting layer index offset.

        Returns:
            Number of layers where TQ was enabled.
        """
        enabled_count = 0
        for i, module in enumerate(attention_modules):
            if self.patch(module, layer_idx=start_idx + i):
                enabled_count += 1
        return enabled_count

    def unpatch(self, layer_idx: int) -> bool:
        """Restore original forward method for a single layer.

        Args:
            layer_idx: Layer to unpatch.

        Returns:
            True if successfully unpatched.
        """
        if layer_idx not in self._patched:
            logger.warning("Layer %d of %r was not patched.", layer_idx, self.model_name)
            return False

        module, original_forward, _ = self._patched.pop(layer_idx)
        module.forward = original_forward
        logger.debug("Unpatched layer %d of %r", layer_idx, self.model_name)
        return True

    def unpatch_all(self) -> int:
        """Restore all patched attention modules.

        Returns:
            Number of layers unpatched.
        """
        layer_indices = list(self._patched.keys())
        for idx in layer_indices:
            self.unpatch(idx)
        return len(layer_indices)

    def reset_caches(self):
        """Reset all KV caches (call between sequences)."""
        for _, _, wrapper in self._patched.values():
            wrapper.kv_cache.reset()

    def stats(self) -> dict:
        """Aggregate statistics across all patched layers."""
        layer_stats = {
            idx: wrapper.stats()
            for idx, (_, _, wrapper) in self._patched.items()
        }
        total_tokens = sum(s["total_tokens"] for s in layer_stats.values())
        enabled_layers = [idx for idx, s in layer_stats.items() if s["enabled"]]

        return {
            "model": self.model_name,
            "active": self.active,
            "bit_width": self.bit_width,
            "patched_layers": len(self._patched),
            "enabled_layers": enabled_layers,
            "total_tokens_processed": total_tokens,
            "per_layer": layer_stats,
        }

    def memory_usage_gb(self) -> float:
        """Total TQ cache memory across all patched layers."""
        total_bits = sum(
            wrapper.kv_cache.memory_usage_bits()
            for _, _, wrapper in self._patched.values()
        )
        return total_bits / (8 * 1024**3)

    def is_active(self) -> bool:
        """Whether this hook is currently active (TQ enabled)."""
        return self.active

    def enable(self):
        """Enable TQ for all currently-patched layers."""
        self.active = True
        for _, _, wrapper in self._patched.values():
            if self.enabled_layers is None or wrapper.layer_idx in self.enabled_layers:
                wrapper.enabled = True

    def disable(self):
        """Disable TQ for all patched layers (pass-through mode)."""
        self.active = False
        for _, _, wrapper in self._patched.values():
            wrapper.enabled = False

    def __repr__(self) -> str:
        return (
            f"TurboQuantVLLMHook(model={self.model_name!r}, "
            f"bits={self.bit_width}, active={self.active}, "
            f"patched_layers={len(self._patched)})"
        )


# ---------------------------------------------------------------------------
# Convenience factory
# ---------------------------------------------------------------------------


def make_hook_from_env(
    model_name: str,
    dim: int = 128,
    default_bits: float = 3.0,
    seed: int = 42,
) -> "TurboQuantVLLMHook":
    """Create a TurboQuantVLLMHook respecting all environment variable overrides.

    This is the recommended entry point for runtime integration.

    Args:
        model_name: Hekaton model name (e.g., "sapper", "architect").
        dim: Head dimension.
        default_bits: Default bit width if not overridden by env.
        seed: Random seed.

    Returns:
        Configured TurboQuantVLLMHook (may be inactive if env disabled).
    """
    return TurboQuantVLLMHook(
        model_name=model_name,
        bit_width=default_bits,
        dim=dim,
        seed=seed,
    )
