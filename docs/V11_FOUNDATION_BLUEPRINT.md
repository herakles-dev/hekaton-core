# Hekaton V11 Foundation Blueprint

> Complete mapping of every V11 working part to Hekaton's custom architecture.
> This is the master requirements document for building Hekaton on V11.

---

## 1. Hooks (13 V11 → 15 Hekaton)

V11 provides 13 enforcement hooks. Hekaton uses all 13 plus 2 custom.

| # | Hook | V11 Purpose | Hekaton Customization | Status |
|---|------|------------|----------------------|--------|
| 1 | `detect-project` | Set active project context on file read | Standard — detects `hekaton` project | WIRED |
| 2 | `guard-write-gates` | Block writes without in_progress task | **Critical for G5 endurance**: prevents untracked file mutations during 24hr run | WIRED |
| 3 | `guard-enforcement` | Risk + autonomy + tool policy cascade | Hekaton agents must not touch files outside their ownership (see §3) | WIRED |
| 4 | `guard-effort` | Effort level advisory | Map gate phases to effort: G0-G2=high, G3-G5=max, G6+=high | WIRED |
| 5 | `enforce-test-coverage` | Block deploy without tests | Block `gh200-deploy.sh` without `pytest tests/` passing | WIRED |
| 6 | `verify-syntax` | Check syntax of written files | Validates .py (ast) and .rs (cargo check) | WIRED |
| 7 | `track-autonomy` | Audit trail per edit | Every debate script edit logged to `autonomy-audit.jsonl` | WIRED |
| 8 | `sync-tasks` | Task state JSON + artifact persistence | **Key**: gate evidence artifacts flow through this into task-state.json | WIRED |
| 9 | `guard-teammate-timeout` | Detect stalled teammates | 15/30/45 min timeout tiers for hekaton-* agents during formations | WIRED |
| 10 | `track-agents` | Agent execution metrics | Track subagent cost + latency per gate phase | WIRED |
| 11 | `fix-team-model` | Patch model inheritance bugs | Standard — safety net for Agent Teams | WIRED |
| 12 | `post-compact` | Re-inject V11 state after compaction | Re-inject gate status + active phase + memory tier state | WIRED |
| 13 | `session-end` | Save session summary | Save gate progress, GH200 status, poller state | WIRED |
| 14 | **hekaton-cloud-guard** | Block cloud ops without approval | `PreToolUse:Bash` — blocks lambda/ssh/vultr/runpod commands | CUSTOM |
| 15 | **hekaton-file-notify** | Track domain file changes | `PostToolUse:Write|Edit` — warns on memory/self_improve/deprecated file edits | CUSTOM |

### Implementation Requirements

- [ ] Merge V11 hooks + 2 Hekaton-custom hooks into single `.claude/settings.json`
- [ ] Verify all 13 V11 hook scripts are executable at `~/v11/hooks/`
- [ ] Test `guard-write-gates` blocks writes when no task is in_progress
- [ ] Test `enforce-test-coverage` blocks deploy without passing tests

---

## 2. Tasks & State Management

V11 Tasks are the single source of truth. Hekaton maps gates to sprints and phases to tasks.

### Gate → Sprint Mapping

| Sprint | Gate(s) | Phase | Description |
|--------|---------|-------|-------------|
| `sprint-00-foundation` | — | W0 | Research, spec, architecture |
| `sprint-01-mock` | G0 | W0.5 | ZMQ mock proof |
| `sprint-02-models` | G1, G2 | W1, W2 | Tiny models → War Room assembly |
| `sprint-03-target` | G3 | W3 | Target processing (curl binary) |
| `sprint-04-pipeline` | G4 | W4 | Full E2E pipeline |
| `sprint-05-endurance` | G5 | W5 | 24hr autonomous run |
| `sprint-06-inference` | G6 | W6 | SGLang benchmark |
| `sprint-07-memory` | G7 | W7 | 6-tier memory system |
| `sprint-08-router` | G8 | W8 | Hybrid LLM routing |
| `sprint-09-reserved` | — | — | Future |
| `sprint-10-improve` | G10 | W10 | Self-improvement scaffold |

### Task Metadata Template (Hekaton)

