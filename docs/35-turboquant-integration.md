# 35. TurboQuant KV Cache Compression for Hekaton

> Research note for Sprint 30b. Part of the Hekaton research series.

## Paper

**TurboQuant: Online Vector Quantization with Near-optimal Distortion Rate**
Zandieh, Daliri, Hadian, Mirrokni (Google) — ICLR 2026 (Poster)
- OpenReview: https://openreview.net/forum?id=tO3ASKZlok
- ArXiv: https://arxiv.org/html/2504.19874v1

## Why This Matters for Hekaton

Hekaton runs 10 LLMs simultaneously on a single GH200 (96GB HBM3e). Formation D uses ~87GB,
leaving only 9GB headroom. **KV cache is the binding constraint** — it determines maximum
context length and limits how many models we can serve concurrently.

Current KV cache at FP16 across Formation D: **~8.93GB**.
TurboQuant at 3-bit: **~1.7GB** (5.33x compression).
**Freed: ~7.2GB** — enough to double context windows, upgrade model sizes, or both.

## Algorithm Overview

TurboQuant is a two-stage, data-oblivious online vector quantizer. "Data-oblivious" means it
requires no offline calibration on the specific data distribution — it works by exploiting a
mathematical property of random rotations.

### Stage 1: MSE-Optimal Quantization

1. **Haar rotation.** Multiply input vector x ∈ ℝ^d by a random orthogonal matrix Π (generated
   once via QR decomposition of a Gaussian matrix). After rotation, each coordinate independently
   follows Beta((d-1)/2, (d-1)/2), which for d ≥ 64 concentrates to N(0, 1/d).

2. **Lloyd-Max quantization.** Because the post-rotation distribution is known analytically,
   we can precompute optimal scalar quantizers (centroids + boundaries) via the classic Lloyd-Max
   algorithm. Each coordinate is independently snapped to its nearest centroid. Uses (b-1) bits.

3. **Inverse rotation.** Multiply quantized vector back by Π^T to return to original space.

**Distortion bound (Theorem 1):** D_mse ≤ (√3π/2) · (1/4^b), within ~2.7x of the
information-theoretic lower bound 1/4^b for any b-bit quantizer.

### Stage 2: QJL Bias Correction

MSE-optimal quantization introduces a multiplicative bias in inner products (e.g., 2/π at 1-bit).
For attention mechanisms, inner product accuracy is critical — biased dot products shift the
softmax distribution.

1. **Residual.** r = x - x̂_mse (what the MSE quantizer missed).
2. **Random projection.** Project residual with random Gaussian matrix S: z = S · r.
3. **Sign quantization.** Store only sign(z) — 1 bit per dimension.
4. **Norm storage.** Store ||r||₂ (16 bits, amortized).

The estimator ⟨y, x̃⟩ = ⟨y, x̂_mse⟩ + ||r|| · √(π/2)/m · ⟨S@y, sign(S@r)⟩ is **unbiased**:
E[⟨y, x̃⟩] = ⟨y, x⟩.

Total storage: (b-1) · d bits (MSE) + d bits (QJL signs) + 16 bits (norm) ≈ b bits per dimension.

## Why 0xSero/turboquant as Base Implementation

We evaluated three options:

| Implementation | Pros | Cons |
|----------------|------|------|
| **0xSero/turboquant** | vLLM monkey-patching, Triton kernels, tested on Qwen2.5, 35 tests | Newer, less battle-tested |
| tonbistudio/turboquant-pytorch | Clean reference, from-scratch | No vLLM integration |
| Custom from paper | Deepest understanding | Most work, no ecosystem benefit |

**Decision: 0xSero/turboquant.** Rationale:
- Already has modular vLLM attention hooks (capture.py pattern) — matches our multi-model setup
- Triton kernels for fused decode-phase attention scoring — critical for GH200 performance
- Tested on Qwen2.5 family — our primary model family
- 35 tests passing, including paper theorem validation
- MIT license

We adapt the integration pattern (monkey-patching, per-layer hooks) but implement the core
algorithm ourselves for full understanding and customization to Hekaton's dimensions.

## Why Lloyd-Max Over Uniform Grid

A uniform quantizer (evenly spaced centroids) is simpler but suboptimal for the concentrated
Beta/Gaussian distribution of rotated coordinates. Lloyd-Max centroids cluster where the PDF
has mass, reducing MSE significantly:

