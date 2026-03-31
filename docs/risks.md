# Hekaton Risk Register & Belief Tracker

> Extracted from `spec.md` for V11 compliance. Updated at every gate review.

---

## Belief Tracker

Start from priors, update with evidence at every gate review.

### Track 1: War Room Baseline

| Belief | Prior | G0 ✓ | G1 ✓ | G2 ✓ | G3 | G4 | G5 |
|--------|-------|------|------|------|----|----|-----|
| H1: Inference loads 4 models | 0.90 | — | — | ___ | — | — | — |
| H2: ZMQ microsecond latency | 0.95 | ___ | ___ | ___ | — | — | — |
| H3: Debate improves quality | 0.70 | — | — | — | **0.85** | — | — |
| H4: 1hr build endurance stable | 0.60 | — | — | — | — | ___ | ___ |
| H4a: GH200 utilization >50% (LPDDR5X + Grace + NVLink) | 0.40 | — | — | — | — | ___ | ___ |
| **Track 1 viable** | **0.36** | ___ | ___ | ___ | **0.44** | ___ | ___ |

### Track 2: Composite Enhancement (start after G5)

| Belief | Prior | G6 | G7 | G8 | G10 |
|--------|-------|----|----|----|----|
| H5: SGLang KV reuse ≥20% | 0.80 | DEFERRED | — | — | — |
| H6: Memory improves quality | 0.75 | — | **0.75 ✓** | — | — |
| H7: Router saves ≥40% API cost | 0.70 | — | — | **0.70 ✓** | — |
| H8: Self-improve raises PASS rate ≥15% | 0.55 | — | — | — | ___ |
| **Track 2 viable (given T1 pass)** | **0.23** | — | **0.23** | **~0.55** | ___ |

> **H3 resolved at G3 (0.70→0.85).** Debate produces grounded, target-specific output with 0% FPR.
> **H4 redefined (2026-03-20):** Was "24hr binary analysis stable." Now "1hr build endurance, ≥50% PASS."
> **H6 confirmed at G7 (0.75→0.75).** Memory +14% PASS rate, +0.10 avg score. Weakly confirmed — benefit concentrated on Python tasks, 1/7 regression observed.
> **H7 confirmed at G8 (0.70→0.70).** Router achieved 98.9% cost savings (target ≥40%), 100% routing accuracy, 80% PASS rate. Strongly confirmed — all simple tasks correctly routed local.
> **H8 is the Track 2 critical unknown.** Self-improvement stability is hard to predict.

---

## Constraint Map

The bottleneck shifts per phase. Optimizing non-constraints is waste.

| Phase | Constraint | Exploit | Subordinate |
|-------|-----------|---------|-------------|
| **W0** | asyncio event-loop hygiene | Use `zmq.asyncio` exclusively | Don't optimize until correctness proven |
| **W1** | LLM output format consistency | System prompt engineering first | Don't optimize latency until format stable |
| **W2** | Lambda Labs compute cost ($) | Pre-write ALL code locally; single session | No exploration on GH200 |
| **W3** | Auditor prompt calibration | Calibrate on synthetic before real target | Don't run hard targets until calibration passes |
| **W4** | GH200 kernel tuning + code-execute-verify | Apply research/31 tuning BEFORE models; validate executor | Don't run full build until component smoke tests pass |
| **W5** | Monitoring + FP8 KV decision | Launch monitoring stack; lock config from G4 findings | No endurance without real-time HBM3e/LPDDR5X/NVLink metrics |
| **W6** | SGLang multi-model API parity | Identical request vLLM vs SGLang | Don't switch until ≥20% or stay |
| **W7** | pgvector cold-start | Seed 50 synthetic mission histories first | Don't gate retrieval quality until ≥50 episodes |
| **W8** | Router calibration dataset quality | 200 labeled (task, complexity) pairs | Don't deploy until accuracy ≥ 85% |
| **W10** | Prompt evolution stability | Sandbox in staging; gate before promoting | Never promote without Auditor validation |

---

## Risk Register

*P: L=Low(<20%), M=Medium(20-50%), H=High(>50%)*

### Track 1 Risks (War Room)