```python
TaskCreate(
    subject="W3.3: Feed curl payload to War Room on GH200",
    description="Run adversarial_loop_gh200.py --gate g3 with curl payload on live GH200",
    activeForm="Running G3 debate on GH200",
    metadata={
        "project": "hekaton",
        "sprint": "sprint-03-target",
        "gate": "gate-3-target-processing",
        "risk": "medium",
        "complexity": "complex",
        "scope": "medium",
        "parallelizable": False,
        "agent": "hekaton-swarm"
    }
)
```

### Artifact Handoff Template (Gate Evidence)

Every gate PASS produces a V11 artifact handoff:

```python
TaskUpdate(
    taskId="gate-3-review",
    status="completed",
    metadata={
        "artifacts": {
            "trace_id": "g3-20260318-001",
            "summary": "Gate G3 PASS: curl binary SITREP with 3.8% FPR",
            "handoff_note": "Evidence at results/g3/evidence_*.json. Next: W4 full pipeline.",
            "files_changed": [
                "results/g3/evidence_20260318T120000Z.json",
                "results/g3/debate_20260318T120000Z.jsonl"
            ],
            "config_changes": {
                "max_model_len": 4096,
                "max_tokens": 1024,
                "target": "curl"
            },
            "test_hints": [
                "Verify: python3 scripts/validate_symbols.py /usr/bin/curl --sapper-output results/g3/sitrep.txt --json",
                "Check: FPR < 20%, real_symbols >= 3"
            ]
        }
    }
)
```

### Requirements

- [x] All tasks use V11 metadata schema (project, sprint, gate, risk, complexity, scope) — DONE (used for G2-G7 sessions)
- [x] All gate reviews produce artifact handoffs with trace_id — DONE (G3-G7)
- [x] Evidence files saved to `results/{gate}/evidence_*.json` — DONE
- [x] `sync-tasks` hook persists gate evidence to task-state.json — DONE
- [x] spec.md reduced to <100 lines (V11 requirement), detail in docs/ — DONE (Sprint 15, 94 lines)

---

## 3. Agent Formations & File Ownership

### Hekaton Custom Formation: `war-room-build`

Hekaton's 6 build agents map to a custom V11 formation.

| Role | Agent | File Ownership | Tool Profile |
|------|-------|---------------|-------------|
| orchestrator | Team Lead (Opus) | CLAUDE.md, spec.md, docs/ | full |
| hpc-impl | hekaton-hpc | `war-room-gh200/vllm-config/` | coding |
| ai-impl | hekaton-ai | `war-room-gh200/agents/` | coding |
| graph-impl | hekaton-graph | `c2-local-master/payload_dispatcher/` | coding |
| swarm-impl | hekaton-swarm | `war-room-gh200/zmq_broker/`, `scripts/war-room-mock/` | coding |
| security-impl | hekaton-security | `secure-bridge/src/crypto.rs` | coding |
| bridge-impl | hekaton-bridge | `secure-bridge/` (except crypto.rs) | coding |

### Task Flow (Waves)

```
Wave 0: hekaton-ai (prompts) + hekaton-hpc (vLLM config)     [parallel]
Wave 1: hekaton-swarm (referee) + hekaton-graph (payload)     [parallel, after Wave 0]
Wave 2: hekaton-bridge (gRPC transport)                        [after Wave 1]
Wave 3: hekaton-security (crypto + audit)                      [after Wave 2]
```

### Formation Registry Template

