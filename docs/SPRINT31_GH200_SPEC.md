# Sprint 31: Formation E-TQ Validation + Hardware Optimization

> **Goal:** Validate the full production stack — Formation E-TQ (32B Sapper + TurboQuant KV compression + 32K context) with GH200 hardware optimizations. Every test answers a concrete question about what to ship.
> **Method:** A/B experiments + hardware benchmarks. Each phase proves or cuts a configuration.
> **Budget:** ~$12 (6 hrs @ $1.99/hr Lambda GH200)
> **Last GPU session:** Sprint 30 — Planning Swarm PROVEN, Speculative Sapper CUT, Intel Swarm CUT, Review Gate CUT, TurboQuant 5.33x compression PROVEN, 14B Sapper failed Pinball 0/19.

---

## Sprint 30 Results: What We Learned

| Finding | Result | Action for Sprint 31 |
|---------|--------|----------------------|
| Planning Swarm | PROVEN (+4 tasks, +2 PASS) | Ships as default, always ON |
| Speculative Sapper | CUT — degraded quality | Not tested again |
| Intel Swarm | CUT — same PASS, worse efficiency | Not tested again |
| Review Gate | CUT — too strict, blocked everything | Not tested again |
| Context 8K -> 12K | Single biggest win | Push to 32K with 32B Sapper |
| TurboQuant | 30/30 memory PASS, 5.33x compression, 7.03GB freed | Enable by default, validate quality |
| 14B Sapper on Pinball | 0/19 PASS — insufficient for complex frontend | 32B Sapper is the fix |
| vLLM 0.18.0 | V1 engine forced, --enforce-eager required for stability | Test CUDA graphs this sprint |

**Core insight:** Context is king. Simpler pipeline + more context beats complex features at 14B scale.
Formation E-TQ with 32B Sapper + 32K context is the hypothesis to prove.

---

## Phase 0: Deploy + Hardware Optimization (30 min)

Launch GH200, sync files, load Formation E-TQ (6 local models + Gemini Flash support).
Enable hardware optimizations that were blocked by stability issues in Sprint 30.

```bash
cp .env.example .env && source .env  # see .env.example
HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh $GH200_IP
```

**Hardware optimizations to enable:**

```bash
# 1. CUDA graphs — remove --enforce-eager from Sapper and Auditor vLLM containers
#    Sprint 30 needed --enforce-eager for stability. Test if it's still needed with vLLM 0.18.x.
#    Expected: 10-20% decode latency improvement.

# 2. KV offloading to LPDDR5X via NVLink-C2C
#    --kv-offloading-size 50  (50GB overflow to CPU LPDDR5X)
#    Enables 32K+ context windows on 32B Sapper without OOM.

# 3. CPU affinity for vLLM containers
#    --cpuset-cpus 32-71  (reserve cores 0-31 for orchestrator + ZMQ broker)
#    Reduces scheduling noise on orchestration threads.
```

**Gate:** 6/6 models healthy, VRAM < 78GB, all ports responding, CUDA graphs stable (no assertion errors in vLLM logs).

---

## Phase 1: TurboQuant Quality A/B (30 min)

**Question:** Does TQ-3bit KV compression maintain debate quality, or does lossy compression degrade reasoning?

**Experiment:**
- Mission: "Build a REST API for a bookstore with inventory, orders, and search"
- **Run A:** Formation E, FP16 KV (no TurboQuant)
- **Run B:** Formation E-TQ, 3-bit KV (TurboQuant enabled)
- Same mission, same Formation E models, only KV precision changes

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| PASS rate | Tasks PASS / total tasks, both runs |
| Auditor scores | Average per-round score, both runs |
| Rounds to PASS | Fewer = model needed less correction |
| VRAM delta | nvidia-smi peak VRAM during run |
| Throughput | Tokens/sec during Sapper inference |

**Gate:** PASS rate delta between Run A and Run B is < 5%.

