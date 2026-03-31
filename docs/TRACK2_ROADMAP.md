# Track 2 Roadmap: 3.6/10 → 8+/10 GH200 Utilization

> Created: 2026-03-20. Updated: 2026-03-23 (G8 PASS).
> Current: ~4.8/10 composite utilization (post-G8, router validated, 3-model config)
> Target: 8.0+/10 composite utilization (post-G10)
> G6 deferred. **G7 PASS (2026-03-22).** **G8 PASS (2026-03-23).** G10 next.

---

## Utilization Waterfall

```
Sprint   Score  Delta  LPDDR5X  Grace  NVLink  GPU    Mon   What Unlocks
─────────────────────────────────────────────────────────────────────────
S10-12   ~5.0   —      3/10     4/10   2/10    4/10   3/10  Prompt engine + offload + sandbox
S13      6.0    +1.0   5/10     5/10   3/10    4/10   6/10  Memory validated + router built
  ─── GATE G7 ✓ ───
NOW      6.0    —      5/10     5/10   3/10    4/10   6/10  G7 PASS, router code ready
S14      7.5    +1.5   7/10     7/10   5/10    7/10   8/10  Hybrid router + API escalation
  ─── GATE G8 ───
S15      8.2    +0.7   8/10     8/10   6/10    7/10   9/10  Self-improvement + full autonomy
  ─── GATE G10 ───
```

---

## Sprint 8: "Foundations" (LOCAL, 2-3 days)

> Monitoring stack + NUMA hardening + Track 2 research. No GPU spend.

**Utilization: 3.6 → 4.2/10 (+0.6)**

| Subsystem | Before | After | What Changes |
|---|---|---|---|
| LPDDR5X | 1/10 | 2/10 | PostgreSQL schema + pgvector extension installed locally |
| Grace CPU | 2/10 | 3/10 | Monitoring scripts written (deploy-ready) |
| Monitoring | 1/10 | 4/10 | DCGM exporter + Prometheus config + HBM3e alert rules |

| ID | Task | Agent | Effort | Parallel |
|----|------|-------|--------|----------|
| S8.1 | Write research/21-six-tier-memory.md, ingest to Athenaeum | orchestrator | M | Yes |
| S8.2 | Write research/25-pgvector-agent-memory.md, ingest to Athenaeum | orchestrator | M | Yes |
| S8.3 | Design 6-tier pgvector schema (W7.1) — episodes, semantic, procedural, knowledge tables | hekaton-graph | L | Yes |
| S8.4 | Write DCGM exporter Docker config + Prometheus scrape config + Grafana dashboard JSON | hekaton-hpc | M | Yes |
| S8.5 | Write NUMA pinning script: `numa_balancing=0`, vLLM on Node 1, Python on Node 0 | hekaton-hpc | S | Yes |
| S8.6 | Write embedding pipeline: all-MiniLM-L6-v2 on Grace CPU via ONNX Runtime | hekaton-ai | M | Yes |
| S8.7 | PostgreSQL migration: add pgvector extension + 6-tier tables to `config/init.sql` | hekaton-graph | S | After S8.3 |
| S8.8 | Update `gh200-deploy.sh` with monitoring + NUMA + embedding launch | hekaton-hpc | M | After S8.4-S8.6 |

**All 8 tasks are LOCAL.** Wave 1: S8.1-S8.6 parallel. Wave 2: S8.7-S8.8 sequential.

**Artifacts:** 2 research docs. pgvector schema. Monitoring configs. NUMA script. Embedding pipeline.

---

## Sprint 9: "Memory Core" (LOCAL + GH200, 3-4 days, ~$5-8)

> Build the memory module, seed episodes, validate on GPU.

**Utilization: 4.2 → 5.4/10 (+1.2)** — biggest single jump

| Subsystem | Before | After | What Changes |
|---|---|---|---|
| LPDDR5X | 2/10 | 4/10 | pgvector storing 50+ episodes + embeddings (~5-10 GB) |
| Grace CPU | 3/10 | 5/10 | PostgreSQL (2 cores) + embedding inference (2 cores) + monitoring (3 cores) |
| NVLink-C2C | 0/10 | 2/10 | pgvector data in LPDDR5X accessed during debate |
| Monitoring | 4/10 | 6/10 | DCGM + Prometheus + HBM3e alerting live on GH200 |

