# TurboQuant: Online Vector Quantization for Hekaton KV Cache Compression
#
# Based on: "TurboQuant: Online Vector Quantization with Near-optimal Distortion Rate"
# Authors: Zandieh, Daliri, Hadian, Mirrokni (Google) — ICLR 2026
# Paper: https://openreview.net/forum?id=tO3ASKZlok
#
# Two-stage pipeline:
#   Stage 1 (MSE): Random Haar rotation → per-coord Lloyd-Max quantization
#   Stage 2 (QJL): 1-bit Quantized Johnson-Lindenstrauss on residuals → unbiased inner products
#
# Hekaton integration target: vLLM KV cache on GH200 (96GB HBM3e)
# Expected savings: ~5.3x compression at 3-bit, freeing ~7GB in Formation D

from .core import TurboQuantMSE, TurboQuantProd, TurboQuantKVCache
from .lloyd_max import LloydMaxCodebook
from .vllm_hook import TurboQuantVLLMHook
from .memory_accounting import FormationMemoryPlanner

__version__ = "0.1.0"
__all__ = [
    "TurboQuantMSE",
    "TurboQuantProd",
    "TurboQuantKVCache",
    "LloydMaxCodebook",
    "TurboQuantVLLMHook",
    "FormationMemoryPlanner",
]