```json
{
  "formation": "war-room-build",
  "project": "hekaton",
  "teammates": {
    "hpc-impl": {
      "agent": "hekaton-hpc",
      "ownership": {
        "directories": ["war-room-gh200/vllm-config/"],
        "patterns": ["war-room-gh200/vllm-config/**"]
      }
    },
    "ai-impl": {
      "agent": "hekaton-ai",
      "ownership": {
        "directories": ["war-room-gh200/agents/"],
        "patterns": ["war-room-gh200/agents/**"]
      }
    },
    "graph-impl": {
      "agent": "hekaton-graph",
      "ownership": {
        "directories": ["c2-local-master/payload_dispatcher/"],
        "patterns": ["c2-local-master/payload_dispatcher/**"]
      }
    },
    "swarm-impl": {
      "agent": "hekaton-swarm",
      "ownership": {
        "directories": ["war-room-gh200/zmq_broker/", "scripts/war-room-mock/"],
        "patterns": ["war-room-gh200/zmq_broker/**", "scripts/war-room-mock/**"]
      }
    },
    "security-impl": {
      "agent": "hekaton-security",
      "ownership": {
        "files": ["secure-bridge/src/crypto.rs"],
        "patterns": ["secure-bridge/src/crypto*"]
      }
    },
    "bridge-impl": {
      "agent": "hekaton-bridge",
      "ownership": {
        "directories": ["secure-bridge/"],
        "patterns": ["secure-bridge/**"],
        "exclude": ["secure-bridge/src/crypto.rs"]
      }
    }
  },
  "tool_policies": {
    "defaults": {"profile": "coding"},
    "per_role": {
      "orchestrator": {"profile": "full"}
    }
  },
  "specialist_pool": {
    "swarm-impl": "backend-architect",
    "security-impl": "security-engineer",
    "graph-impl": "re-master-agent"
  },
  "heartbeat_interval_minutes": 10
}
```

### Requirements

- [x] Create `.formation-registry.json` for `war-room-build` formation — DONE (2026-03-19, updated 2026-03-22)
- [x] Create missing directories: `war-room-gh200/vllm-config/`, `war-room-gh200/zmq_broker/` — DONE (dirs exist)
- [x] All 6 agent .md files reference correct ownership directories — DONE
- [ ] `guard-enforcement` enforces file ownership per formation registry — Still TODO
- [ ] `specialist_pool` routes complex tasks to Hercules specialists — Still TODO

---

## 4. Autonomy Levels

V11 defines 5 autonomy levels (A0-A4). Hekaton maps them to gate progression.

| Gate Phase | Autonomy | Rationale |
|-----------|----------|-----------|
| G0 (mock) | A0 Manual | Everything confirmed — proving architecture |
| G1-G2 (models) | A1 Guided | Same-category repeats after first approval |
| G3-G4 (target + pipeline) | A2 Supervised | Approved file globs (results/, scripts/) |
| G5 (endurance) | A3 Trusted | All medium-risk auto-approved if validation passes |
| G6+ (Track 2) | A2 Supervised | New track, reset to supervised |

### Escalation Rules

- A0→A1: After 5 successful edits (standard)
- A1→A2: After 10 successful edits (standard)
- A2→A3: After 25 successful edits + G4 PASS
- A3→A4: Explicit user grant only (never auto for Hekaton)
- De-escalation: Any error drops 1 level; 2+ errors in 10min → A0

### Autonomy Grants (Hekaton-Specific)

```json
{
  "grants": [
    {"pattern": "results/**", "risk": "low"},
    {"pattern": "scripts/war-room-mock/**", "risk": "medium"},
    {"pattern": "tests/**", "risk": "low"},
    {"pattern": "war-room-gh200/agents/*.md", "risk": "medium"}
  ]
}
```

### Requirements

- [x] Initialize `.autonomy-state` at A0 — DONE
- [x] Document autonomy progression in spec.md — DONE (autonomy.py, spec.md references V11 Blueprint)
- [ ] Define grants for each gate phase transition — Still TODO
- [x] `track-autonomy` hook tracks state per edit — DONE

---

## 5. Schemas (8 V11 → Hekaton Validation)

| Schema | Hekaton Application | Validates |
|--------|-------------------|-----------|
| `task-metadata` | Every TaskCreate includes project/sprint/gate/risk | Gate assignment metadata |
| `task-state` | Task counts per gate, findings from audits | Auto-generated by sync-tasks |
| `formation-registry` | war-room-build formation | Agent ownership + tool policies |
| `formation-config` | Custom formation definition | Teammate roles and task flow |
| `autonomy-state` | Gate-based autonomy progression | Level + grants per phase |
| `agent-registry` | 6 hekaton-* agents registered | V11 agent format compliance |
| `tool-policy` | Coding profile for agents, full for orchestrator | Tool restrictions per role |
| `memory-index` | Track 2 (G7+) semantic memory chunks | Memory tier content index |

### Requirements

- [ ] Run `v11/scripts/validate-config hekaton` — all schemas validate — Still TODO
- [x] Agent .md files match `agent-registry.schema.json` format — DONE (v2.0.0)
- [x] Formation registry matches `formation-registry.schema.json` — DONE