| ID | Task | Agent | Effort | Parallel |
|----|------|-------|--------|----------|
| S9.1 | Build `memory/` module: write/read API for all 6 tiers (W7.2) | hekaton-swarm | L | Yes |
| S9.2 | Build episode writer: Scribe output → episodic tier after each mission | hekaton-swarm | M | Yes |
| S9.3 | Build semantic consolidator: ≥5 matching episodes → abstracted pattern (W7.4) | hekaton-ai | L | Yes |
| S9.4 | Build retrieval injector: query episodic+semantic before Architect prompt | hekaton-swarm | M | After S9.1 |
| S9.5 | Generate 50 synthetic episodes from G4/G5 transcripts (W7.3) | hekaton-ai | M | After S9.1 |
| S9.6 | Local integration test: seed → consolidate → retrieve → verify relevance | testing-engineer | M | After S9.1-S9.5 |
| S9.7 | **GH200 deploy:** 4 models + pgvector + embedding + monitoring | orchestrator | M | After S9.6 |
| S9.8 | Run 5 missions with memory vs 5 without — measure quality delta | orchestrator | L | After S9.7 |

**Critical path:** S9.1 → S9.4 → S9.6 → S9.7 → S9.8
**Parallel:** S9.2, S9.3, S9.5 (after S9.1)

**Artifacts:** `memory/` module. 50+ seeded episodes. Quality comparison data.

---

## Sprint 10: "Memory Integration" (LOCAL + GH200, 2-3 days, ~$3-5)

> Wire memory into debate loop. Gate G7.

**Utilization: 5.4 → 6.0/10 (+0.6)**

| Subsystem | Before | After | What Changes |
|---|---|---|---|
| LPDDR5X | 4/10 | 5/10 | Memory growing with each mission; consolidation running |
| Grace CPU | 5/10 | 5/10 | Stable (no new components) |
| NVLink-C2C | 2/10 | 3/10 | Regular pgvector reads during debate + post-mission writes |

| ID | Task | Agent | Effort | Parallel |
|----|------|-------|--------|----------|
| S10.1 | Wire episodic writes into debate loop (Scribe → memory after SITREP) (W7.5) | hekaton-swarm | M | Yes |
| S10.2 | Wire retrieval into Architect prompt (inject relevant past episodes) | hekaton-swarm | M | Yes |
| S10.3 | Wire retrieval into Auditor prompt (inject past failure patterns) | hekaton-ai | M | Yes |
| S10.4 | Add procedural tier: save known-good Sapper code templates | hekaton-ai | M | Yes |
| S10.5 | Add knowledge tier: save target fingerprints, calibration priors | hekaton-graph | S | Yes |
| S10.6 | **GH200 validation:** Run 5 missions of same type, verify quality ≥10% improvement (W7.6) | orchestrator | L | After S10.1-S10.5 |
| S10.7 | `/hekaton-gate review G7` — gate decision | orchestrator | S | After S10.6 |

**All of S10.1-S10.5 are parallel.** S10.6-S10.7 sequential after.

### Gate G7 Criteria

| Criterion | Target |
|-----------|--------|
| All 6 tiers write + read | < 100ms per operation |
| Episodic retrieval | Top-3 relevant for matching mission type |
| Semantic consolidation | ≥5 episodes → 1 useful abstraction |
| Quality improvement | ≥10% vs memoryless G5 baseline after 5 missions |

---

## Sprint 11: "Concurrent + Router Prep" (LOCAL, 3-4 days)

> Activate concurrent missions and build the hybrid router. No GPU spend.

**Utilization: 6.0 → 6.8/10 (+0.8)**

| Subsystem | Before | After | What Changes |
|---|---|---|---|
| LPDDR5X | 5/10 | 6/10 | KV swap activated for concurrent missions + router state |
| Grace CPU | 5/10 | 6/10 | Complexity scorer + concurrent executor pool (4 containers) |
| NVLink-C2C | 3/10 | 4/10 | KV swap traffic from concurrent missions |
| GPU Compute | 4/10 | 5/10 | 2 missions overlapping → ~40% SM utilization |
| Monitoring | 6/10 | 7/10 | Router metrics + concurrent mission dashboard |

| ID | Task | Agent | Effort | Parallel |
|----|------|-------|--------|----------|
| S11.1 | Write research/22-hybrid-llm-routing.md, ingest to Athenaeum | orchestrator | M | Yes |
| S11.2 | Build concurrent mission scheduler: 2-3 missions via asyncio (existing mission_queue.py) | hekaton-swarm | L | Yes |
| S11.3 | Validate KV swap under concurrent load locally (mock vLLM) | hekaton-hpc | M | After S11.2 |
| S11.4 | Build pre-warmed executor pool: 4 Docker containers on cores 8-31 | hekaton-swarm | M | Yes |
| S11.5 | Label 200 tasks from G3-G5 transcripts for complexity scoring | orchestrator | L | Yes |
| S11.6 | Build `router/` module: complexity scorer + LiteLLM wrapper + circuit-breaker (W8.2) | hekaton-swarm | L | Yes |
| S11.7 | Train complexity scorer on labeled dataset (W8.3) | hekaton-ai | M | After S11.5 |
| S11.8 | Local integration test: router → debate loop, mock API escalation | testing-engineer | M | After S11.6-S11.7 |

