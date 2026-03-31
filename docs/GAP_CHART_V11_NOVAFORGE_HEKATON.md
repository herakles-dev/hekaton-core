# V11 → Nova Forge → Hekaton: Capability Gap Chart

> Live tracker. Updated at every gate review.
> Last updated: 2026-03-27 (post-Sprint 29, adversarial review complete, SHIP IT)

---

## Legend

| Symbol | Meaning |
|--------|---------|
| **FULL** | Feature-complete, validated on hardware |
| **BUILT** | Implemented, awaiting GH200 validation |
| **PARTIAL** | Core exists, gaps identified |
| **STUB** | Interface defined, no implementation |
| **NONE** | Not present |
| **N/A** | Not applicable to this system's architecture |

---

## 1. Agent Tooling & Autonomy

| Capability | V11 (Claude Code) | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Agent tool count** | ~15 (Read, Edit, Write, Bash, Grep, Glob, Agent...) | 14 (read/write/edit/bash/glob/grep/think/remember/claim/check_context...) | 0 per persona — orchestrator compensates | No change — orchestrator-as-toolmaster is intentional for 7B-70B models | — |
| **File read** | Read tool | `read_file(path, offset, limit)` | **BUILT** — `get_project_context()` injected by orchestrator into both paths | **FULL** — wired into single-mission + multi-task (2026-03-20 fix) | Done |
| **File write** | Write/Edit tools | `write_file`, `edit_file`, `append_file`, `replace_lines`, `search_replace_all` | **BUILT** — Sapper emits file blocks → orchestrator writes via `workspace.write_files()` | **FULL** — multi-file format works | Done |
| **Shell execution** | Bash tool (120s timeout) | `bash(command, cwd)` (120s timeout) | **BUILT** — `CodeSandbox.execute()` — Docker isolated, Grace CPU cores 8-15, 60s timeout | **FULL** — more secure than Nova Forge (network=none, memory-limited, CPU-pinned) | G4 |
| **File search** | Glob, Grep tools | `glob_files`, `grep` | NONE for personas; orchestrator has filesystem access | No change — personas don't need search; Architect decomposes, Sapper writes | — |
| **Scratchpad/reasoning** | Internal CoT | `think(reasoning)` — hidden from user | N/A — Models produce CoT naturally in output | No change — adding THINKING block would waste tokens on 14B models | — |
| **Cross-agent memory** | Auto-memory (.md files) | `remember(note, category)` → ProjectMemory | **FULL** — 6-tier memory (pgvector): 76 episodes, PASS-only retrieval, +14% PASS rate validated on GH200 | Semantic consolidation + expand corpus | Done |
| **File claiming** | N/A (single agent) | `claim_file(path)` — exclusive write lock | N/A — single writer (Sapper) per debate round | No change — debate topology prevents conflicts | — |
| **Inter-agent context** | Agent tool (spawn subagent) | `check_context(focus)` → BuildContext bus | **BUILT** — Scribe SUB monitors all; Sapper gets Auditor feedback + exec output | **FULL** — exec_output now in Verdict (2026-03-20 fix) | Done |

---

