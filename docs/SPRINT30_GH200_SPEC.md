# Sprint 30: GH200 Advanced Feature Validation

> **Goal:** Prove that Hekaton's advanced features produce measurable quality improvements on real GPU hardware — not just that they don't crash.
> **Method:** A/B experiments. Each feature tested ON vs OFF against the same mission.
> **Budget:** ~$10 (4 hrs @ $2.49/hr Lambda)
> **Last GPU session:** Sprint 26 (basic Formation D, no planning swarm, no intel swarm, no review gate, no speculative sapper, no model pool)

---

## Philosophy Change

**Old plan:** "Do models load? Do benchmarks pass?" — answers yes/no.
**New plan:** "Does each feature measurably improve outcomes?" — answers by how much.

Every advanced feature gets an A/B test:
- **A (baseline):** Feature OFF — simple debate loop only
- **B (treatment):** Feature ON — full orchestra
- Same mission, same models, compare PASS rate + quality

---

## Phase 0: Deploy (20 min)

Launch GH200, sync files, load Formation E (6 models + Gemini support).

```bash
cp .env.example .env && source .env  # see .env.example
HEKATON_FORMATION=heavy-hitter ./scripts/gh200-deploy.sh $GH200_IP
```

**Gate:** 6/6 models healthy, VRAM < 82GB, all ports responding.

---

## Phase 1: Planning Swarm A/B (30 min)

**Question:** Does the Planning Swarm produce better project decomposition than single-shot Architect?

**Experiment:**
- Mission: "Build a blog API with SQLite, user auth, CRUD posts, markdown rendering, and tests"
- **Run A:** `HEKATON_SKIP_PLANNING_SWARM=1` — single Architect call, no Gemini research
- **Run B:** Planning Swarm ON — 10 Gemini DISCOVER + multi-round DEBATE + SCAFFOLD

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Task count | How many tasks does Architect produce? (more = better decomposition) |
| Skeleton quality | Does scaffold produce compilable stubs? |
| Final PASS rate | How many tasks PASS in each run? |
| Total rounds | Fewer total rounds = better starting point |

**Gate:** Planning Swarm produces >= 2 more tasks AND >= 1 more PASS than baseline.

---

## Phase 2: Speculative Dual-Sapper A/B (30 min)

**Question:** Does racing two Sappers on retry rounds produce PASS faster?

**Experiment:**
- Mission: "Build a CLI task tracker with add/remove/list/filter and JSON persistence" (medium difficulty — will need retries)
- **Run A:** Single Sapper only (disable speculative by removing sapper_2 from on_demand_ctx)
- **Run B:** Speculative Dual-Sapper ON — both 32B and 14B race on round 2+

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Rounds to PASS | Fewer = speculative helps |
| Which Sapper wins | Does 32B or 14B produce the PASS? (tells us if 14B is competitive) |
| Wall clock time | Is speculative actually faster despite 2x inference? |

**Gate:** Speculative reduces average rounds-to-PASS by >= 1.

---

## Phase 3: Intel Swarm A/B (30 min)

**Question:** Does pre-task intelligence briefing improve first-round code quality?

**Experiment:**
- Mission: "Build a REST API for a bookstore with inventory, orders, and search" (multi-task, 5+ tasks)
- **Run A:** Intel Swarm OFF — Sapper gets only task description
- **Run B:** Intel Swarm ON — 5 agents brief Sapper before coding

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Round-1 PASS rate | Does Sapper PASS on first attempt more often with briefs? |
| Auditor score R1 | Average first-round Auditor score (higher = better starting quality) |
| Brief content | Are the 5 briefs actually useful? (inspect raw output) |

**Gate:** Intel Swarm improves round-1 Auditor score by >= 0.1 average.

---

## Phase 4: Review Gate A/B (30 min)

**Question:** Does 6-model consensus catch bugs that the Auditor misses?

**Experiment:**
- Mission: "Build a URL shortener with analytics, rate limiting, and expiry" (has subtle bugs to catch)
- **Run A:** Review Gate OFF — Auditor PASS is final
- **Run B:** Review Gate ON — 6-model consensus after Auditor PASS

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| BLOCK rate | How often does review gate BLOCK a submission the Auditor PASSed? |
| Resubmission success | After REQUEST_CHANGES, does the fix actually improve? |
| Final code quality | Manual inspection: which run's code is better? |

**Gate:** Review Gate BLOCKs at least 1 false-positive Auditor PASS across all tasks.

---

## Phase 5: Model Pool A/B (20 min)

**Question:** Does dynamic role→model routing improve GPU utilization without degrading quality?