**Parallel:** S11.1-S11.6. Sequential: S11.7 after S11.5, S11.8 after S11.6-S11.7.

**Artifacts:** `router/` module. 200 labeled tasks. Concurrent scheduler. Executor pool.

---

## Sprint 12: "Router + Concurrent Validation" (GH200, 2-3 days, ~$8-12)

> Validate concurrent missions + hybrid router on real GPU. Gate G8.

**Utilization: 6.8 → 7.5/10 (+0.7)**

| Subsystem | Before | After | What Changes |
|---|---|---|---|
| LPDDR5X | 6/10 | 7/10 | Concurrent KV swap + router state + growing memory tiers |
| Grace CPU | 6/10 | 7/10 | Router + scorer + 4 executors + monitoring = 40+ cores |
| NVLink-C2C | 4/10 | 5/10 | Measured KV swap bandwidth under concurrent load |
| GPU Compute | 5/10 | 7/10 | 2-3 concurrent missions → 50-75% SM utilization |
| Monitoring | 7/10 | 8/10 | Full observability: GPU, memory, router, missions |

| ID | Task | Agent | Effort | Parallel |
|----|------|-------|--------|----------|
| S12.1 | **GH200 deploy:** 4 models + pgvector + router + concurrent scheduler + monitoring | orchestrator | M | — |
| S12.2 | Validate concurrent missions: 2-3 simultaneous, KV swap active | hekaton-hpc | L | After S12.1 |
| S12.3 | Measure NVLink-C2C bandwidth during concurrent debate | hekaton-hpc | S | With S12.2 |
| S12.4 | Run 10 missions with router active — measure API cost vs all-local (W8.5) | orchestrator | L | After S12.2 |
| S12.5 | Measure Grace CPU utilization across all subsystems | hekaton-hpc | S | With S12.4 |
| S12.6 | `/hekaton-gate review G8` — gate decision | orchestrator | S | After S12.4 |

### Gate G8 Criteria

| Criterion | Target |
|-----------|--------|
| Complexity scorer accuracy | ≥85% on held-out set |
| API cost reduction | ≥40% vs all-API baseline |
| Quality parity | ±10% of all-API baseline |
| Concurrent missions stable | 2-3 sustained without OOM or deadlock |
| GPU compute utilization | ≥50% average |

---

## Sprint 13: "Self-Improvement" (LOCAL + GH200, 3-4 days, ~$5-8)

> Prompt evolution scaffold. Gate G10. Target 8+/10.

**Utilization: 7.5 → 8.2/10 (+0.7)**

| Subsystem | Before | After | What Changes |
|---|---|---|---|
| LPDDR5X | 7/10 | 8/10 | Full 6-tier memory active, trajectory logs, prompt versions |
| Grace CPU | 7/10 | 8/10 | Trajectory analyser + prompt generator + staging runner |
| NVLink-C2C | 5/10 | 6/10 | Sustained bidirectional from all subsystems |
| GPU Compute | 7/10 | 7/10 | Unchanged (already concurrent) |
| Monitoring | 8/10 | 9/10 | Self-assessment metrics + prompt evolution tracking |

| ID | Task | Agent | Effort | Parallel |
|----|------|-------|--------|----------|
| S13.1 | Write research/23-self-improving-scaffolds.md, ingest to Athenaeum | orchestrator | M | Yes |
| S13.2 | Build `self_improve/` module: trajectory analyser (W10.1) | hekaton-ai | L | Yes |
| S13.3 | Build prompt generator: propose evolved prompts from failure patterns | hekaton-ai | L | After S13.2 |
| S13.4 | Build staging runner: 3-round sandbox test before promotion | hekaton-swarm | M | Yes |
| S13.5 | Wire trigger: fires when FAIL rate > 30% over 5 rounds (W10.2) | hekaton-swarm | S | After S13.2 |
| S13.6 | Test: inject known Sapper weakness, verify self-improvement catches it (W10.3) | hekaton-ai | M | After S13.3 |
| S13.7 | **GH200 validation:** Run 5 missions with self-improvement active (W10.4) | orchestrator | L | After S13.6 |
| S13.8 | `/hekaton-gate review G10` — gate decision | orchestrator | S | After S13.7 |

### Gate G10 Criteria

| Criterion | Target |
|-----------|--------|
| PASS rate improvement | ≥15% vs G5 50% baseline (i.e., ≥65%) |
| No production breakage | Zero staging→production failures |
| Evolved prompts git-versioned | Every promotion committed |
| Degenerate rejection | ≥95% of injected bad prompts rejected |