**If fails (TQ degrades quality > 5%):** Increase TQ bits to 4-bit, re-test. If 4-bit still fails, disable TurboQuant and cap context at 16K.

---

## Phase 2: 32B Sapper Validation (30 min)

**Question:** Does 32B Sapper handle complex frontend tasks that 14B fails?

**Background:** Sprint 30 ran Pinball on 14B Sapper and got 0/19 tasks PASS. This is the exact mission that motivated Formation E's upgrade from 14B to 32B Sapper.

**Experiment:**
- Mission: "Build a pinball game with HTML5 Canvas: ball physics, flippers, bumpers, scoring, lives, sound"
- Run with 32B Sapper + 32K context + TurboQuant
- Formation E-TQ only (no baseline run — 14B result is the Sprint 30 baseline)

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Tasks PASS | X/8 PASS (Sprint 30 14B baseline: 0/8) |
| Physics tasks | Ball physics + flippers specifically (hardest subtasks) |
| Code quality | Auditor score on first attempt vs Sprint 30 R1 scores |
| Context usage | Did tasks use > 12K tokens? (validates 32K need) |

**Gate:** >= 3/8 tasks PASS (vs 0/19 at 14B in Sprint 30). Any PASS is an improvement; 3/8 confirms 32B is the right model.

**If fails (< 3/8):** 32B Sapper alone is not sufficient for complex frontend. Investigate: is it the model, the mission structure, or the context window? Document and stay with simpler missions.

---

## Phase 3: CUDA Graph Latency Benchmark (20 min)

**Question:** How much does removing --enforce-eager improve decode throughput? Is it worth the stability risk?

**Experiment:**
- Standardized prompt: 500 input tokens, 200 output tokens, temperature 0.0 (deterministic)
- Run 10 completions per model under each condition
- Measure: eager mode (--enforce-eager) vs graph mode (no flag)

**Models to benchmark:**
| Model | Port | Role |
|-------|------|------|
| Qwen2.5-Coder-32B AWQ | 8001 | Sapper (primary) |
| DeepSeek-R1-7B AWQ | 8002 | Auditor |
| Phi-4 14B AWQ | 8000 | Architect |
| Qwen2.5-7B AWQ | 8050 | Command |

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Eager tokens/sec | Average across 10 runs, per model |
| Graph tokens/sec | Average across 10 runs, per model |
| Speedup ratio | Graph / Eager, per model |
| Stability | Any CUDA assertion errors or OOM during graph compilation? |

**Gate:** >= 10% decode throughput improvement with CUDA graphs, no stability failures.

**If fails (< 10% improvement or stability issues):** Re-enable --enforce-eager for affected models. Document which models benefit from graph mode and which require eager.

---

## Phase 4: Memory A/B (30 min)

**Question:** Does 6-tier episodic memory improve later-task quality in a dependency-heavy project?

**Background:** This is a direct redo of Sprint 30 Phase 6, which was run under time pressure and may not have had a clean result. 32B Sapper may make memory impact clearer.

**Experiment:**
- Mission: "Build a chat application with WebSocket, message history, user presence, and tests" (8 tasks, strong deps)
- **Run A:** `HEKATON_SKIP_MEMORY=1` — stateless, each task gets no context from prior tasks
- **Run B:** Memory ON — 6-tier retrieval + episode writing after each task

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Tasks 5-8 PASS rate | These depend on Tasks 1-4 being done correctly |
| Repeated errors | Same error pattern appearing in multiple tasks? |
| Total project PASS | Tasks_passed / 8 |
| Episode recall | Did memory retrieve relevant episodes? (inspect logs) |

**Gate:** Memory-ON run PASSes at least 1 more task in the 5-8 range than Memory-OFF run.

**If fails:** Disable memory injection by default, keep it as opt-in. Investigate whether episodic content is actually being injected into Sapper context.

---

## Phase 5: Model Swap Matrix (45 min)

