# Hekaton Memory Budget & Research Library

> Extracted from `spec.md` for V11 compliance. Updated Sprint 26 (2026-03-26).

---

## Memory Budget (96GB HBM3e)

### Formation D: Precision Swarm (RECOMMENDED — Sprint 26 validated)

10 models, ~87GB, 80% PASS rate, all AWQ-INT4.

| Role | Model | HF Repo | Util | Ctx | Est GB |
|------|-------|---------|------|-----|--------|
| Architect | Phi-4 14B | `stelterlab/phi-4-AWQ` | 0.15 | 8K | ~15 |
| Sapper | Qwen2.5-Coder-14B | `Qwen/Qwen2.5-Coder-14B-Instruct-AWQ` | 0.15 | 8K | ~15 |
| Auditor | DeepSeek-R1-7B | `casperhansen/deepseek-r1-distill-qwen-7b-awq` | 0.08 | 8K | ~8 |
| Sapper_2 | Qwen2.5-Coder-7B | `Qwen/Qwen2.5-Coder-7B-Instruct-AWQ` | 0.08 | 8K | ~8 |
| Auditor_2 | DeepSeek-R1-7B | `casperhansen/deepseek-r1-distill-qwen-7b-awq` | 0.08 | 4K | ~8 |
| Command | Qwen2.5-7B | `Qwen/Qwen2.5-7B-Instruct-AWQ` | 0.08 | 4K | ~8 |
| Research | Qwen2.5-3B | `Qwen/Qwen2.5-3B-Instruct-AWQ` | 0.05 | 4K | ~5 |
| Executor | Qwen2.5-3B | same | 0.05 | 2K | ~5 |
| Reasoner | Qwen2.5-3B | same | 0.05 | 2K | ~5 |
| Worker | Qwen2.5-3B | same | 0.05 | 2K | ~5 |
| **Total** | | | **0.82** | | **~87GB (~11GB headroom)** |

**Deploy:** `HEKATON_FORMATION=precision-swarm bash scripts/gh200-deploy.sh <IP>`
**Config:** `--dtype float16 --quantization awq --enable-prefix-caching --enforce-eager`
**Launch order:** Smallest first. Wait for HTTP 200 on /v1/models before next.

### Formation A: Precision Strike (G11 validated, ~20GB)

| Role | Model | HF Repo | Util | Est GB |
|------|-------|---------|------|--------|
| Architect | Phi-4 14B | `stelterlab/phi-4-AWQ` | 0.15 | ~15 |
| Sapper | Qwen2.5-Coder-7B | `Qwen/Qwen2.5-Coder-7B-Instruct-AWQ` | 0.08 | ~8 |
| Auditor | DeepSeek-R1-7B | `casperhansen/deepseek-r1-distill-qwen-7b-awq` | 0.08 | ~8 |
| **Total** | | | **0.31** | **~20GB (~78GB headroom)** |

### Legacy: Default War Room (Track 1-2, G0-G10)

| Role | Model | HF Repo | Util | Est GB |
|------|-------|---------|------|--------|
| Architect | Llama-3.3-70B | `ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4` | 0.50 | ~49.5 |
| Sapper | Qwen2.5-Coder-32B | `Qwen/Qwen2.5-Coder-32B-Instruct-AWQ` | 0.25 | ~25.4 |
| Auditor | Qwen2.5-Coder-14B | `Qwen/Qwen2.5-Coder-14B-Instruct-AWQ` | 0.14 | ~14.5 |
| Scribe | Gemini 2.5 Flash | API-only | — | 0 |
| **Total** | | | **0.89** | **~89.4GB (~8.4GB headroom)** |

### vLLM Constraints (v0.18.0)

- `--cpu-offload-gb` BROKEN with AWQ-INT4 (causes negative KV cache)
- `--swap-space` REMOVED in v0.18.0
- 3B AWQ models need min 0.05 util (0.03-0.04 causes OOM)
- 7B AWQ models need min 0.08 util (0.06-0.07 fails at 4096 ctx)
- compressed-tensors AWQ (cyankiwi/*) incompatible — use official Qwen AWQ repos

---

## Research Library

Athenaeum library `hekaton-research` (ID: 113). 27 research files + 2 Athenaeum-only ingested (29 total).

```bash
# Programmatic access ONLY (never /chat)
curl -s "http://localhost:8140/api/libraries/113/search?q=QUERY&mode=hybrid&limit=10" \
  | jq '.results[] | {doc: .document_title, text: .text}'
```

### Document Status

| # | Document | Status |
|---|----------|--------|
| 01 | GH200 Architecture | ✓ Ingested |
| 02 | Mamba-2 & SSM Landscape | ARCHIVED |
| 03 | NVLink-C2C Memory Bridges | ✓ Ingested |
| 04 | Graph Serialization | ARCHIVED |
| 05 | Swarm Formations Protocol | ARCHIVED |
| 06 | Quantization Strategies | ✓ Ingested |
| 07 | RE Framework Integration | ✓ Ingested |
| 08 | GPU Bridge Integration | ✓ Ingested |
| 09 | GPU Graph Prior Art | ARCHIVED |
| 10 | vLLM Architecture | ✓ Ingested |
| 11 | ggml Custom Backends | ✓ Ingested |
| 12 | cudarc Rust-CUDA | ✓ Ingested |
| 13 | CUDA Kernel Patterns | ARCHIVED |
| 14 | Arrow IPC & GPU | ✓ Ingested |
| 15 | GH200 Real Benchmarks | ✓ Ingested |
| 16 | Mamba-2 Reference Impl | ARCHIVED |
| 17 | Neo4j GDS at Scale | ARCHIVED |
| 18-19 | Gate Protocol + Spec | ✓ Athenaeum-only |
| 20 | SGLang RadixAttention | ✓ Ingested (G6 deferred) |
| 21 | 6-Tier Agent Memory | ✓ Ingested |
| 22 | Hybrid LLM Routing | ✓ Ingested |
| 23 | Self-Improving Scaffolds | ✓ Ingested |
| 25 | pgvector Agent Memory | ✓ Ingested |
| 26 | Agentic Rubric Verification | ✓ Ingested |
| 30 | GH200-Optimized Inference | ✓ Ingested |
| 31 | GH200 System Tuning | ✓ Ingested |
| 32 | DCGM-Exporter Integration | ✓ Ingested |
| 33 | Small-Model Specialization | ✓ Ingested |
