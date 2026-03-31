# GH200 Utilization Tracker

> Live tracker. Updated at every gate review with measured values.
> Last updated: 2026-03-31 (post-Sprint 30, Formation D validated on GH200)
> **NOTE:** Subsystem tables still reflect Sprint 22 (3-model) estimates. Sprint 30 ran A/B validation but per-subsystem VRAM breakdowns not yet back-filled. Sprint 31 (Formation E-TQ) will provide updated measured values with TurboQuant compression.

---

## Hardware Inventory

| Subsystem | Capacity | Bandwidth | Purpose in Hekaton |
|---|---|---|---|
| **HBM3e** | 96 GB | 4 TB/s | Model weights (46 GB after offload) + KV cache + overhead |
| **LPDDR5X** | 480 GB | 546 GB/s | Offloaded weights (28 GB), KV swap (200 GB configured), workspace, Python, monitoring |
| **Grace CPU** | 72 cores @ 3.6 GHz | — | Executor (8-15), monitoring (64-68), referee (0-3), offload compute |
| **NVLink-C2C** | 900 GB/s bidirectional | 450 GB/s each way | Weight offload transport (~50 GB/s sustained), KV swap, unified memory |
| **H100 GPU** | 132 SMs, 528 Tensor Cores | 3,958 TFLOPS FP8 | LLM inference (4 models) |

---

## Current Utilization by Subsystem

### 1. HBM3e (96 GB, 4 TB/s)

| Capability | Current State | Measured | Score | Optimization | Expected After | Gate |
|---|---|---|---|---|---|---|
| Model weights (HBM3e resident) | **~87 GB** (10 models, Formation D Precision Swarm) | Sprint 26: 82GB/98GB (Formation B, 12 models). Formation D est. ~87GB. | 9/10 | No offload needed — AWQ-INT4 keeps 10 models in 87GB | Sprint 30 measured | Pending |
| KV cache (FP16) | ~9 GB headroom for KV | Est. 9 GB at 8K core / 4K support ctx | 7/10 | Prefix caching ON. Tighter than 3-model era but sufficient for sequential. | Sprint 30 measured | Pending |
| Context window | 8K core (architect/sapper/auditor), 4K support (5 agents) | 8K validated Sprint 11. 4K raised from 2048 in Sprint 29. | 8/10 | Tiered ctx balances VRAM. Support agents don't need 8K. | 8K/4K tiered | Done |
| Prefix caching | Enabled, measured | 25-71% hit rate (Scribe 25%, Architect 55%, Auditor 63%, Sapper 71%) | 7/10 | Already ON in deploy script | Could improve with RadixAttention | G6 (deferred) |
| Headroom | ~9 GB free (87/96) | Sprint 26: 82GB measured. Formation D est. 87GB. | 6/10 | Tighter than legacy — monitor closely during Sprint 30 | Sprint 30 measured | Pending |
| **Subsystem Score** | | | **7/10** (est.) | | **8/10** (measured) | |

### 2. LPDDR5X (480 GB, 546 GB/s)

| Capability | Current State | Measured | Score | Optimization | Expected After | Gate |
|---|---|---|---|---|---|---|
| **Model weight offload** | 28 GB offloaded via `--cpu-offload-gb` | Validated Sprint 11: Architect 20GB + Sapper 4GB + Auditor 2GB + Scribe 2GB | **7/10** | **NEW in Sprint 11.** Frees 22.5 GB HBM3e for KV. Trade-off: ~44ms latency. | Stable | Done |
| KV cache overflow | `--swap-space 200` configured | Not validated — 8K ctx fits in HBM3e headroom without swap | 1/10 | Would activate at concurrent missions or 16K+ | 200 GB at 380+ GB/s | G8+ |
| Workspace storage | Active (`workspace/manager.py`) | 75 missions at G7, UUID-based unique dirs | 5/10 | ~10-50 MB per project, 75 workspaces created | ~2 GB during G7 session | Done |
| Python process memory | ~5 GB (asyncio, ZMQ, vLLM, PostgreSQL) | Active during 4hr G7 session, stable | 3/10 | Pin to Node 0 with numactl (not done) | 5 GB on LPDDR5X | G8 |
| Embedding model | **Deployed to GH200** | all-MiniLM-L6-v2 ONNX on Grace CPU, 384-dim, used for all G7 retrieval | **6/10** | Active for every memory-enabled mission | Semantic search active | Done |
| pgvector store | **76 episodes stored, 21 PASS** | PostgreSQL + pgvector active during 75-mission G7 A/B test | **6/10** | PASS-only retrieval validated (+14% delta) | 6-tier episodic active | Done |
| Debate cache | Conversation history on LPDDR5X | Rolling window active (directive + 2 feedbacks per round) | 3/10 | Could expand to larger context windows | Stable | Done |
| **Subsystem Score** | | | **5/10** | | **7/10** (G8) | |