**Experiment:**
- Mission: Same bookstore API from Phase 3
- **Run A:** Static routing (Formation D style — fixed persona→port)
- **Run B:** Pool routing (ModelPool — dynamic affinity-based routing)

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| GPU utilization % | nvidia-smi sampling every 5s during run |
| Wall clock time | Faster = better utilization of idle models |
| PASS rate | Same or better = pool doesn't degrade quality |

**Gate:** Pool routing achieves >= 20% higher GPU utilization with no quality drop.

---

## Phase 6: Cross-Task Memory A/B (20 min)

**Question:** Does learning from task N improve task N+1 in the same project?

**Experiment:**
- Mission: "Build a chat application with WebSocket, message history, user presence, and tests" (8 tasks, strong dependencies)
- **Run A:** Memory OFF — each task starts fresh
- **Run B:** Memory ON — patterns from completed tasks feed into next task's context

**Metrics:**
| Metric | How to Measure |
|--------|---------------|
| Later-task PASS rate | Tasks 5-8 PASS rate (strongly dependent on earlier tasks) |
| Repeated errors | Does the same error pattern appear twice? (memory should prevent) |
| Total project PASS | Overall tasks_passed / tasks_total |

**Gate:** Memory improves PASS rate on tasks 5-8 by >= 1 task.

---

## Phase 7: Full Orchestra — Pinball Challenge (45 min)

**Everything ON.** Planning Swarm + Intel Swarm + Speculative Dual-Sapper + Review Gate + Model Pool + Memory. All features proved individually, now combined.

- Mission: Pinball Challenge (8-task Node.js game)
- Formation E "Heavy Hitter" (32B Sapper + 14B Sapper_2)
- All advanced features enabled

**Target:** >= 6/8 tasks PASS (with all features ON, this should be achievable).

---

## Phase 8: Teardown + Report (10 min)

Collect all results, terminate instance, write comparative report.

---

## Time Budget

| Phase | Duration | What |
|-------|----------|------|
| 0: Deploy | 20 min | Load 6 models |
| 1: Planning Swarm A/B | 30 min | 2 runs same mission |
| 2: Speculative Sapper A/B | 30 min | 2 runs same mission |
| 3: Intel Swarm A/B | 30 min | 2 runs same mission |
| 4: Review Gate A/B | 30 min | 2 runs same mission |
| 5: Model Pool A/B | 20 min | 2 runs same mission |
| 6: Memory A/B | 20 min | 2 runs same mission |
| 7: Full Orchestra Pinball | 45 min | 1 run, everything ON |
| 8: Teardown | 10 min | Collect + terminate |
| **Total** | **~3.9 hrs** | **~$9.70** |

---

## Success Criteria

Each feature must prove its value or get cut:

| Feature | A/B Gate | If Fails |
|---------|----------|----------|
| Planning Swarm | >= 2 more tasks + 1 more PASS | Revert to single Architect |
| Speculative Sapper | >= 1 fewer round to PASS | Disable speculative, single Sapper only |
| Intel Swarm | >= 0.1 higher R1 score | Remove intel phase, save time |
| Review Gate | >= 1 BLOCK of false Auditor PASS | Remove review gate, trust Auditor alone |
| Model Pool | >= 20% better GPU util, no quality drop | Keep static routing |
| Cross-Task Memory | >= 1 more PASS on tasks 5-8 | Disable memory injection |

**If >= 4/6 features prove value:** SHIP the full orchestra for Sprint 31 endurance.
**If < 4/6:** Strip to proven features only, re-run benchmarks.

---

## Implementation: A/B Test Runner

Each experiment uses project_runner.py with env vars to toggle features:

```bash
# Baseline (all features OFF)
HEKATON_SKIP_PLANNING_SWARM=1 \
HEKATON_SKIP_INTEL_SWARM=1 \
HEKATON_SKIP_REVIEW_GATE=1 \
HEKATON_SKIP_SPECULATIVE=1 \
HEKATON_SKIP_MEMORY=1 \
python3 war-room-gh200/zmq_broker/project_runner.py --goal "..." --vllm-host localhost

# Treatment (specific feature ON, rest OFF)
HEKATON_SKIP_INTEL_SWARM=1 \
HEKATON_SKIP_REVIEW_GATE=1 \
HEKATON_SKIP_SPECULATIVE=1 \
HEKATON_SKIP_MEMORY=1 \
python3 war-room-gh200/zmq_broker/project_runner.py --goal "..." --vllm-host localhost
# ^ Planning Swarm is ON (not skipped)
```

**TODO before GH200:** Wire the `HEKATON_SKIP_*` env vars into project_runner.py and runner.py so each feature can be individually toggled. This enables clean A/B testing.