---

## 6. Gate Evidence & Proof of Work

V11 audit trail (`track-autonomy` → `autonomy-audit.jsonl`) plus Hekaton's gate evidence system.

### Evidence Chain Per Gate

```
1. TaskCreate (gate task) → metadata: sprint, gate, risk
2. TaskUpdate (in_progress) → work begins, tracked by hooks
3. Debate runs → structured log (debate_*.jsonl) + evidence (evidence_*.json)
4. TaskUpdate (completed) → artifact handoff with trace_id, evidence files
5. Gate review → /hekaton-gate review → Go/Iterate/Pivot/Kill decision
6. Audit query → v11/scripts/audit-query --project hekaton --since 24h
```

### Gate Evidence Artifact Schema

Each gate PASS or FAIL saves:

```json
{
  "gate": "g3",
  "timestamp": "2026-03-18T12:00:00Z",
  "criteria_pass": true,
  "mission_id": "WR-20260318-3",
  "config": {
    "max_rounds": 5,
    "max_tokens": 1024,
    "max_model_len": 4096,
    "persona_ports": {"architect": 8000, "sapper": 8001, "auditor": 8002, "scribe": 8003}
  },
  "final_verdict": "PASS",
  "final_score": 0.88,
  "rounds_taken": 3,
  "debate_ms": 45200,
  "approved_artifact": "...",
  "raw_transcript": "...",
  "log_file": "results/g3/debate_20260318T120000Z.jsonl"
}
```

### Requirements

- [x] Every gate produces `results/{gate}/evidence_*.json` — DONE (G3-G7)
- [x] Every gate produces `results/{gate}/debate_*.jsonl` — DONE
- [ ] `audit-query` can retrieve Hekaton edits by time range — Still TODO
- [x] Gate review decisions documented as TaskUpdate artifact handoffs — DONE
- [x] Opt-in full diffs via `.audit-config.json` — DONE (Sprint 15)

---

## 7. Semantic Memory (Track 2 Integration)

V11 provides project-level semantic memory. Hekaton Track 2 (G7+) builds a 6-tier agent memory ON TOP of this.

### V11 Base Layer

| Feature | V11 Provides | Hekaton Uses For |
|---------|-------------|-----------------|
| Memory index | SQLite FTS5 + optional vector embeddings | Index gate evidence, debate transcripts, research docs |
| MCP tools | `project_memory_search`, `project_memory_context` | Agent-queryable gate history and past mission patterns |
| Chunker | 400-token chunks, 80 overlap | Chunk debate transcripts for retrieval |
| Embedder | sentence-transformers → TF-IDF → BM25 fallback | Semantic search over SITREP archive |
| Auto-index | Triggered on task completion + file writes | Index new evidence automatically |

### Hekaton 6-Tier Extension (G7+)

| Tier | V11 Base | Hekaton Extension |
|------|----------|-------------------|
| T1: Working memory | Task descriptions | Current debate context (ZMQ state) |
| T2: Episodic | Task artifacts | Full debate transcripts per mission |
| T3: Semantic | Memory index (BM25+vector) | Consolidated patterns from ≥5 episodes |
| T4: Procedural | Agent .md prompts | Evolved prompts (G10 self-improve) |
| T5: Strategic | spec.md + gates.md | Gate decision history + risk register |
| T6: Meta-cognitive | Autonomy state | Router calibration + self-assessment |

### Requirements