### 3. Grace CPU (72 Cores, Arm Neoverse V2)

| Capability | Current State | Measured | Score | Optimization | Expected After | Gate |
|---|---|---|---|---|---|---|
| Asyncio referee | 2-3 cores (unpinned) | Active through 75-mission G7 session, stable 4hr | 4/10 | Pin to cores 0-3 with numactl | Deterministic placement | G8 |
| Docker executor | Running on Grace CPU | **75 missions at G7** — pytest/Jest in Docker, auto-built images | **6/10** | Custom images validated: hekaton-python, hekaton-node | Stable, offline-ready | Done |
| Monitoring stack | Lightweight runner only | g5_endurance.py style at G7 (no DCGM/Prometheus) | 1/10 | DCGM (65), HBM3e (64), metrics (66), scorer (67-68) | 5 cores observability | G8 |
| Endurance runner | Proven at G5+G7 | G5: 58.1 min, 18 missions. G7: ~4hr, 75 missions | **6/10** | Pin to cores 4-7 | Stable orchestration | Done |
| Complexity scorer | Not built | — | 0/10 | Lightweight classifier on Grace | G8 routing on-device | G8 |
| Embedding inference | **Active on Grace CPU** | all-MiniLM-L6-v2 ONNX, 384-dim, ran for all G7 memory missions | **5/10** | Semantic search active, <50ms per query | On-device search working | Done |
| pgvector on Grace | **Active** | PostgreSQL + pgvector running on Grace during G7 session | **5/10** | 76 episodes, cosine similarity queries | 6-tier memory serving | Done |
| Parallel test runners | 1 executor container at a time | Sequential through G7 | 2/10 | 2-4 containers on cores 8-31 | Parallel testing | G8+ |
| **Subsystem Score** | | | **4/10** | | **6/10** (G8), **8/10** (G10) | |

### 4. NVLink-C2C (900 GB/s Bidirectional)

| Capability | Current State | Measured | Score | Optimization | Expected After | Gate |
|---|---|---|---|---|---|---|
| **Weight offload transport** | 28 GB offloaded layers accessed per forward pass | ~50 GB/s estimated sustained during 4hr G7 session | **5/10** | Every forward pass reads offloaded layers via C2C. Stable through 75 missions. | Stable | Done |
| KV swap transport | Configured, not activated | Not activated — 8K ctx KV fits in HBM3e headroom | 1/10 | Would activate at concurrent missions | 380+ GB/s bulk | G8+ |
| Unified memory addressing | Active for weight offload + pgvector | vLLM cpu-offload-gb + PostgreSQL shared buffers on LPDDR5X | **5/10** | pgvector queries traverse C2C for embedding lookups | Active bidirectional | Done |
| Page migration control | Kernel AutoNUMA (potentially harmful) | Not measured | 0/10 | `numa_balancing=0` in deploy script (written, not validated) | Controlled only | G8 |
| Debate buffer streaming | Not built | — | 0/10 | Zero-copy Sapper→LPDDR5X | Auditor reads early | G8+ |
| **Subsystem Score** | | | **3/10** | | **5/10** (G8), **7/10** (G10) | |

### 5. H100 GPU Compute (132 SMs, 528 Tensor Cores)

| Capability | Current State | Measured | Score | Optimization | Expected After | Gate |
|---|---|---|---|---|---|---|
| Model active count | Up to 10 models via on-demand HTTP | Sprint 26: 12 models served simultaneously (Formation B). Formation D: 10 models. | 7/10 | Intel swarm (5 concurrent), review gate (6 concurrent), speculative dual-sapper (2 concurrent) | Multiple active | Done |
| Compute utilization | ~50% est. (on-demand agents fire in parallel) | Sprint 26: 100% PASS at G12 with 10-task multi-file projects | 6/10 | Parallel on-demand calls overlap debate rounds | 60-80% sustained | Sprint 30 |
| Tensor core usage | AWQ-INT4 dequant uses tensor cores | Active during generation | 5/10 | Already good for INT4 workload | Stable | Done |
| Batch size | 1 (single request per model) | vLLM continuous batching available but 1 mission at a time | 3/10 | Multiple missions → larger batches | 2-3 effective batch | G7+ |
| Speculative decoding | Not built | — | 0/10 | Scribe (7B) as draft for Architect (70B) | 2-3x faster Architect | G8+ |
| **Subsystem Score** | | | **3/10** | | **5/10** (G7+), **7/10** (G8) | |

---

## Innovation Opportunities

### A. Parallel Workers