## 2. Context & Prompt Engineering

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Context window** | 200K-1M (Claude) | 32K-1M (model-dependent) | **FULL** — 8K uniform, all 4 personas (Sprint 11 LPDDR5X offload) | 8K locked. G6 deferred. LPDDR5X offload frees HBM3e for KV. | Done |
| **Prompt construction** | System prompt + CLAUDE.md + auto-memory | 7-section builder: identity, tools, role, task, project, upstream artifacts, build context | **FULL** — Sprint 10 prompt engine: composable .prompt.md (YAML frontmatter + sections), priority-based budget trimming, v1 fallback | V11-equivalent architecture. Default on. | Done |
| **Upstream artifact injection** | Artifact handoffs between agents | Blocking task artifacts inlined (≤4KB) or previewed (>4KB) | **BUILT** — `get_project_context()` injects prior files (max 4000 chars) | **FULL** — wired into both paths (2026-03-20 fix) | Done |
| **Task progress awareness** | Tasks visible via TaskList | Task metadata in prompt (sprint, status, deps) | **BUILT** — Progress header injected in multi-task mode | **FULL** — progress header with task status (2026-03-20 fix) | Done |
| **Execution feedback to builder** | Bash output visible to same agent | `bash` output returned directly to calling agent | **BUILT** — exec_output in Verdict → Sapper feedback with raw test output | **FULL** — Sapper sees real stdout/stderr/exit_code (2026-03-20 fix) | Done |
| **Spec injection** | spec.md loaded into every session | Spec fragments injected per-agent based on role | **FULL** — Architect gets C2 directive; Sapper gets decomposition | No change — directive chain IS the spec | — |
| **Context compaction** | Auto-compression at limit | Budget-based (60% soft trigger), preserves tool pairs | **FULL** — Rolling window: directive + last 2 feedbacks (Sprint 5.5) | No change — working well | Done |
| **Token budgeting** | Implicit (200K+ headroom) | Explicit per-section: 4K system, 4K project, 6K history, 2K memory | **FULL** — Sprint 10 prompt engine: per-section priority (0-100), required flags, tiktoken counting, greedy trimming by priority descending | V11-equivalent | Done |

---

## 3. Task & Mission Management

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Task CRUD** | TaskCreate/Update/List/Get | TaskStore (JSON file, filelock, CRUD + topo sort) | **FULL** — MissionTracker (PostgreSQL, start/record_round/complete) | More robust than Nova Forge (DB vs JSON file) | Done |
| **Task dependencies** | Manual (blocked_by field) | `blocked_by`/`blocks` + Kahn's topological sort | **FULL** — Sequential task execution in project_runner (implicit ordering) | No change — Architect's task list IS the dependency order | — |
| **Task metadata** | project, sprint, risk, gate | project, sprint, risk, complexity, scope, agent, parallelizable | **FULL** — target, mode, target_type, config JSON (extensible) | Extensible via PostgreSQL JSON column | Done |
| **Parallel task execution** | Agent Teams (concurrent teammates) | WaveExecutor: waves sequential, agents parallel within wave | **FULL** — MissionQueueManager: 1-3 concurrent missions, 30s stagger | Concurrent missions with adaptive throttling | Done |
| **Task status tracking** | pending→in_progress→completed | pending→in_progress→completed/failed/blocked | **FULL** — active→completed (pass/fail) with round-level granularity | — | Done |
| **Cross-task artifact flow** | Artifact handoffs (trace_id, files_changed) | ArtifactManager: per-agent isolation, post-gather merge | **FULL** — Workspace: files persist across tasks, git-committed per round | Git history is stronger than Nova Forge's merge | Done |

---

## 4. Formations & Team Coordination

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Formation types** | 8 pre-built (feature-impl, bug-investigation, etc.) | 12 formations (single-file through codebase-audit) | **FULL** — 4 formations: Precision Strike (3), Swarm Debate (12), The Hive (14), Precision Swarm (10). YAML-driven topology. | Formation selection via `HEKATON_FORMATION` env var | Done |
| **Formation selection** | Manual or DAAO routing | Automatic: complexity × scope → formation | **FULL** — G8 hybrid router (local-first + API escalation). Formation selected by env var, routing by complexity. | Production validated | Done |
| **File ownership** | Per-teammate in formation YAML | `ownership: {files: [], directories: [], patterns: []}` per role | **FULL** — Per-persona `scope.produces/cannot_produce` in YAML | Enforced at prompt level | Done |
| **Wave execution** | Sequential waves, parallel within | WaveExecutor: strict wave ordering, asyncio.Semaphore parallelism | **FULL** — Debate loop: Architect→(Sapper↔Auditor loop)→Scribe | No change — debate topology IS the wave | Done |
| **Specialist escalation** | Route to expert agents | Model escalation on confidence drop | PARTIAL — OOM fallback: Llama-70B → Llama-8B (saves 28GB) | G8: Complexity router escalates to API models | G8 |
| **Formation registry** | .formation-registry.json | 12 Python-defined formations | **FULL** — `config/war-room.yaml` + `config/personas/*.yaml` | YAML more flexible than code-defined | Done |

