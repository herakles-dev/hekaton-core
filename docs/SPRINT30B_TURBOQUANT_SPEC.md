# Sprint 30b: TurboQuant KV Cache Compression

> **Goal:** Integrate TurboQuant (ICLR 2026) into Hekaton's inference pipeline and benchmark
> whether 3-bit KV cache compression maintains debate quality while freeing ~7GB HBM3e.
> **Approach:** Research-first — benchmark exhaustively, then decide strategic direction.
> **Budget:** CPU-only development, GH200 time shares Sprint 30 budget (~$10 of ~$44 remaining).
> **Base implementation:** [0xSero/turboquant](https://github.com/0xSero/turboquant) (vLLM native, Triton kernels, 35 tests).

---

## Paper Reference

**TurboQuant: Online Vector Quantization with Near-optimal Distortion Rate**
Authors: Zandieh, Daliri, Hadian, Mirrokni (Google) — ICLR 2026
Paper: https://openreview.net/forum?id=tO3ASKZlok | ArXiv: https://arxiv.org/html/2504.19874v1

### Algorithm Summary

Two-stage pipeline for data-oblivious online vector quantization:

1. **Stage 1 (MSE):** Apply random Haar rotation (orthogonal matrix via QR of Gaussian).
   After rotation, each coordinate follows Beta((d-1)/2, (d-1)/2) ≈ N(0, 1/d) for large d.
   Apply precomputed Lloyd-Max scalar quantizer per coordinate. Uses (b-1) bits.

2. **Stage 2 (QJL):** Compute residual r = x - x̂_mse. Project with random Gaussian matrix S.
   Store sign(S·r) as 1-bit QJL correction. This eliminates the inner-product bias introduced
   by MSE-only quantization.

**Key properties:**
- Unbiased inner products: E[⟨y, x̃⟩] = ⟨y, x⟩
- MSE distortion ≤ (√3π/2) · (1/4^b), within ~2.7x of information-theoretic limit
- No offline training required — data-oblivious, works on any distribution
- Tested on Qwen2-7B-Instruct: 3-bit KV cache with virtually zero accuracy loss

---

## VRAM Impact Analysis (Formation D)

### Current State (FP16 KV Cache)

| Agent | Model | KV Heads | Layers | Context | KV Cache |
|-------|-------|----------|--------|---------|----------|
| architect | Phi-4 14B AWQ | 10 (GQA) | 40 | 16K | ~3.2GB |
| sapper | Qwen2.5-Coder-14B AWQ | 8 (GQA) | 48 | 16K | ~3.0GB |
| auditor | DeepSeek-R1-7B AWQ | 4 (GQA) | 28 | 8K | ~0.45GB |
| sapper_2 | Qwen2.5-Coder-7B AWQ | 4 | 28 | 16K | ~0.9GB |
| auditor_2 | DeepSeek-R1-7B AWQ | 4 | 28 | 4K | ~0.22GB |
| command | Qwen2.5-7B AWQ | 4 | 28 | 8K | ~0.45GB |
| 4x 3B workers | Qwen2.5-3B AWQ | 2 | 36 | 4-8K | ~0.71GB |
| **TOTAL** | | | | | **~8.93GB** |

### Projected (TurboQuant 3-bit, 5.33x compression)

| Scenario | KV After | VRAM Freed | Unlocks |
|----------|----------|------------|---------|
| Same context | 1.7GB | 7.2GB | Model upgrades, more agents |
| 2x context | 3.4GB | 5.5GB | Better debate quality + headroom |
| 1.5x ctx + sapper_2 14B | ~2.5GB + 4GB weights | 1.0GB | Balanced improvement |

**Strategic direction deferred until benchmark data confirms quality preservation.**

---

## Module Structure

```
research/turboquant/
  __init__.py              # Package entry + version
  lloyd_max.py             # Lloyd-Max optimal scalar quantizer for Beta distribution
  core.py                  # TurboQuantMSE + TurboQuantProd + TurboQuantKVCache
  vllm_hook.py             # Monkey-patch vLLM attention backend for TQ compression
  memory_accounting.py     # Formation-aware VRAM planner with TQ projections
  benchmark.py             # Quality + performance benchmark harness

config/
  formations/precision-swarm-tq.yaml   # Formation D variant with TQ-compressed KV

scripts/
  turboquant-bench.sh      # CLI runner for benchmark suite

tests/
  test_turboquant_lloyd_max.py     # Codebook computation, convergence, distortion bounds
  test_turboquant_core.py          # MSE quantizer, Prod quantizer, KV cache wrapper
  test_turboquant_vllm_hook.py     # vLLM monkey-patch, layer hooking, hybrid decode
  test_turboquant_memory.py        # VRAM accounting, formation planning
  test_turboquant_benchmark.py     # Benchmark harness validation
  test_turboquant_integration.py   # End-to-end: quantize → attention → quality check
  test_turboquant_paper.py         # Theorem validation (distortion bounds match paper)
  test_turboquant_models.py        # Model-specific: Qwen2.5 dims, Phi-4 dims, DeepSeek dims

docs/
  35-turboquant-integration.md     # Research note (Hekaton research series)
```

---

## Phases

### Phase 1: Core Algorithm (CPU, local)

Implement the two-stage TurboQuant pipeline adapted for Hekaton model dimensions.

**Key dimensions to support:**
- head_dim=128 (Qwen2.5, Phi-4, DeepSeek-R1)
- num_kv_heads: 2 (3B), 4 (7B), 8 (14B), 10 (Phi-4 14B)
- Bit widths: 2, 3, 3.5, 4

**Gate criteria:**
- Lloyd-Max codebook converges for all target dimensions
- MSE distortion matches paper bounds (within 3x of 1/4^b)
- Inner product estimator is unbiased (mean error < 1e-6 over 10K samples)
- Cosine similarity > 0.99 at 3-bit for head_dim=128

### Phase 2: vLLM Integration (local mock)

Hook TurboQuant into the vLLM attention pipeline. Adapted from 0xSero/turboquant's
monkey-patching approach but tailored for our multi-model, multi-port setup.

**Key design decisions:**
- Per-model enable/disable (some models may not benefit)
- Per-layer enable/disable (full-attention only, not linear/Mamba)
- Formation YAML `turboquant:` section for configuration
- Backward-compatible: `turboquant: {enabled: false}` is the default

**Gate criteria:**
- Mock vLLM attention produces identical output with TQ disabled
- TQ-enabled mock produces output with cosine similarity > 0.995
- Memory accounting correctly predicts VRAM per model
- No regression in existing 1612 tests

### Phase 3: GH200 Benchmark (merges with Sprint 30)

Run TurboQuant on real GH200 hardware with Formation D models.

**Experiments:**
1. **Quality A/B:** Same mission, FP16 KV vs TQ-3bit KV — compare PASS rate
2. **Context scaling:** 8K → 16K → 32K with TQ — measure debate quality vs context length
3. **VRAM profiling:** Measure actual KV cache reduction per model
4. **Latency:** Quantize/dequantize overhead per decode step

**Gate criteria:**
- PASS rate delta < 5% (TQ vs FP16) on 5 standard missions
- VRAM savings within 10% of theoretical projection
- Quantize overhead < 5% of total decode latency
- No OOM with 2x context windows on Formation D

---

## Agents

| Role | Agent | Owns | Tasks |
|------|-------|------|-------|
| Core algorithm | hekaton-hpc | `research/turboquant/{core,lloyd_max,memory_accounting}.py` | #7-#12 |
| Formation + deploy | hekaton-swarm | `config/formations/`, `scripts/`, `research/turboquant/benchmark.py` | #13-#17 |
| Testing | testing-engineer | `tests/test_turboquant_*.py` | #18-#23 |
| Orchestrator | team-lead | `docs/`, spec, integration review, vllm_hook.py | #24-#26 |

---

## Risk Assessment

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| TQ degrades code generation quality | Medium | High | Cosine similarity gate > 0.99; A/B on 5 missions |
| vLLM monkey-patch breaks inference | Medium | Medium | Mock-first development; feature flag per model |
| VRAM projections don't match reality | Low | Medium | Conservative accounting; 10% safety margin |
| Triton kernels incompatible with GH200 | Low | High | Fall back to PyTorch reference; benchmark both |
| TQ overhead negates context win | Low | Medium | Latency benchmarks before commitment |

---

## Success Criteria

1. **Core algorithm validated:** Distortion bounds match ICLR 2026 paper within 3x
2. **Integration tested:** vLLM mock passes with TQ enabled, cosine sim > 0.995
3. **Benchmarked:** 5-mission A/B on GH200, PASS rate delta quantified
4. **VRAM measured:** Actual vs projected savings documented
5. **Decision framework:** Data to choose between context scaling, model upgrades, or both

---

## Dependencies

- **Sprint 30:** GH200 access, Formation D/E deployment
- **0xSero/turboquant:** Reference implementation (MIT license, vendored)
- **vLLM 0.18.0+:** Existing Docker image, no changes required
- **PyTorch 2.5+:** Already in requirements.txt

## Timeline

| Phase | Duration | Blocking |
|-------|----------|----------|
| Phase 1: Core | 1-2 sessions | None — CPU only |
| Phase 2: vLLM hooks | 1 session | Phase 1 core.py |
| Phase 3: GH200 bench | 1 session ($10) | Phase 2 + Sprint 30 GH200 slot |
| Decision | After Phase 3 | Phase 3 data |