**Question:** Are the current Formation E model-role assignments optimal, or can a different configuration produce better results?

**All 4 swaps run the same mission:**
- Mission: "Build a CLI task tracker with add, remove, list, filter, JSON persistence"
- This is medium difficulty (Sprint 30 baseline mission) — fast enough for 4 runs

**Configurations:**

| Swap | Sapper | Auditor | Architect | Notes |
|------|--------|---------|-----------|-------|
| **A (baseline)** | Qwen-Coder-32B (8001) | DeepSeek-R1-7B (8002) | Phi-4-14B (8000) | Current Formation E defaults |
| **B (role reversal)** | DeepSeek-R1-7B (8002) | Qwen-Coder-14B (8001 → swap) | Phi-4-14B (8000) | Does R1-7B reason-code outperform? |
| **C (newer architect)** | Qwen-Coder-32B (8001) | DeepSeek-R1-7B (8002) | Qwen3-8B (8000 → swap) | Qwen3-8B vs Phi-4-14B for planning |
| **D (general reviewer)** | Qwen-Coder-32B (8001) | Phi-4-14B (8002 → swap) | Phi-4-14B (8000) | Phi-4 general reasoning as Auditor |

**Metrics per swap:**
| Metric | How to Measure |
|--------|---------------|
| PASS rate | X/total tasks |
| Avg Auditor score | Quality of review |
| Rounds to PASS | Efficiency |
| Wall clock | Total run time |

**Gate:** If any swap improves PASS rate by >= 20% over Swap A baseline, adopt it as the new Formation E default.

**Note:** Swap B requires loading R1-7B on port 8001 or using role-routing config. Plan model port assignments before starting Phase 5.

---

## Phase 6: Router Strategy A/B (30 min)

**Question:** Which hybrid routing strategy maximizes PASS rate per dollar spent on Gemini escalation?

**Background:** Formation E supports Gemini Flash escalation when local models are stuck. The router has three strategies. Sprint 30 did not test router strategies — this is new ground.

**Experiment:**
- Mission: "Build a REST API for a bookstore with inventory, orders, and search" (same as Phase 1)
- Run the same mission with 3 router strategies:

| Strategy | Behavior | Expected cost |
|----------|----------|---------------|
| **confidence-first** (default) | Escalate to Gemini when local confidence < threshold | Medium API cost |
| **quality-first** | Escalate early on complex tasks for max PASS | High API cost |
| **cost-first** | Stay local unless PASS is unreachable after N rounds | Low API cost |

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| PASS rate | X/total tasks per strategy |
| API cost | Gemini tokens consumed per strategy |
| PASS per dollar | PASS rate / API cost (efficiency) |
| Escalation count | How often did each strategy escalate? |

**Gate:** Identify which strategy produces the best PASS-per-dollar ratio. No hard pass/fail — this is discovery.

**Expected outcome:** quality-first wins on PASS rate, cost-first wins on efficiency, confidence-first lands in between. We want to know if quality-first is worth the API cost.

---

## Phase 7: Context Window Scaling (30 min)

**Question:** What is the optimal context window for debate quality? Does 32K meaningfully improve over 16K?

**Background:** Sprint 30's biggest single win was 8K -> 12K context. With TurboQuant freeing 7GB, we can push further. But there's diminishing returns and VRAM cost to consider.

**Experiment:**
- Mission: "Build a URL shortener with analytics, rate limiting, and expiry" (multi-task, needs architectural coherence)
- Run 4 times at different max_model_len settings: 8K, 16K, 24K, 32K
- TurboQuant enabled for all runs (enables 32K without OOM)

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| PASS rate | Tasks PASS / total per context level |
| Score distribution | Auditor avg score per context level |
| OOM events | Any out-of-memory during run? |
| VRAM peak | nvidia-smi peak during run, per level |
| Context utilization | Did tasks actually use the extra tokens? (log context_length per call) |