---

## 5. Autonomy & Authorization

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Autonomy levels** | 5 (A0-A4), edit-count driven | 6 (A0-A5), operation-risk driven | **BUILT** — 5 (A0-A4), confidence-score driven | A4 unlocks at G10 | G10 |
| **Escalation trigger** | Edit count (5→10→25) | Successful ops + error history + 1hr cooldown | **FULL** — Auditor score avg + false positive rate | Score-based is more meaningful than edit-count | Done |
| **Risk classification** | Low/Medium/High (manual rules) | 21 HIGH patterns, MEDIUM reads, interpreter unwrapping | **FULL** — Kill switch thresholds (tokens, runtime, cost, HBM3e) | Hardware-aware risk classification | Done |
| **Path sandboxing** | Implicit (Claude Code sandbox) | PathSandbox: project tree + allowlist, blocks .secrets/.ssh | **FULL** — Docker --network=none, memory-limited, CPU-pinned | More secure (container isolation > path filtering) | Done |
| **Kill switches** | NONE | NONE | **FULL** — 4 thresholds: tokens (50K), runtime (30min), cost ($0.50), HBM3e (99%) | Unique to Hekaton | Done |

---

## 6. Verification & Quality

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Verification layers** | Hook-based (syntax + test coverage) | L1 Static + L2 Server + L3 Browser (Playwright) | **FULL** — Auditor LLM review + real sandbox execution | Strongest: adversarial LLM + real execution | Done |
| **Test execution** | enforce-test-coverage hook | BuildVerifier runs pytest/npm test | **BUILT** — CodeSandbox: Docker-isolated, parses pytest/unittest/go/node | Awaiting GH200 validation | G4 |
| **Syntax checking** | verify-syntax hook | py_compile, json.loads, eslint | **FULL** — Parse verdict validators (regex for PASS/FAIL format) | — | Done |
| **Adversarial review** | NONE | GateReviewer (LLM-based, single pass) | **FULL** — Multi-round Sapper↔Auditor debate (up to 5 rounds) | Strongest verification of all three systems | Done |
| **Browser testing** | NONE | L3 BrowserVerifier (headless Chrome) | NONE | Not planned — app building doesn't need browser tests yet | — |
| **Quality scoring** | NONE | pass/fail/partial | **FULL** — 5-criterion weighted rubric (tests 0.35, correctness 0.25, completeness 0.20, hallucination 0.10, format 0.10) | — | Done |

---

## 7. Memory & Persistence

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Working memory** | Session context (200K+) | ChatHistory (50-turn disk, 3-20 in prompt) | **FULL** — ZMQ state + rolling window (directive + 2 feedbacks) | No change | Done |
| **Episodic memory** | N/A | N/A | **FULL** — PostgreSQL episodic tier: 76 episodes (21 PASS), structured lessons, PASS-only retrieval | +14% validated at G7 | Done |
| **Semantic memory** | Auto-memory (.md files, BM25) | ProjectMemory (.md, 4 categories, budgeted) | **BUILT** — Consolidator exists (template-based, episodic→semantic after ≥5 matches). Not heavily validated on GH200. | G10: validate on larger corpus | G10 |
| **Cross-session** | Memory index persists | ChatHistory + ProjectMemory + SessionMemory | **FULL** — PostgreSQL episodic + semantic tiers persist across missions. 76 episodes accumulated over 75-mission G7 session. | 6-tier compounding active | Done |
| **Memory search** | File-based recall | Category-based ProjectMemory query | **BUILT** — retrieval.py: multi-tier pgvector search with ONNX embeddings on Grace CPU, PASS-only filtering, 500-token budget | Expand with BM25 hybrid | Done |