- [ ] Run `v11/scripts/index-project-memory hekaton` after each gate — Still TODO
- [x] Research docs (research/*.md) indexed into memory — DONE (Athenaeum lib 113)
- [x] Gate evidence indexed after each gate review — DONE
- [x] Track 2 (G7) extends V11 memory with pgvector for T3 semantic tier — DONE (G7 PASS)
- [x] `/hekaton-memory search` queries both V11 memory and pgvector — DONE (Sprint 15 S15.12)

---

## 8. Scripts & Tooling

### V11 Scripts Hekaton Should Use

| Script | When | Hekaton Trigger |
|--------|------|-----------------|
| `scaffold` | Already done | Project exists |
| `status` | Every session start | Check gate/task progress |
| `handoff` | Context running low | Save state for next session |
| `team-status` | During formations | Monitor agent team health |
| `create-formation-registry` | Before spawning war-room-build team | Set up file ownership |
| `formation-heartbeat` | Every 10min during active formation | Detect stalled agents |
| `validate-config` | Before each gate review | Ensure config compliance |
| `audit-query` | After gate reviews | Verify proof-of-work trail |
| `v11-compliance-check` | Periodically | Ensure V11 alignment |
| `index-project-memory` | After each gate PASS | Build searchable history |
| `plan-sync` | Before context compaction | Preserve state |
| `plan-resume` | Session start | Restore state |
| `audit-codebase` | Before G5 (endurance) | Full codebase review |
| `synthesize-findings` | After audit | Prioritize fixes |

### Hekaton-Specific Scripts

| Script | Purpose | V11 Integration |
|--------|---------|-----------------|
| `gh200-deploy.sh` | Deploy War Room to GH200 | `enforce-test-coverage` blocks without passing tests |
| `gh200-poller.sh` | Poll for GH200 availability | No V11 integration needed |
| `validate_symbols.py` | Hallucination metric for G3 | Output feeds into gate evidence artifacts |
| `war-room-mock/adversarial_loop.py` | G0 mock proof | Produces V11 evidence artifacts |
| `war-room-mock/adversarial_loop_gh200.py` | G2-G5 live debate | Produces V11 evidence + structured logs |
| `war-room-mock/parse_verdict.py` | Shared verdict parsing | Unit tested (35 tests) |

### Requirements

- [x] `v11/scripts/status hekaton` shows gate progress from Tasks — DONE (SPRINT_ROADMAP.md)
- [x] `v11/scripts/handoff hekaton` captures gate state + GH200 status — DONE (HANDOFF_SPRINT15_ALIGNMENT.md)
- [ ] `v11/scripts/formation-heartbeat hekaton` monitors war-room-build agents — Still TODO
- [x] All Hekaton scripts produce V11-compatible evidence artifacts — DONE

---

## 9. Skills Integration

### V11 Platform Skills Used By Hekaton

| Skill | Hekaton Trigger | Purpose |
|-------|----------------|---------|
| `/status` | Session start | Show gate + task progress |
| `/test` | Before gate reviews | Run pytest with coverage |
| `/deploy` | GH200 deployment | Pre-flight + deploy + health |
| `/debug` | Error resolution | Auto-diagnose debate failures |
| `/discover` | New phase start | Scan codebase for changes |
| `/handoff` | Context low | Session continuity |

### Hekaton-Specific Skills

| Skill | Trigger | Purpose | V11 Integration |
|-------|---------|---------|-----------------|
| `/hekaton-gate start <phase>` | Phase start | 6-step protocol | Creates sprint tasks with V11 metadata |
| `/hekaton-gate review <gate>` | Gate decision | Bayesian + bias check | Produces artifact handoff on decision |
| `/hekaton-gate harden <doc>` | Doc review | Claims + contradiction scan | Findings as V11 finding tasks |
| `/hekaton-memory search` | G7+ | Episodic + semantic search | Queries V11 memory index + pgvector |
| `/hekaton-memory consolidate` | G7+ | Semantic abstraction | Updates V11 memory index |
| `/hekaton-router status` | G8+ | Routing config | Status as V11 task metadata |
| `/athenaeum` | Research | Programmatic library access | Research indexed into V11 memory |

### Requirements

- [x] `/hekaton-gate start` creates V11 TaskCreate with proper metadata — DONE
- [x] `/hekaton-gate review` produces V11 artifact handoff — DONE
- [x] All skills return V11-compatible structured output — DONE
- [ ] Skill outputs feed into task-state.json via sync-tasks hook — Still TODO

---

## 10. Subagent Alignment

### V11 Agent Registry Compliance

Each hekaton-* agent .md file must have:

```yaml
---
name: hekaton-{domain}
version: 11.2.0
category: development
model: sonnet
default_mode: teammate        # V11 formation participant
effort: high

formation_role:
  formations: ["war-room-build"]
  role: "{role}-impl"
  ownership:
    patterns: ["{ownership glob}"]
    directories: ["{ownership dir}"]
  effort_level: high

workflow:
  parallel: ["{agents that can run alongside}"]
  sequential: ["{agents that must run after}"]
  on_failure: "orchestrator"
---

# V11 Protocol
START: TaskList -> claim task -> work -> TaskUpdate completed
READ files before editing
ARTIFACTS: V11 artifact handoff on completion
TEAM: declare file ownership, coordinate before touching shared files

# 2-Checkpoint Protocol
Checkpoint 1: Design review (APPROVE?)
Checkpoint 2: Implementation verified (handoff to next agent)

# V11 Artifact Handoff Template
TaskUpdate(taskId, status="completed", metadata={"artifacts": {...}})
```

### Current Agent Status

| Agent | V11 Format | Ownership Valid | Prompt Depth | Fix Needed |
|-------|-----------|----------------|-------------|------------|
| hekaton-hpc | Yes | Dir exists (`vllm-config/`) | Full (188 lines) | None |
| hekaton-ai | Yes | Dir exists (`agents/`) | Full (170 lines) | None |
| hekaton-graph | Yes | Dir exists (`payload_dispatcher/`) | Full (181 lines) | None |
| hekaton-swarm | Yes | Dirs exist (`zmq_broker/`, `memory/`) | Full (188 lines) | None |
| hekaton-security | Yes | File exists (`crypto.rs`) | Full (166 lines) | None |
| hekaton-bridge | Yes | Dir exists (`secure-bridge/`) | Full (174 lines) | None |

### External Agent Routing (Specialist Pool)

| Hekaton Role | Complexity | Routes To |
|-------------|-----------|-----------|
| swarm-impl | complex/novel | `backend-architect` |
| security-impl | complex/novel | `security-engineer` |
| graph-impl | complex/novel | `re-master-agent` |
| hpc-impl | complex/novel | `performance-optimizer` |
| ai-impl | complex/novel | `ai-integration-specialist` |
| bridge-impl | complex/novel | `real-time-engineer` |

### Requirements

- [x] All 6 agents registered in `V11_AGENT_REGISTRY.json` — DONE (agents.json)
- [x] Fix agent registry typo: "hekaton security" → "hekaton-security" — DONE (correct in agents.json)
- [x] Create missing directories: `war-room-gh200/vllm-config/`, `war-room-gh200/zmq_broker/` — DONE
- [x] Agent prompts include V11 protocol block + artifact handoff template — DONE (v2.0.0)
- [ ] Specialist pool defined in formation registry — Still TODO

---

## 11. spec.md Restructuring

V11 requires spec.md <100 lines. Current Hekaton spec.md is 94 lines (Sprint 15).

### Target Structure

**spec.md** (~80 lines):
```markdown
# Project: Hekaton

## Intent
Composite agentic intelligence: 4 LLMs on GH200 unified memory debating via ZeroMQ IPC,
augmented with 6-tier memory, hybrid API/local routing, and self-improving scaffold.

## Stack
- Inference: vLLM v0.6.4 (multi-model on GH200 HBM3e)
- IPC: ZeroMQ ipc:// (microsecond latency)
- Orchestration: Python asyncio (Actor-Model referee)
- Transport: gRPC (tonic, Rust)
- Storage: PostgreSQL (5470)
- Crypto: AES-256-GCM

## Constraints
- 96GB HBM3e budget (77GB models + 15GB KV cache + 4GB runtime)
- All 4 models loaded simultaneously (AWQ-INT4)
- Gate G0 mock must pass before any GH200 spend
- SITREP encryption mandatory for all missions
- Context window: 4096 tokens per model

## Agents
| Role | Agent | Rationale |
|------|-------|-----------|
| Lead | Team Lead (Opus 4.6) | Orchestration, gate reviews |
| hpc-impl | hekaton-hpc (Sonnet) | vLLM config, memory budget |
| ai-impl | hekaton-ai (Sonnet) | System prompts, debate format |
| graph-impl | hekaton-graph (Sonnet) | Payload formatting, Arrow |
| swarm-impl | hekaton-swarm (Sonnet) | ZMQ referee, asyncio loop |
| security-impl | hekaton-security (Sonnet) | Crypto, kill switches |
| bridge-impl | hekaton-bridge (Sonnet) | gRPC transport |

## Gates
See docs/gates.md for full definitions.
Track 1: G0 ✓ | G1 — | G2 ✓ | G3 — | G4 — | G5 —
Track 2: G6 — | G7 — | G8 — | G10 —

## Notes
- Gate G3 local prep complete. Awaiting GH200 availability.
- Context length increased to 4096 for G3 (payload injection).
- Poller running for Lambda GH200.

---
Created: 2026-02-15
Protocol: V11
Tasks: Use TaskList to see all tasks
```

**Extracted to docs/**:
| File | Content From spec.md | Lines |
|------|---------------------|-------|
| `docs/gates.md` | Gate definitions, criteria, kill conditions, status | ~100 |
| `docs/phases.md` | Phase details (W0-W11), deliverables, dependencies | ~150 |
| `docs/risks.md` | Risk register, mitigations, contingencies | ~80 |
| `docs/memory-budget.md` | HBM3e allocation, OOM fallback, persona models | ~40 |
| `docs/architecture.md` | ASCII architecture diagram, tech stack details | ~60 |

### Requirements

- [x] Restructure spec.md to <100 lines — DONE (94 lines)
- [x] Move phase details to docs/phases.md — DONE
- [x] Move gate definitions to docs/gates.md — DONE (Sprint 15)
- [x] Move risk register to docs/risks.md — DONE
- [x] Move architecture diagram to docs/architecture.md — DONE (Sprint 15)
- [x] Move memory budget to docs/memory-budget.md — DONE
- [ ] Verify `/hekaton-gate` skills reference docs/ paths — Still TODO

---

## 12. Compliance Checklist

### V11 Compliance (10 Gates)

| # | Gate | Status | Fix |
|---|------|--------|-----|
| 1 | Session directory | PASS | — |
| 2 | spec.md <100 lines | PASS (94) | Done (Sprint 15) |
| 3 | V11 hooks wired | PASS | Installed via --fix |
| 4 | Hook scripts executable | PASS | — |
| 5 | Autonomy state | PASS (A0) | — |
| 6 | Formation registry | PASS | Created 2026-03-19, updated 2026-03-22 |
| 7 | No legacy artifacts | PASS | — |
| 8 | CLAUDE.md V11 reference | PASS | — |
| 9 | Task state | PASS | Used for G2-G7 sessions |
| 10 | Schemas accessible | PASS | — |

### Hekaton-Specific Requirements (Beyond V11 Base)

| # | Requirement | Status | Needed By |
|---|-------------|--------|-----------|
| H1 | Structured JSON logging (debate scripts) | DONE | G3 |
| H2 | Token budget check before LLM calls | DONE | G3 |
| H3 | Parse safety (fallback cap, score default) | DONE | G3 |
| H4 | Queue timeout (120s) | DONE | G3 |
| H5 | Gate evidence artifacts (JSON) | DONE | G3 |
| H6 | Unit tests (35 passing) | DONE | G3 |
| H7 | Custom hooks merged with V11 hooks | DONE | Sprint 15 — hooks merged into settings.json |
| H8 | spec.md restructured to <100 lines | DONE | Sprint 15 — 94 lines |
| H9 | Formation registry created | DONE | 2026-03-19 |
| H10 | Missing directories created | DONE | all dirs exist |
| H11 | Agent registry typo fixed | DONE | correct in agents.json |
| H12 | Semantic memory index built | DONE | G7 PASS — pgvector 6-tier live |
| H13 | Audit config for full diffs | DONE | Sprint 15 — .audit-config.json created |

---

## Execution Priority

### Completed

1. ~~Merge V11 + Hekaton custom hooks~~ (Sprint 15)
2. ~~Restructure spec.md~~ (Sprint 15, 94 lines)
3. ~~Create formation registry~~ (2026-03-19)
4. ~~Create missing directories~~ (G2 prep)
5. ~~Fix agent registry typo~~ (correct in agents.json)
6. ~~Enable audit config~~ (Sprint 15)
7. ~~Extend V11 memory with pgvector~~ (G7 PASS)
8. ~~Index debate transcripts and gate evidence~~ (Athenaeum lib 113)

### Remaining

9. ~~Wire /hekaton-memory search to query both V11 memory + pgvector~~ (Sprint 15 S15.12)
10. ~~Wire /hekaton-router skills to router module~~ (Sprint 15 S15.13)
11. Run v11/scripts/validate-config hekaton
12. Define autonomy grants per gate phase
13. Run audit-codebase and synthesize-findings