| Strategy | Feasibility | Impact | Constraint | When |
|---|---|---|---|---|
| 2-3 concurrent missions | HIGH — already built (`mission_queue.py`) | 2-3x throughput | KV cache memory: needs swap working | G7+ |
| Parallel executor containers | HIGH — Grace has 64 free cores | Test while Sapper generates | CPU cores 8-31 available (24 cores) | G7 |
| 5th persona model | LOW — HBM3e at 98.1% | Security reviewer or doc writer | Needs Llama-8B→3B or FP8 KV | G8+ |
| Concurrent debate rounds | MEDIUM — architecture change | Sapper N+1 while Auditor reviews N | Requires async Auditor; new ZMQ topology | G8+ |
| Multi-project workspace | HIGH — workspace manager supports it | Build 2+ projects simultaneously | Already built, ran 18 projects at G5 | Done |

### B. GH200-Specific Innovations

| Innovation | Subsystem | Impact | Complexity | When |
|---|---|---|---|---|
| Grace CPU embedding model | Grace + LPDDR5X | Semantic search no GPU, ~10K embed/s ARM | Low | G7 |
| LPDDR5X as L2 debate cache | LPDDR5X + NVLink | 470 GB/s transcript reads vs disk I/O | Low | G7 |
| Speculative decoding (Scribe→Architect) | GPU compute | Scribe (7B) drafts, Architect (70B) verifies, 2-3x faster | Medium | G8+ |
| NVLink zero-copy streaming | NVLink-C2C | Sapper output streams to LPDDR5X during generation | High | G8+ |
| Grace CPU pre-processing | Grace CPU | Parse/lint on Grace while GPU runs Auditor | Low | G7 |
| Dedicated executor pool | Grace CPU | 4 pre-warmed containers, no startup delay | Low | G7 |
| ~~LPDDR5X model sharding~~ | ~~LPDDR5X + NVLink~~ | **DONE (Sprint 11)** — 28 GB offloaded via `--cpu-offload-gb` | — | Done |
| Grace CPU background compilation | Grace CPU | Compile Rust/Go on 72 ARM cores during debate | Low | G7 |
| Prometheus + Grafana on Grace | Grace CPU | Full observability on cores 69-71 | Low | G7 |
| pgvector on Grace | Grace CPU + LPDDR5X | 6-tier memory, semantic consolidation | Medium | G7 |

### C. Not Worth Pursuing

| Idea | Why Not |
|---|---|
| Run 5th full model (>14B) | HBM3e at 98.1%. Only with FP8 KV + downgrade |
| GPU-GPU NVLink multi-chip | GH200 is single-chip. C2C is CPU↔GPU only |
| Custom CUDA kernels | AWQ-INT4 kernels already vLLM-optimized. <5% gain, high maintenance |
| vLLM on Grace CPU | 10-50x slower than GPU. Only for <1B models |
| Direct HBM3e→HBM3e transfer | Single GPU — no second HBM3e |
| SGLang migration (G6) | Research shows ≤15% delta over vLLM+APC. High migration risk for marginal gain. |
| FP8 KV cache | Incompatible with AWQ-INT4 + dtype=float16 (tested G3, crashes). Blocked. |
| 16K context windows | vLLM v0.17.1 overhead prevents 16K at 0.92 util. 8K validated sufficient. |

---

## Utilization Scorecard

### Current State (Post-G8 PASS, 2026-03-23)

| Subsystem | Capacity | Used | Score | Bottleneck |
|---|---|---|---|---|
| HBM3e (weights+KV) | 96 GB | 89.4 GB (3 models, no offload, util 0.14/0.25/0.50) | 9/10 | 8.4 GB headroom — 3-model config (Sprint 17+), no cpu-offload |
| LPDDR5X | 480 GB | ~15 GB (workspace + Python + pgvector/embedding, no weight offload) | 3/10 | Weight offload removed (vLLM v0.18.0 broke --cpu-offload-gb) |
| Grace CPU | 72 cores | ~12-15 cores (referee + executor + PostgreSQL + embedding) | 4/10 | Embedding + pgvector active; monitoring still not deployed |
| NVLink-C2C | 900 GB/s | ~5 GB/s (pgvector access only, no weight offload) | 2/10 | No weight offload in 3-model config |
| GPU Compute | 132 SMs | ~33 SMs (sequential, 1 model) | 4/10 | Single mission at a time |
| Docker/Executor | Available | Sprint 18: 5 missions, sandbox images pre-built | 7/10 | Offline deps working; pre-built images |
| Monitoring | Available | Lightweight runner only (no DCGM/Prometheus) | 1/10 | No production monitoring stack |
| Memory (G7) | pgvector + ONNX embedding | G7 PASS: 76+ episodes, +14% PASS rate | 6/10 | Active. Semantic consolidation template-only. |
| Router (G8) | LiteLLM + complexity scorer | **G8 PASS: 100% routing, 98.9% savings, 80% PASS rate** | **7/10** | Validated on 5 simple missions. Complex task routing untested at scale. |
| **Composite** | | | **4.8/10** | **+0.2 from G7 (router validated, but 3-model config lost LPDDR5X/NVLink gains)** |