---

## 8. Routing & Inference

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Model selection** | Claude only (Opus/Sonnet/Haiku) | Bedrock + OpenAI + Anthropic adapters | **FULL** — 4 fixed models per persona (vLLM local) | G8: LiteLLM hybrid router (local-first + API escalation) | G8 |
| **Cost optimization** | NONE | NONE | **FULL** — Local-only ($2.49/hr GH200 flat rate) | G8: ≥40% cost reduction via intelligent routing | G8 |
| **Inference engine** | API calls | API calls (300s timeout) | **FULL** — vLLM (Docker, shared HBM3e, AWQ-INT4) | G6: SGLang benchmark (RadixAttention KV reuse) | G6 |
| **Quantization** | N/A (API) | N/A (API) | **FULL** — AWQ-INT4 across all 4 models (77GB < 96GB HBM3e) | G6: potential FP8 KV cache | G4/G6 |
| **KV cache management** | N/A | N/A | **BUILT** — PagedAttention + LPDDR5X swap (200GB) + prefix caching | G6: SGLang RadixAttention comparison | G6 |
| **Multi-model serving** | N/A | N/A | **FULL** — 4 models simultaneously, 98.8% GPU utilization | Unique to Hekaton | Done |

---

## 9. Security & Encryption

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Output encryption** | NONE | NONE | **FULL** — AES-256-GCM (Python + Rust compatible) | — | Done |
| **Key derivation** | N/A | N/A | **FULL** — HMAC-SHA256(master_key, mission_id + salt) | — | Done |
| **Context wipe** | NONE | NONE | **FULL** — Post-mission: ZMQ sockets, payloads, temp files, GC | — | Done |
| **Audit trail** | NONE | JSONL audit log | **FULL** — PostgreSQL + encrypted evidence archive | — | Done |
| **Kill switches** | NONE | NONE | **FULL** — 4 thresholds + manual kill | — | Done |
| **Sandbox isolation** | OS-level sandbox | PathSandbox (file-level) | **FULL** — Docker containers (network=none, mem-limited, CPU-pinned) | — | Done |

---

## 10. Hardware Utilization

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **GPU inference** | N/A (API) | N/A (API) | **FULL** — 10 models on 96GB HBM3e (~87GB, ~9GB headroom). Formation D Precision Swarm. | — | Done |
| **LPDDR5X utilization** | N/A | N/A | **FULL** — 28GB weight offload + pgvector + embedding + workspace (~43GB active at G7) | G8: concurrent missions expand to 100-200GB | Done |
| **Grace CPU utilization** | N/A | N/A | **FULL** — Docker executor + PostgreSQL + ONNX embedding + referee (~12-15 cores at G7, 4hr stable) | G8: complexity scorer + monitoring (40+ cores) | Done |
| **NVLink-C2C** | N/A | N/A | **FULL** — ~50 GB/s sustained for weight offload during inference. Active through 75-mission G7 session | G8: KV swap activation for concurrent | Done |
| **NUMA pinning** | N/A | N/A | **BUILT** — `kernel.numa_balancing=0` in deploy script (written, not validated) | G8: validate and measure impact | G8 |
| **GPU monitoring** | N/A | N/A | **BUILT** — DCGM exporter + HBM3e monitor + app_metrics (not deployed on GH200) | G8: deploy production monitoring | G8 |

---

## 11. Self-Improvement (Hekaton Unique)