| # | Risk | Impact | P | Gate | Mitigation |
|---|------|--------|---|------|------------|
| R1 | Inference engine OOM loading all 3 models | High | L | G2 | Fallback: Llama-3-8B instead of 70B (saves ~35GB). 3-model config uses 91.4% HBM3e — lower risk than old 4-model. |
| R2 | Auditor never issues PASS (infinite loop) | High | M | G1/G3 | `max_rounds` timeout; tune Auditor temperature |
| R3 | Auditor always issues PASS (debate is theater) | High | M | G3 | Inject known-bad Sapper output; must reject |
| R4 | ZMQ `ipc://` unavailable on cloud | Medium | L | G2 | Fallback: `tcp://localhost` (~0.1ms overhead) |
| R5 | LLM output breaks PASS/FAIL parser | High | M | G1 | `guided_json` grammar constraints on inference engine |
| R6 | asyncio blocks on LLM timeout | Medium | M | W1 | `asyncio.wait_for()` wrapper on all LLM calls |
| R7 | GH200 sold out (Lambda Labs) | Medium | M | G2 | Vultr GH200 + RunPod configs pre-written |
| R8 | SITREP quality unmeasurable (no ground truth) | Medium | H | G3 | Human review at G3; eval-LLM scoring at G5 |
| R9 | asyncio memory leak over 24hr | High | M | G5 | `tracemalloc` profiling at G4 |
| R10 | gRPC too slow for large payloads (>100MB) | Medium | L | G4 | Pre-compress; chunked streaming |

### Track 2 Risks (Composite Enhancement)

| # | Risk | Impact | P | Gate | Mitigation |
|---|------|--------|---|------|------------|
| R11 | SGLang multi-model serving unstable on GH200 | High | M | G6 | Benchmark in isolation; keep vLLM as fallback |
| R12 | ~~Memory system cold-start degrades quality~~ | ~~Medium~~ | — | G7 | **MITIGATED (G7 PASS):** 76 episodes seeded, structured lessons working |
| R13 | ~~Memory promotion thrashing (episodic→semantic oscillates)~~ | ~~Medium~~ | — | G7 | **NOT OBSERVED (G7 PASS):** No oscillation in 75 missions |
| R19 | Memory retrieval noise on dissimilar tasks | Medium | M | G8+ | PASS-only filter helps; raise min_similarity if regression >15%. 1/7 regression in G7 v5 |
| R14 | ~~Hybrid router miscalibration~~ | ~~High~~ | — | G8 | **MITIGATED (G8 PASS):** 100% routing accuracy on 5 missions. Simple tasks correctly routed local. |
| R15 | Self-improvement loop breaks production prompts | High | M | G10 | Staging environment; Auditor approval; git versioned |
| R16 | pgvector scale limit hit (>50M vectors) | Low | L | G7+ | Monitor growth; plan Qdrant migration at 40M |
| R17 | LiteLLM provider API key rotation breaks router | Medium | M | G8+ | Centralise secrets; health check before every mission |
| R18 | Self-improved prompts leak sensitive mission context | High | L | G10 | Scrub memory references; security review at G10 |

### GH200 Optimization Risks (updated 2026-03-23)

| # | Risk | Impact | P | Gate | Mitigation |
|---|------|--------|---|------|------------|
| R23 | FP8 KV cache crashed at G3 — incompatible with AWQ-INT4 + float16 | High | — | G4 | **DEFERRED** — not needed with 3-model config (~8.4 GiB headroom). Revisit if headroom shrinks. |
| R24 | ~~16K contexts cause OOM~~ | — | — | G4 | **RESOLVED** — 4096 max_model_len used in Sprint 17. 8K-16K not needed for code-execute-verify. |
| R25 | NUMA balancing steals HBM3e for Python processes | High | H | G4 | W4.1: `sysctl -w kernel.numa_balancing=0` in deploy script. **CONFIRMED risk from G5 v1** |
| R26 | ~~LPDDR5X swap latency disrupts debate round timing~~ | — | — | G4 | **RESOLVED** — `--swap-space` removed in v0.18.0. No LPDDR5X swap in 3-model config. |
| R27 | Prefix caching hit rate low (unique prompts per round) | Low | M | G4 | W4.15: measure via vLLM /metrics. System prompt prefix should cache |
| R28 | Docker executor containers leak on Grace CPU | Medium | M | G5 | W5.5: monitor `docker ps -a` count during endurance. Add cleanup in sandbox.py |
| R29 | Monitoring stack competes with executor for Grace CPU cores | Low | L | G5 | Separate core ranges: executor 8-15, monitoring 64-68. No overlap |
| R30 | Workspace git repos accumulate, exhaust LPDDR5X | Low | L | G5 | Each workspace ~10-50MB. 50 builds = ~2.5GB. 480GB LPDDR5X has massive headroom |
| R31 | ~~FP8 KV + AWQ-INT4 + prefix caching interaction unknown~~ | — | — | G4 | **DEFERRED** — FP8 KV not used. Prefix caching works alone (25-71% hit rates at G4). |
| R32 | ~~Config files not deployed to GH200 (router.yaml missing)~~ | — | — | G8 | **RESOLVED (Sprint 18):** Config files verified present in preflight. SCP deployment confirmed. |
| R33 | vLLM breaking changes across versions (--cpu-offload-gb, --swap-space) | High | M | G8+ | **NEW (Sprint 17):** Pin vLLM version in war-room.yaml. Test flag compatibility before GPU sessions. Document all breaking changes in memory. |