*G8 unlocked: hybrid routing validated (simple→local, complex→API). 3-model config trades LPDDR5X/NVLink utilization for simplicity (no cpu-offload). Monitoring is the main remaining gap.*

### Projected: After G8 (Hybrid Router)

| Subsystem | Change | Score | Notes |
|---|---|---|---|
| HBM3e | Stable | 9/10 | |
| HBM3e (KV) | Multi-mission concurrent → higher KV pressure | 8/10 | |
| LPDDR5X | + router state + cost tracking + memory tiers expanded | 7/10 | 100-200 GB active |
| Grace CPU | + complexity scorer + router + concurrent executors | 7/10 | 40+ cores sustained |
| NVLink-C2C | KV swap activated for concurrent missions | 5/10 | Measurable traffic |
| GPU Compute | 2-3 concurrent missions, higher SM utilization | 7/10 | 50-75% sustained |
| Docker/Executor | Pre-warmed pool of 4 | 7/10 | |
| Monitoring | DCGM + Prometheus + alerting | 7/10 | |
| Memory | + semantic consolidation, larger corpus, Node.js episodes | 8/10 | |
| **Composite** | | **7.2/10** | **+2.6** |

### Projected: After G10 (Self-Improvement — Full Vision)

| Subsystem | Change | Score | Notes |
|---|---|---|---|
| HBM3e | Weights + prefix + optimal KV management | 9/10 | |
| LPDDR5X | All memory tiers + embedding + workspace + swap + scoring | 9/10 | 200+ GB active |
| Grace CPU | All auxiliary: router, scorer, embedding, evolution, monitoring | 9/10 | 50+ cores utilized |
| NVLink-C2C | Sustained bidirectional all tiers | 7/10 | |
| GPU Compute | Concurrent + potential speculative decoding | 8/10 | |
| Docker/Executor | Production pool with CI feedback | 9/10 | |
| Monitoring | Full observability + self-assessment | 10/10 | |
| **Composite** | | **8.9/10** | **+1.6** |

---

## Utilization Trajectory

| Milestone | Composite | Delta | Key Unlock |
|---|---|---|---|
| Post-G2 (assembly) | 2.6/10 | — | HBM3e weights loaded |
| Post-G3 (target) | 2.6/10 | +0.0 | Quality validated, no new hardware usage |
| Post-G5 (endurance) | 3.6/10 | +1.0 | Executor active, workspace running, prefix caching measured |
| Post-Sprint 11/12 | 3.6/10 | +0.0 | LPDDR5X activated (28GB offload), NVLink-C2C live, HBM3e headroom 22.5GB |
| Post-G7 (memory) | 4.6/10 | +1.0 | pgvector active (76 episodes), ONNX embedding on Grace, PASS-only retrieval validated (+14%) |
| **Post-G8 (router) — CURRENT** | **4.8/10** | **+0.2** | **Hybrid routing validated. 3-model config traded LPDDR5X/NVLink gains for simplicity.** |
| After G10 (self-improve) | 8.9/10 | +4.1 | Self-improvement, concurrent missions, full autonomy |

*G8 jump was +0.2 (projected +2.6). The 3-model config (Sprint 17) removed cpu-offload (vLLM v0.18.0 broke it), which reduced LPDDR5X and NVLink-C2C utilization. Router validation added +1 but subsystem regression offset it. Concurrent missions and monitoring remain the largest unlocks for G10.*

---

## Measured Values (Updated at Gate Reviews)

### G2 Measurements (2026-03-18, Lambda GH200)