**Gate:** Identify the sweet spot — the context level where PASS rate stops improving. Document the full curve.

**Expected outcome:** 8K < 16K < 24K with diminishing returns at 32K. If 16K matches 32K, stay at 16K and save VRAM.

---

## Phase 8: Prompt Tier A/B (20 min)

**Question:** Do large prompts (more detail, more examples) help or hurt at 32B scale?

**Background:** Config has 3 prompt tiers per role (small, medium, large). Small/medium were designed for 3B-7B models, large for 14B+. At 32B, the model may not need heavy instruction — it may produce better output with less scaffolding.

**Experiment:**
- Mission: "Build a CLI task tracker with add, remove, list, filter, JSON persistence" (same as Phase 5)
- Run A: Large prompt tier for all roles
- Run B: Medium prompt tier for all roles
- Same 32B Sapper, same Formation E-TQ

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| PASS rate | X/total tasks per tier |
| Avg score | Auditor quality per tier |
| Token usage | Input tokens per task (medium saves tokens) |
| Wall clock | Medium may be faster due to shorter prompts |

**Gate:** If medium prompt tier matches or exceeds large on PASS rate, switch to medium by default (saves context budget for actual code).

---

## Phase 9: OPRO Evolution Trigger (30 min)

**Question:** Does MetaEval + OPRO prompt mutation produce measurable PASS rate improvement over 10 sequential missions?

**Background:** G10 PASS showed OPRO improves PASS rate +20% (20% -> 40%) in controlled conditions. Sprint 30 did not include an OPRO run. Sprint 31 validates it under Formation E-TQ conditions.

**Experiment:**
- Run 10 sequential missions (varied difficulty, same stack)
- MetaEval active — records per-task outcome for OPRO input
- OPRO auto-triggers when rolling 5-mission PASS rate < 40%
- Record prompt mutations applied

**Missions (10 varied tasks):**
1. "Write a Python function to parse CSV and compute column statistics"
2. "Build a REST endpoint that validates and stores user email preferences"
3. "Implement a retry decorator with exponential backoff and jitter"
4. "Create a CLI tool that diffs two JSON files and reports changes"
5. "Write a SQL query builder class with SELECT, WHERE, JOIN, ORDER BY"
6. "Build a simple WebSocket echo server with connection tracking"
7. "Implement an LRU cache with TTL expiry and stats"
8. "Create a file watcher that triggers callbacks on change/create/delete"
9. "Write a rate limiter middleware for FastAPI"
10. "Build a config loader that supports YAML, TOML, and env var overrides"

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Missions 1-5 PASS rate | Baseline window |
| Mutations triggered | How many OPRO evolutions fired? |
| Missions 6-10 PASS rate | Post-evolution window |
| Improvement delta | (Missions 6-10 PASS) - (Missions 1-5 PASS) |

**Gate:** OPRO improves PASS rate by >= 10% in the post-evolution window vs pre-evolution window.

**If fails:** Disable OPRO auto-trigger by default; keep as manual-only feature. Investigate if the mutation signal is too weak at 32B scale.

---

## Phase 10: KV Offload Stress Test (20 min)

**Question:** Can NVLink-C2C KV offload extend effective context beyond 32K without OOM or unacceptable latency?

**Background:** GH200 has NVLink-C2C connecting the Grace CPU (with 480GB LPDDR5X) to the H100 GPU. KV cache can overflow to CPU memory. This is unique to GH200 — not possible on standard GPU servers.

**Experiment:**
- Target: 32B Sapper (port 8001) with --kv-offloading-size 50
- Run same mission at 48K context, then 64K context
- Mission: "Build a blog API with SQLite, user auth, CRUD posts, markdown rendering, and tests"

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| 48K run | OOM? Completes? |
| 64K run | OOM? Completes? |
| Latency at 48K | Tokens/sec vs 32K baseline |
| Latency at 64K | Tokens/sec vs 32K baseline |
| KV offload active | Verify CPU LPDDR5X bandwidth in nvidia-smi |