| Bits | Uniform MSE | Lloyd-Max MSE | Improvement |
|------|-------------|---------------|-------------|
| 1 | ~0.50 | ~0.36 | 28% |
| 2 | ~0.17 | ~0.117 | 31% |
| 3 | ~0.05 | ~0.03 | 40% |

At 3-bit (our target), Lloyd-Max saves 40% distortion over uniform — this directly translates
to higher attention fidelity.

## Why QJL for Bias Correction

Alternative bias correction approaches:
- **Lattice quantizers**: Better theoretical bounds but O(d²) encode complexity
- **Dithered quantizers**: Simpler but higher variance
- **QJL (Johnson-Lindenstrauss)**: O(d) encode, provably unbiased, 1-bit overhead

QJL is the optimal choice for our use case:
- O(d) complexity critical for per-token online quantization
- Unbiasedness essential for softmax attention (biased scores shift the distribution)
- 1-bit overhead acceptable within our 3-bit budget

## VRAM Impact on Formation D

| Agent | Model | Context | FP16 KV | TQ 3-bit | Savings |
|-------|-------|---------|---------|----------|---------|
| architect | Phi-4 14B | 16K | 3.2GB | 0.6GB | 2.6GB |
| sapper | Qwen2.5-Coder-14B | 16K | 3.0GB | 0.56GB | 2.44GB |
| auditor | DeepSeek-R1-7B | 8K | 0.45GB | 0.08GB | 0.37GB |
| sapper_2 | Qwen2.5-Coder-7B | 16K | 0.9GB | 0.17GB | 0.73GB |
| auditor_2 | DeepSeek-R1-7B | 4K | 0.22GB | 0.04GB | 0.18GB |
| command | Qwen2.5-7B | 8K | 0.45GB | 0.08GB | 0.37GB |
| 4x 3B workers | Qwen2.5-3B | 4-8K | 0.71GB | 0.13GB | 0.58GB |
| **Total** | | | **8.93GB** | **1.66GB** | **7.27GB** |

## Strategic Options (Deferred Until Benchmark)

| Option | Uses | Risk | Payoff |
|--------|------|------|--------|
| Double context (8K→16K, 16K→32K) | ~5.5GB freed | Low | Debate quality breakthrough |
| Upgrade sapper_2 7B→14B | ~4GB weights + ~2GB savings | Medium | Stronger secondary lane |
| Add 11th model (dedicated reviewer) | ~4GB weights | Medium | Independent quality gate |
| Increase batch size | ~3GB freed | Low | Higher throughput |

**No commitment until Phase 3 benchmarks confirm quality preservation.**

## Community Ecosystem (March 2026)

- **vLLM feature request**: [vllm-project/vllm#38171](https://github.com/vllm-project/vllm/issues/38171) — PR #38280 in review
- **llama.cpp discussion**: [ggml-org/llama.cpp#20969](https://github.com/ggml-org/llama.cpp/discussions/20969)
- **RotorQuant**: Clifford algebra alternative claiming 10-19x faster than TurboQuant (scrya-com/rotorquant) — worth watching
- **Google blog**: https://research.google/blog/turboquant-redefining-ai-efficiency-with-extreme-compression/

## Benchmark Methodology

Sprint 30b validates with A/B experiments on GH200:

1. **Quality A/B**: Same 5 missions, FP16 KV vs TQ-3bit KV. Compare PASS rate.
2. **Context scaling**: 8K → 16K → 32K with TQ. Measure debate convergence rate.
3. **VRAM profiling**: nvidia-smi + DCGM exporter, actual vs projected.
4. **Latency**: Quantize/dequantize overhead as % of total decode step.

Gate criteria:
- PASS rate delta < 5% (TQ vs FP16)
- VRAM savings within 10% of projection
- Quantize overhead < 5% of decode latency
- No OOM at 2x context on Formation D

## References

1. Zandieh et al. "TurboQuant: Online Vector Quantization with Near-optimal Distortion Rate" (ICLR 2026)
2. 0xSero/turboquant — vLLM integration with Triton kernels
3. tonbistudio/turboquant-pytorch — Clean PyTorch reference
4. Research note 06: quantization-strategies.md (prior Hekaton quantization work)
5. Research note 30: gh200-optimized-inference.md (GH200 inference architecture)