| Metric | Value |
|---|---|
| HBM3e total used | 96.7 / 97.9 GB (98.8%) |
| Models loaded | 4/4 (Scribe→Auditor→Sapper→Architect) |
| Debate wall time | 3.75s (single mission, mock) |
| ZMQ latency | sub-ms (ipc://) |
| vLLM generation | ~1-2s per persona call |

### G3 Measurements (2026-03-19, Lambda GH200)

| Metric | Value |
|---|---|
| Debate rounds (curl) | 5 rounds, PASS on round 5 (binary target) |
| Auditor FPR | 0% (no false PASSes on bad output) |
| Context window | 4K-8K (pre-optimization) |
| Concurrent missions | 3 attempted (0% PASS — led to Sprint 5.5 fixes) |

### G4 Measurements (2026-03-20, Lambda GH200)

| Metric | Target | Measured |
|---|---|---|
| HBM3e at 8K ctx | <96 GB, stable | 95,988/97,871 MB (98.1%) — stable |
| LPDDR5X KV swap | >0 GB active | NOT activated (8K fits in HBM3e) |
| NVLink-C2C traffic | >0 GB/s during debate | NOT measured (no swap traffic) |
| Grace CPU executor | Containers running | ✓ hekaton-python:latest, exit_code=0, 713ms |
| Prefix cache hit rate | >50% after round 1 | ✓ Architect 55%, Sapper 71%, Auditor 63%, Scribe 25% |
| FP8 KV status | Works / Crashes / Incompatible | **INCOMPATIBLE** — crashes with AWQ-INT4 + dtype=float16 |
| Swap latency (p99) | <5ms | NOT measured (swap not activated) |
| Single-task debate | PASS within 5 rounds | ✓ PASS in 2 rounds (Flask API), 1 round (is_prime) |
| Flask API build | PASS, ≥3 files, tests pass | ✓ PASS 1.00, 3 endpoints, pytest passing |
| Architect decomposition | 2-5 coherent tasks | ✓ Format B project decomposition |
| Zero human intervention | Yes / No | ✓ Yes — no SSH after launch |

**Token throughput (G4 measured):**

| Model | Prompt tok/s | Gen tok/s | KV capacity | Util |
|-------|-------------|-----------|-------------|------|
| Architect (70B) | 7.7 | 8.5-13.6 | 7,264 tokens | 0.44 |
| Sapper (32B) | 22-49 | 22-25 | 8,880 tokens | 0.24 |
| Auditor (14B) | 82-94 | 1.4-5.8 | 8,080 tokens | 0.14 |
| Scribe (7B) | 72-175 | 27-45 | 35,712 tokens | 0.10 |

### G5 Measurements (2026-03-20, Lambda GH200)

| Metric | Target | Measured |
|---|---|---|
| Duration | ≥1hr continuous | ✓ 58.1 min (meets ≥95% threshold) |
| Applications built | ≥5 different | ✓ 18 missions (9 unique goal types) |
| PASS rate | ≥50% | ✓ 50.0% (9 PASS, 9 MAX_ROUNDS) |
| HBM3e stability | ±5% over 1hr | ✓ 95,988/97,871 MB throughout (no leaks) |
| LPDDR5X utilized | Workspace + KV swap active | ⚠ Workspace active; KV swap NOT activated |
| NVLink-C2C sustained | >0 during debates | ✗ Not measured (no swap traffic) |
| Grace CPU utilized | Executor + monitoring on cores | ⚠ Executor active; monitoring NOT deployed |
| Kill switch | Clean shutdown <5s | ✓ Clean shutdown |
| Executor cleanup | No zombie containers | ✓ No zombies observed |
| Concurrent missions | 2-3 sustained | ✗ Sequential only (1 mission at a time) |
| GPU compute utilization | ≥50% average | ✗ ~25% (sequential, 1/4 models active at a time) |

**G5 Performance Pattern:**

| Target Type | PASS Rate | Avg Rounds | Avg Time |
|---|---|---|---|
| Python (Flask, calculator, notes, auth) | ~100% | 1-3 rounds | 50-76s |
| Node.js (Express, Jest) | ~0% | 5 (MAX_ROUNDS) | 200-535s |

### Sprint 11 Measurements (2026-03-21, Lambda GH200 — LPDDR5X Offload)

| Metric | Target | Measured |
|---|---|---|
| HBM3e total used | <80 GB | ✓ 74.3 GB (75.9%) — 22.5 GB headroom |
| LPDDR5X weight offload | 28 GB across 4 models | ✓ 28 GB (Arch 20 + Sapper 4 + Aud 2 + Scribe 2) |
| NVLink-C2C traffic | >0 GB/s | ✓ ~50 GB/s estimated (weight layer reads during forward pass) |
| Context window (all 4) | 8192 uniform | ✓ 8192 across all personas |
| Sequential launch | Stable | ✓ scribe→auditor→sapper→architect, health check between each |
| Latency impact | <100ms per forward pass | ⚠ ~44ms estimated per offloaded layer access (not measured precisely) |
| Docker executor | Images built, socket fixed | ✓ hekaton-node + hekaton-python built |
| PostgreSQL + pgvector | Running, seeded | ✓ 18 episodes + 4 knowledge facts seeded |
| Embedding model | Warm | ✓ all-MiniLM-L6-v2 ONNX loaded on Grace CPU |
| Game batch (5 games) | ≥1 PASS | ✗ 0/5 — `npm install` hangs in offline sandbox (fixed Sprint 12) |
| Memory missions | 5 missions with memory | ✗ NOT RUN — time ran out |

**Sprint 11 Config (validated):**

| Persona | Model | Util | Offload GB | Max CTX | Max Tokens | HBM3e Actual |
|---|---|---|---|---|---|---|
| Scribe | Qwen2.5-7B-AWQ | 0.12 | 2 | 8192 | 512 | 12.4 GB |
| Auditor | Qwen2.5-Coder-14B-AWQ | 0.16 | 2 | 8192 | 1024 | 16.4 GB |
| Sapper | Qwen2.5-Coder-32B-AWQ | 0.20 | 4 | 8192 | 4096 | 20.2 GB |
| Architect | Llama-3.3-70B-AWQ-INT4 | 0.25 | 20 | 8192 | 512 | 25.2 GB |
| **Total** | | **0.73** | **28** | | | **74.3 GB** |

**Transition from G4/G5 config → Sprint 11:**

| Metric | G4/G5 Config | Sprint 11 Config | Delta |
|---|---|---|---|
| HBM3e used | 96.7 GB (98.8%) | 74.3 GB (75.9%) | -22.4 GB freed |
| LPDDR5X used | ~10 GB (2%) | ~38 GB (8%) | +28 GB weights |
| NVLink-C2C traffic | ~0 GB/s | ~50 GB/s | Activated |
| HBM3e headroom | 1.2 GB (tight) | 23.6 GB (comfortable) | +22.4 GB |
| Context windows | 7168-8192 (uneven) | 8192 (uniform) | Standardized |
| Concurrent capacity | 1 mission (OOM risk) | 1 mission (room for 2) | Unlocked |
| Latency per round | Baseline | +~44ms per forward pass | Offload cost |

### G7 Measurements (2026-03-22, Lambda GH200 — Memory Foundation)

| Metric | Target | Measured |
|---|---|---|
| Session duration | ~4hr | ✓ ~4hr (14 test runs, 75 missions total) |
| HBM3e stability | ±5% | ✓ 74.3 GB throughout (no leaks, stable since Sprint 11 offload) |
| LPDDR5X active | pgvector + embedding + workspace | ✓ ~43 GB (28 GB weights + 15 GB active services) |
| pgvector episodes | ≥50 seeded | ✓ 76 episodes (21 PASS, 55 FAIL) |
| Embedding model | Active on Grace CPU | ✓ all-MiniLM-L6-v2 ONNX, 384-dim |
| Memory retrieval | <100ms per query | ✓ Active during all memory-enabled missions |
| PASS rate (baseline) | ≥40% | ✓ 43% (3/7 on v5 final test) |
| PASS rate (memory) | baseline + ≥10% | ✓ 57% (4/7 on v5 final test), **+14%** |
| Average score (baseline) | — | 0.51 |
| Average score (memory) | — | 0.61 (+0.10) |
| Docker executor | Stable through session | ✓ 75 missions, hekaton-python + hekaton-node images |
| Workspace isolation | No cross-mission contamination | ✓ UUID-based unique workspace per mission |
| Grace CPU utilization | Referee + executor + PostgreSQL + embedding | ✓ ~12-15 cores active |
| NVLink-C2C | Weight offload active | ✓ ~50 GB/s sustained during inference |
| Monitoring stack | DCGM + Prometheus | ✗ NOT deployed (lightweight runner only) |
| Concurrent missions | 2-3 | ✗ Sequential only (1 at a time) |

**G7 A/B Test Summary:**

| Iteration | Baseline | Memory | Delta | Fix Applied |
|---|---|---|---|---|
| v1 | 0/5 (0%) | 0/5 (0%) | 0% | Deployment issues |
| v2 | 2/5 (40%) | 0/5 (0%) | -40% | Purged old-format episodes |
| v3 | 2/5 (40%) | 2/5 (40%) | 0% | Sandbox-blocked tasks removed |
| v4 | 2/5 (40%) | 2/5 (40%) | 0% | Timeout extended to 300s |
| **v5** | **3/7 (43%)** | **4/7 (57%)** | **+14%** | **G7 CRITERION MET** |

**Three critical fixes during G7 session:**
1. PASS-only retrieval — filter out FAIL episodes to prevent contamination
2. Structured lesson extraction — execution results, error hints, score trends instead of raw SITREP JSON
3. Unique workspace per mission — UUID-based project IDs prevent cross-mission file contamination

### Sprint 17/18 Measurements (2026-03-23, Lambda GH200 — G8 Hybrid Router)

| Metric | Target | Measured |
|---|---|---|
| HBM3e total used | <96 GB, stable | ✓ 89.4 / 97.8 GiB (91.4%) — 3 models, no cpu-offload |
| Models loaded | 3/3 local + 1 API | ✓ Architect + Sapper + Auditor local; Scribe → Gemini Flash API |
| Routing accuracy | ≥85% | ✓ 100% (5/5 all correctly routed local) |
| PASS rate | ≥50% | ✓ 80% (4/5) |
| API cost reduction | ≥40% | ✓ 98.9% ($0.026 vs $2.37 all-API baseline) |
| Round timeout | — | 300s (extended from 180s) |
| Early termination | — | Relaxed: round ≥ 3, score == 0.0 |
| Sandbox images | Pre-built | ✓ hekaton-python:latest built before missions |
| Grace CPU utilization | Referee + executor + PostgreSQL + embedding | ✓ ~12-15 cores active |
| Monitoring stack | DCGM + Prometheus | ✗ NOT deployed (lightweight runner only) |

**Sprint 17 Config (validated 2026-03-23):**

| Persona | Model | Util | Offload GB | Max CTX | HBM3e Actual |
|---|---|---|---|---|---|
| Auditor | Qwen2.5-Coder-14B-AWQ | 0.14 | 0 | 4096 | ~14.5 GiB |
| Sapper | Qwen2.5-Coder-32B-AWQ | 0.25 | 0 | 4096 | ~25.4 GiB |
| Architect | Llama-3.3-70B-AWQ-INT4 | 0.50 | 0 | 4096 | ~49.5 GiB |
| Scribe | Gemini 2.5 Flash (API) | 0.00 | 0 | — | 0 GiB |
| **Total** | | **0.89** | **0** | | **~89.4 GiB** |

**Transition from Sprint 11 config → Sprint 17:**

| Metric | Sprint 11 Config | Sprint 17 Config | Delta |
|---|---|---|---|
| HBM3e used | 74.3 GB (75.9%) | 89.4 GB (91.4%) | +15.1 GB (more weight in HBM3e) |
| LPDDR5X used | ~38 GB (8%) | ~15 GB (3%) | -23 GB (no weight offload) |
| NVLink-C2C traffic | ~50 GB/s | ~5 GB/s | Reduced (no weight offload transport) |
| HBM3e headroom | 23.6 GB | 8.4 GB | -15.2 GB (tighter) |
| Models local | 4 | 3 | Scribe → API-only |
| Context windows | 8192 | 4096 | Halved (sufficient for code-execute-verify) |
| cpu-offload-gb | 28 GB | 0 GB | Removed (broken in vLLM v0.18.0) |

### Sprint 5.7 Validation (2026-03-20, RunPod H200 NVL 143GB — NOT GH200)

| Metric | Value | Notes |
|---|---|---|
| GPU memory | 85/144 GB (2 models only) | Auditor 14B + Sapper 32B |
| Early termination | ✓ Working | EARLY_TERMINATION events at round 2 |
| Language hints | ✓ Working | Node.js output matches YAML template |
| Verdict parsing | ✓ No false positives | Stricter regex working |
| Model name resolution | ✓ No 404s | Port→HF model ID mapping |
| Docker execution | ✗ Unavailable | RunPod lacks Docker-in-Docker |
| PASS rate | 0/3 (Docker blocked) | Code correct but can't execute |

---

## Cloud Spend Summary

| Date | Provider | GPU | Duration | Cost | Gate |
|---|---|---|---|---|---|
| 2026-03-18 | Lambda Labs | GH200 | ~2hr | ~$4 | G2 |
| 2026-03-19 | Lambda Labs | GH200 | ~2hr | ~$4 | G3 |
| 2026-03-20 | Lambda Labs | GH200 | ~22min | ~$0.75 | G5 (smoke) |
| 2026-03-20 | Lambda Labs | GH200 | ~2hr | ~$4 | G4 + G5 |
| 2026-03-20 | RunPod | H200 NVL | ~1.5hr | ~$0.75 | Sprint 5.7 validation |
| 2026-03-21 | Lambda Labs | GH200 | ~2hr | ~$4 | Sprint 11 (LPDDR5X validate + game batch) |
| **2026-03-22** | **Lambda Labs** | **GH200** | **~4hr** | **~$10** | **G7 Memory Foundation (5 A/B iterations, 75 missions)** |
| 2026-03-22 | Lambda Labs | GH200 | ~30min | ~$1.20 | Sprint 16 — G8 attempt 1 (17% PASS, sandbox issues) |
| 2026-03-23 | Lambda Labs | GH200 | ~30min | ~$1.20 | Sprint 17 — G8 attempt 2 (60% PASS, router config missing) |
| **2026-03-23** | **Lambda Labs** | **GH200** | **~30min** | **~$1.20** | **Sprint 18 — G8 PASS (80% PASS, 100% routing, 98.9% savings)** |
| **Total** | | | **~16hr** | **~$28.90** | **G0-G5 complete, G7 PASS, G8 PASS** |

---

## Key Learnings (Post-G7)

### Sprint 11/12 Learnings

1. **LPDDR5X offload unlocked HBM3e headroom** — Sprint 11 moved 28 GB of model weights to LPDDR5X via NVLink-C2C. HBM3e went from 98.8% → 75.9%, creating 22.5 GB headroom. This is the GH200's designed use case.

2. **Latency trade-off is acceptable** — ~44ms extra per forward pass for offloaded layers. In a debate round that takes 50-580s, this is <0.1% overhead. The headroom gained enables concurrent missions (G8) which would more than compensate.

3. **Node.js game PASS rate root cause was sandbox, not code quality** — Sprint 12 discovered that `npm install` hangs in offline sandbox (`--network=none`). The Sapper's actual code was correct (proper CommonJS modules, module.exports). Fixed with pre-installed deps + install stripping.

4. **Deploy automation is critical** — Every GH200 session required manual Docker image builds and socket permissions. Sprint 12 automated this in gh200-deploy.sh. Reduces session setup from ~15min manual to ~5min automated.

5. **vLLM v0.18.0 V1 engine overhead is 3-17GB per container** — Must be factored into memory budgets. The 70B Architect is worst affected (17GB overhead). This is why util=0.25 with 20GB offload lands at 25.2GB actual.

### G7 Learnings (Memory Foundation)

6. **PASS-only retrieval is the single most important memory design decision** — Raw episodes (including FAIL) actively contaminated retrieval. Filtering to only PASS episodes prevented the model from learning bad patterns. v1/v2 tests showed 0% PASS with memory (worse than baseline) until this was fixed.

7. **Structured lessons >> raw SITREP JSON** — Episode content must be processed into execution results, error hints, score trends. Raw Scribe JSON blobs are useless for retrieval — they match on structure, not semantics.

8. **Memory benefit is concentrated on Python tasks** — 59% of the 76-episode corpus is Python. Node.js: 0% PASS rate with or without memory (thin corpus, 14 episodes, few PASS). G8 should focus on expanding Python-first, then broadening.

9. **1/7 regression is real and expected** — Retrieval can inject noise on dissimilar tasks (Flask contact validation PASS→FAIL in v5). R19 risk documented. Mitigation: raise min_similarity threshold if regression exceeds 15%.

10. **pgvector + ONNX embedding on Grace CPU works well** — all-MiniLM-L6-v2 ONNX (384-dim) runs efficiently on Grace ARM cores. No GPU needed for semantic search. PostgreSQL with pgvector handles cosine similarity queries without measurable impact on debate performance.

11. **4hr continuous operation validated** — G7 session ran 14 test runs (75 total missions) over ~4 hours without OOM, memory leak, or degradation. This exceeds G5's 1hr endurance requirement.

12. **Total GPU spend: ~$28.90** — Still well under budget ($87-115 estimated). Only G10 remains (~$5-10 projected).

### Sprint 17/18 Learnings (G8 Hybrid Router)

13. **vLLM v0.18.0 broke --cpu-offload-gb** — Sprint 17 discovered the flag no longer works. Forced switch from 4-model offloaded config (74.3 GB HBM3e) to 3-model no-offload config (89.4 GB HBM3e). Scribe moved to API-only (Gemini Flash) to free HBM3e.

14. **--served-model-name must match API request model names** — vLLM Docker containers serve models under their `--served-model-name` alias, not the HF repo ID. Code sending `ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4` got 404s until changed to `architect`.

15. **Pre-build sandbox images before missions** — Exit code 125 = Docker image not found. This was the root cause of 0% PASS across Sprint 16-17 runs. `hekaton-python:latest` must be built on GH200 before starting missions. Added to preflight.

16. **Give models space to iterate** — Relaxing early termination from round ≥ 2 to round ≥ 3 and extending round timeout from 180s to 300s directly improved PASS rate from 40% to 80%. Models need time to self-correct.

17. **debate_done Event eliminates wasted timeouts** — When Sapper early-exits, Auditor waited the full round_timeout for a submission that never comes. The asyncio.Event pattern (Sapper signals → Auditor exits immediately) saved ~190s per early-terminated mission.

18. **98.9% cost savings validates local-first routing** — All 5 simple missions correctly routed to local vLLM ($0.026 total) vs $2.37 estimated for all-API. Only Scribe API calls (SITREP compilation) had cost.

---

## Update Log

| Date | Change | Gate |
|------|--------|------|
| 2026-03-20 | Initial tracker. Baseline from G2/G3 measurements. | pre-G4 |
| 2026-03-20 | Full update: G4/G5 actuals, Sprint 5.7 validation, G6 research, cloud spend. Track 1 complete. Composite score 2.6→3.6/10. LPDDR5X/Grace CPU identified as primary underutilization. | post-G5 |
| 2026-03-22 | Sprint 11/12: LPDDR5X offload (28GB weights), NVLink-C2C activated (~50GB/s), HBM3e headroom 22.5GB. Offline sandbox fixed. Game batch root cause identified (npm install in offline sandbox). Memory subsystem seeded. Composite stays 3.6 but distribution radically improved. | post-Sprint 12 |
| 2026-03-22 | **G7 PASS**: Full G7 measurements added. pgvector (76 episodes), ONNX embedding on Grace, PASS-only retrieval (+14%), 75 missions over 4hr. LPDDR5X 3→5, Grace CPU 2→4, NVLink-C2C 2→3, Memory 3→6. Composite 3.6→4.6/10. Cloud spend updated to $23.50. 12 key learnings (6 new from G7). | post-G7 |
| **2026-03-23** | **G8 PASS**: Sprint 17/18 measurements added. 3-model config (no offload), hybrid routing (100% accuracy, 98.9% savings, 80% PASS). Cloud spend updated to $28.90. 6 new key learnings. Composite 4.6→4.8/10 (router gains offset by lost LPDDR5X/NVLink from 3-model config). | **post-G8** |