**Gate:** 48K context runs without OOM and with latency < 2x vs 32K baseline.

**If fails (OOM at 48K):** Lower --kv-offloading-size or reduce batch size. If latency > 2x, cap at 32K — CPU bandwidth is the bottleneck.

---

## Phase 11: Full Orchestra — Pinball Redux (45 min)

**Everything proven from Phases 1-10 combined.** This is the sprint finale.

**Configuration:**
| Setting | Value | Source |
|---------|-------|--------|
| Formation | E-TQ | Default |
| Sapper | 32B Qwen-Coder | Phase 2 validates |
| Context | 32K (or sweet spot from Phase 7) | Phase 7 |
| TurboQuant | ON (3-bit KV) | Phase 1 validates |
| CUDA graphs | ON (if Phase 3 passes) | Phase 3 |
| KV offload | ON (if Phase 10 passes) | Phase 10 |
| Planning Swarm | ON | Sprint 30 PROVEN |
| Memory | ON (if Phase 4 passes) | Phase 4 |
| Router strategy | Best from Phase 6 | Phase 6 |
| Prompt tier | Best from Phase 8 | Phase 8 |
| OPRO | ON (if Phase 9 passes) | Phase 9 |

**Mission:** Pinball Challenge
> "Build a pinball game with HTML5 Canvas: ball physics, flippers, bumpers, scoring, lives, sound"

This is the exact mission that got 0/19 at 14B in Sprint 30. With 32B Sapper and the full proven stack, this is the stress test that validates the whole sprint.

**Target:** >= 6/8 tasks PASS.

**Fallback targets:**
- >= 3/8 PASS: 32B is better but more work needed
- >= 1/8 PASS: Any PASS validates 32B > 14B on this mission
- 0/8 PASS: Analyze bottleneck — is it model, context, or mission structure?

---

## Phase 12: Teardown + Report (10 min)

- Collect all results (PASS rates, scores, latency measurements)
- VRAM snapshot: nvidia-smi at teardown
- Write comparative report: Sprint 30 vs Sprint 31 deltas
- Terminate instance

---

## Time Budget

| Phase | Duration | What |
|-------|----------|------|
| 0: Deploy + HW Opts | 30 min | Load 6 models, enable CUDA graphs + KV offload |
| 1: TQ Quality A/B | 30 min | FP16 vs TQ-3bit quality comparison |
| 2: 32B Sapper Validation | 30 min | Pinball at 32B (Sprint 30 0/19 baseline) |
| 3: CUDA Graph Latency | 20 min | Eager vs graph throughput benchmark |
| 4: Memory A/B | 30 min | Stateless vs 6-tier on dependency chain |
| 5: Model Swap Matrix | 45 min | 4 role configurations, same mission |
| 6: Router Strategy A/B | 30 min | 3 strategies, PASS-per-dollar |
| 7: Context Scaling | 30 min | 8K / 16K / 24K / 32K curve |
| 8: Prompt Tier A/B | 20 min | Large vs Medium prompt tiers |
| 9: OPRO Evolution | 30 min | 10-mission auto-evolution run |
| 10: KV Offload Stress | 20 min | 48K / 64K context with NVLink-C2C |
| 11: Full Orchestra Pinball | 45 min | Everything proven, Pinball target 6/8 |
| 12: Teardown + Report | 10 min | Collect results, terminate instance |
| **Total** | **~5.5 hrs** | **~$11** |

---

## Success Criteria

Each phase proves, tunes, or cuts a configuration decision:

| Phase | Gate | If Fails |
|-------|------|----------|
| 0: Deploy | 6/6 healthy, VRAM < 78GB | Debug model loading; check vLLM 0.18 flags |
| 1: TQ Quality | PASS delta < 5% vs FP16 | Increase to 4-bit TQ; if still fails, disable TQ |
| 2: 32B Sapper | >= 3/8 Pinball tasks PASS | Stay with 14B on simpler missions; investigate task structure |
| 3: CUDA Graphs | >= 10% throughput improvement | Keep --enforce-eager; document per-model stability |
| 4: Memory | >= 1 more PASS on tasks 5-8 | Disable by default; keep as opt-in |
| 5: Model Swaps | Any swap >= 20% improvement | Keep current Formation E assignments |
| 6: Router | Identify optimal strategy | Default to confidence-first |
| 7: Context Scaling | Find sweet spot (no hard fail) | Document curve; default to identified sweet spot |
| 8: Prompt Tiers | If medium >= large, use medium | Keep large prompts |
| 9: OPRO | >= 10% improvement post-evolution | Disable auto-trigger; manual-only |
| 10: KV Offload | 48K no OOM, latency < 2x | Cap context at 32K |
| 11: Full Orchestra | >= 6/8 Pinball PASS | Analyze bottleneck phase-by-phase |

**Sprint 31 overall pass:** If Formation E-TQ with 32B Sapper and 32K context achieves >= 6/8 on Pinball, sprint is COMPLETE and Formation E-TQ ships as the production default.

---

## Implementation: Feature Toggle Reference

All experiments use env vars to toggle features. Establish this before Phase 0:

```bash
# Baseline (most features OFF, only proven Sprint 30 features ON)
HEKATON_SKIP_MEMORY=1 \
HEKATON_SKIP_OPRO=1 \
python3 war-room-gh200/zmq_broker/project_runner.py --goal "..." --vllm-host localhost --max-context 8192

# Full Formation E-TQ (all features)
HEKATON_FORMATION=heavy-hitter-tq \
python3 war-room-gh200/zmq_broker/project_runner.py --goal "..." --vllm-host localhost --max-context 32768

# TQ quality A/B (Phase 1)
# Run A: FP16 KV
HEKATON_DISABLE_TURBO_QUANT=1 python3 war-room-gh200/zmq_broker/project_runner.py ...
# Run B: TQ 3-bit KV (default Formation E-TQ)
python3 war-room-gh200/zmq_broker/project_runner.py ...

# Memory A/B (Phase 4)
HEKATON_SKIP_MEMORY=1 python3 ...   # Run A: stateless
python3 ...                          # Run B: memory ON

# Context scaling (Phase 7)
python3 ... --max-context 8192
python3 ... --max-context 16384
python3 ... --max-context 24576
python3 ... --max-context 32768
```

**TODO before GH200:** Verify `HEKATON_DISABLE_TURBO_QUANT` env var is wired into runner.py. Verify `--max-context` flag propagates to vLLM serve call. Add `HEKATON_SKIP_OPRO` guard to MetaEval trigger.

---

## Formation E-TQ Reference

| Agent | Model | Port | Context | Role |
|-------|-------|------|---------|------|
| architect | Phi-4 14B AWQ | 8000 | 8192 | Task planning |
| sapper | Qwen2.5-Coder-32B AWQ | 8001 | 32768 | Primary coder |
| auditor | DeepSeek-R1-7B AWQ | 8002 | 8192 | Code review |
| sapper_2 | Qwen2.5-Coder-14B AWQ | 8010 | 8192 | Secondary (on-demand) |
| auditor_2 | DeepSeek-R1-7B AWQ | 8011 | 4096 | Integration review |
| researcher | Qwen2.5-3B AWQ | 8060 | 4096 | Pre-query |
| command | Qwen2.5-7B AWQ | 8050 | 4096 | Task routing |
| gemini-flash | Gemini 2.5 Flash (API) | — | 1M | Escalation target |

**TurboQuant settings (32B Sapper):**
- KV precision: 3-bit
- Compression ratio: 5.33x
- VRAM freed: ~7GB
- Enables 32K context without exceeding 78GB VRAM budget