---

## Summary: Sprint Timeline

```
2026-03-20  Track 1 complete ── 3.6/10  G0-G5 PASS ($13.50)
            │
2026-03-21  S10-12 (LOCAL) ──── ~5.0/10 Prompt engine + offload + sandbox
            │
2026-03-22  S13 (LOCAL+GPU) ─── 6.0/10  Router built + G7 PASS ($10)
            │  ─── GATE G7 ✓ ───
            │
2026-03-24  S14 prep (LOCAL) ── 6.0/10  Calibration + API keys + test script
            │
2026-03-26  S14 GPU (GH200) ─── 7.5/10  Router validated + GATE G8
            │  ─── GATE G8 ───
            │
2026-03-30  S15 (LOCAL+GPU) ─── 8.2/10  Self-improvement + GATE G10
            │  ─── GATE G10 ───
```

**Track 2 progress:**
- **Completed:** G7 PASS (2026-03-22), G8 PASS (2026-03-23, Sprint 18). GPU spend: ~$15.40. Total: ~$28.90.
- **Remaining:** G10 (self-improvement)
- **Remaining GPU budget:** ~$5-10 (vs original $34-47 Track 2 estimate)
- **Research docs:** 21 ✓, 22 ✓, 25 ✓ written. 23 (self-improvement) remaining.
- **Remaining gates:** G10

---

## Budget

| Sprint | Type | Duration | GPU Cost | Cumulative |
|--------|------|----------|----------|------------|
| Track 1 (G0-G5) | Mixed | 4 days | $13.50 | $13.50 |
| Sprint 10-12 | LOCAL | 1 day | $0 | $13.50 |
| Sprint 13 (G7 validation) | LOCAL+GPU | 1 day | ~$10 | $23.50 |
| Sprint 16-18 (G8 validation) | LOCAL+GPU | 2 days | ~$5.40 | **$28.90** |
| Sprint ?? (G10) | LOCAL+GPU | 3-4 days | $5-8 | $34-37 |
| **Total** | | **~12 days** | **$34-37** | |

vs original budget of $87-115. Well under. G8 done at ~$29 — only G10 remains.

---

## Risk Register (Track 2)

| Risk | Impact | Prob | Sprint | Mitigation |
|------|--------|------|--------|------------|
| pgvector cold-start latency > 500ms | G7 FAIL | Low | S9 | Index tuning, IVFFlat → HNSW |
| Embedding model too slow on ARM | Quality drop | Med | S9 | ONNX Runtime with ARM optimizations; fallback to TF-IDF |
| Concurrent missions cause KV OOM | G8 FAIL | Med | S11-S12 | KV swap validated; stagger starts; HBM3e alerts |
| Router miscalibrates (sends complex to local) | Quality drop | Med | S11-S12 | Circuit-breaker auto-escalates; conservative threshold |
| Self-improvement promotes degenerate prompt | Regression | High | S13 | 3-round staging gate; Auditor approval; git rollback |
| Lambda/RunPod GPU unavailable | Schedule slip | Med | S9-S13 | 3 providers pre-configured (Lambda, RunPod, Vultr) |
| Memory retrieval adds latency to debate | Throughput drop | Low | S10 | Async prefetch; cache hot patterns in-context |

---

## Subsystem Activation Map

```
Subsystem     S8    S9    S10   G7    S11   S12   G8    S13   G10
──────────────────────────────────────────────────────────────────
HBM3e wts     9     9     9     9     9     9     9     9     9
HBM3e KV      7     7     7     7     7     8     8     8     8
LPDDR5X       2     4     5  ── 5 ──  6     7  ── 7 ──  8     8
Grace CPU     3     5     5  ── 5 ──  6     7  ── 7 ──  8     8
NVLink-C2C    0     2     3  ── 3 ──  4     5  ── 5 ──  6     6
GPU Compute   4     4     4  ── 4 ──  5     7  ── 7 ──  7     7
Executor      5     5     5  ── 5 ──  6     7  ── 7 ──  7     7
Monitoring    4     6     6  ── 6 ──  7     8  ── 8 ──  9     9
──────────────────────────────────────────────────────────────────
COMPOSITE     4.2   5.4   6.0  6.0   6.8   7.5  7.5   8.2   8.2
```

**Key insight:** The two biggest jumps are:
1. **Sprint 9 (+1.2)** — pgvector + embedding activates LPDDR5X and Grace CPU
2. **Sprint 11-12 (+1.5)** — concurrent missions activates GPU compute and NVLink

Everything else is incremental. The fastest path to 8/10 runs through these two unlocks.