| Capability | V11 | Nova Forge | Hekaton Current | Hekaton Roadmap | Gate |
|---|---|---|---|---|---|
| **Prompt evolution** | NONE | NONE | **FULL** — OPRO via Gemini Flash: trajectory → mutation → staging → promote/rollback. +20% validated (G10 PASS) | G15: statistical A/B testing | Done |
| **Routing calibration** | NONE | NONE | **FULL** — 200-pair calibration dataset, 100% routing accuracy (G8 PASS) | Expand with production data | Done |
| **Memory consolidation** | NONE | NONE | **BUILT** — Consolidator template-based (episodic→semantic after ≥5 matches) | Validate on larger corpus | G15 |
| **Self-assessment** | NONE | NONE | **BUILT** — Autonomy score tracking + trajectory analyser blame attribution | Meta-cognitive tier (T6) | G15 |

---

## Summary Scorecard

| Domain | V11 | Nova Forge | Hekaton (post-G10) | **Hekaton Now (Sprint 29)** | Hekaton @ G15 |
|---|---|---|---|---|---|
| Agent Tooling | 9/10 | 10/10 | 8/10 | **8/10** | 9/10 |
| Context Injection | 8/10 | 9/10 | 9/10 | **10/10** ↑ (modular prompt engine, intel swarm, planning swarm) | 10/10 |
| Task Management | 9/10 | 8/10 | 9/10 | **9/10** | 9/10 |
| Formations | 8/10 | 9/10 | 5/10 | **9/10** ↑↑ (4 formations, 10-agent topology, dual-lane, on-demand) | 9/10 |
| Autonomy | 7/10 | 8/10 | 8/10 | **8/10** | 9/10 |
| Verification | 6/10 | 7/10 | 9/10 | **10/10** ↑ (review gate: 6-model consensus + adversarial debate + sandbox) | 10/10 |
| Memory | 6/10 | 5/10 | 7/10 | **8/10** ↑ (post-task learning wired, memory_store in on_demand_ctx) | 9/10 |
| Routing | 3/10 | 4/10 | 8/10 | **9/10** ↑ (hybrid router + mid-debate Gemini research + WebSearch) | 9/10 |
| Security | 3/10 | 4/10 | 10/10 | **10/10** | 10/10 |
| Hardware | 1/10 | 1/10 | 8/10 | **8/10** (awaiting Sprint 30 GH200 validation of 10-model config) | 9/10 |
| Self-Improvement | 0/10 | 0/10 | 7/10 | **8/10** ↑ (continuous learning, pattern persistence, code map) | 9/10 |
| **Composite** | **5.5** | **5.9** | **8.0** | **9.0** ↑ | **9.4** |

---

## Update Log

| Date | Change | Gate |
|------|--------|------|
| 2026-03-20 | Initial chart. Context injection gaps fixed (3 changes). | pre-G4 |
| 2026-03-22 | **G7 PASS update**: Memory domain 3→6 (episodic FULL, semantic BUILT, search BUILT, cross-session FULL). Hardware domain 7→8 (LPDDR5X/Grace/NVLink all FULL after 4hr session). Self-Improvement: memory consolidation NONE→BUILT. Scorecard columns renamed (@ G5 → @ G8). Composite 6.3→6.8. | post-G7 |
| 2026-03-27 | **Sprint 29 update**: Formations 5→9 (4 formations, 10-agent topology, dual-lane, on-demand agents). Context 9→10 (modular prompt engine, intel swarm, planning swarm). Verification 9→10 (6-model review gate). Memory 7→8 (post-task learning wired). Routing 8→9 (mid-debate research). Self-improvement 7→8 (code map, pattern persistence). Composite 8.0→9.0. 20/20 adversarial findings fixed. | post-Sprint 29 |
| 2026-03-23 | **G8 PASS**: Routing 5→8 (100% accuracy, 98.9% savings). **G10 PASS**: Self-Improvement 0→7 (OPRO +20%). Memory 6→7 (retrieval validated). Autonomy 7→8 (trajectory blame). Scorecard columns renamed (post-G7 → post-G10, @ G8 → @ G12, @ G10 → @ G15). Composite 6.8→8.0. | post-G10 |
