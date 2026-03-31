# V11 Framework — Comprehensive Audit

> Reference document for precise integration of V11 patterns into the Hekaton composite harness.
> Generated: 2026-03-18 | Source: `~/v11/`

---

## Executive Summary

V11 is a production-hardened spec-driven development framework with:
- **12 pre-built Agent Team formations** for different task types
- **13 enforcement hooks** providing risk/autonomy/tool policy validation
- **9 spec-agent roles** (planner, architect, implementer, tester, integrator, reviewer, security, optimizer, recovery)
- **Artifact handoff system** for structured inter-agent communication
- **Semantic memory search** via hybrid vector + BM25 over project files
- **5-level autonomy** with audit trails
- **Tool policy cascade** with deny-wins semantics
- **Task-as-source-of-truth** pattern with extended metadata (complexity, scope, parallelizable)

Total codebase: **300+ files**, **50K+ lines**, **12 formations**, **8 JSON schemas**, **14 hooks + 1 shared library**.

---

## 1. Directory Structure

```
~/v11/
├── CLAUDE.md                    # Core protocol (1,100 lines)
├── README.md                    # V10 legacy reference
├── VERSION.md                   # Changelog (v11.0.0–v11.4.2)
├── ROADMAP.md
├── ALIGNMENT_REPORT.md
├── coverage.json
├── pytest.ini
├── Makefile
│
├── .claude/
│   └── settings.json            # Hook config + team env vars
│
├── agents/                      # 9 spec agents + registry
│   ├── V11_AGENT_REGISTRY.json  # Authoritative agent manifest
│   ├── spec-planner-v11.md
│   ├── spec-architect-v11.md
│   ├── spec-implementer-v11.md  # Most frequent
│   ├── spec-integrator-v11.md
│   ├── spec-tester-v11.md
│   ├── spec-reviewer-v11.md
│   ├── spec-security-v11.md
│   ├── spec-optimizer-v11.md
│   ├── spec-recovery-v11.md
│   ├── .v8-tombstone/           # Deprecated V8 agents
│   └── .v10-archive/            # V10 agents (migration reference)
│
├── hooks/                       # 13 hooks + shared library
│   ├── lib/common.sh            # ~15 utility functions
│   ├── detect-project
│   ├── guard-write-gates
│   ├── guard-enforcement
│   ├── guard-effort
│   ├── guard-teammate-timeout
│   ├── enforce-test-coverage
│   ├── fix-team-model
│   ├── verify-syntax
│   ├── track-autonomy
│   ├── sync-tasks
│   ├── track-agents
│   ├── post-compact
│   └── session-end
│
├── schemas/                     # 8 JSON schemas (advisory — warn, never block)
│   ├── task-metadata.schema.json
│   ├── task-state.schema.json
│   ├── formation-registry.schema.json
│   ├── formation-config.schema.json
│   ├── agent-registry.schema.json
│   ├── autonomy-state.schema.json
│   ├── tool-policy.schema.json
│   └── memory-index.schema.json
│
├── docs/                        # 8 reference docs
│   ├── AGENT_TEAMS.md           # Team lead, heartbeat, timeout (280 lines)
│   ├── FORMATIONS.md            # 12 formation patterns (1,080 lines)
│   ├── STATE_MANAGEMENT.md      # Task schema, artifacts, spec.md (230 lines)
│   ├── PROTOCOL_FUNDAMENTALS.md # Task workflow, ownership, verification (614 lines)
│   ├── ENFORCEMENT.md           # Hook activation, schemas, tool policy (97 lines)
│   └── MCP_INTEGRATION.md       # Hercules platform tools
│
├── deep-plan/                   # PM & planning methodology
│   ├── SKILLS.md                # 18 skills + phase structure
│   ├── GATE_FRAMEWORK.md        # 8 gate execution frameworks
│   ├── METHODOLOGY.md           # Interview, planning, protocol
│   ├── TEMPLATES.md             # Planning templates
│   ├── ATHENAEUM_PROTOCOL.md    # Research library usage patterns
│   ├── SUBAGENTS.md             # Specialist agent routing
│   ├── UPGRADE_SPEC.md
│   └── case-studies/hekaton.md  # Hekaton case study (reference)
│
├── templates/                   # Project scaffolding
│   ├── spec.md.template
│   ├── gates.md.template
│   ├── state.md.template        # Auto-generated (read-only)
│   ├── docker-compose.yml.template
│   ├── cloudflare.yml.template
│   ├── project-settings.json
│   └── SCALING_GUIDE.md         # 1-10 → 500+ tasks
│
├── formations/
│   └── security-hunt.json       # Example formation config
│
├── patterns/
│   ├── python-standards.md
│   ├── typescript-standards.md
│   ├── docker-compose-template.md
│   ├── task-claiming.md         # File ownership + communication
│   └── performance-optimization.md
│
├── examples/
│   ├── full-session-planning.md
│   ├── implementation-workflow.md
│   └── integration-testing.md
│
├── scripts/                     # 34 operational scripts
│   ├── scaffold, status, handoff, deploy, publish
│   ├── create-formation-registry, formation-heartbeat, team-status
│   ├── validate-config, resolve-policy, v11-compliance-check
│   ├── index-project-memory, maintain-memory-index
│   ├── audit-codebase, synthesize-findings, findings-to-spec
│   ├── plan-sync, plan-resume, audit-query
│   ├── migrate-to-v11, migrate-v10, migrate-v8
│   ├── v11-benchmark, swe_v11.py, swe_claude_baseline.py
│   └── lib/chunker.py, cache.py, embedder.py, bm25.py, search.py
│
├── tests/                       # 20+ test files
│   ├── test_hook_behaviors.py
│   ├── test_schema_validation.py
│   ├── test_formation_workflow.py
│   ├── test_e2e_v11_pipeline.py
│   ├── test_adversarial.py
│   ├── test_memory_search.py
│   └── [14 more test files]
│
├── benchmarks/                  # 8 benchmark tasks (BT-001 to BT-008)
│   ├── tasks/BT-00{1-8}.yml
│   ├── runner.py, scoring.py, regression.py
│   └── ledger.jsonl
│
└── mcp-tools/memory-search/server.py  # MCP server for agent memory
```

---

## 2. Core Protocol (CLAUDE.md — Key Rules)

### Session Flow

```
START → TaskList → Read spec.md → Assess scope → Execute → Report
```

### Decision Router (Scope → Formation)

| Scope | Action | Task List | Model |
|-------|--------|-----------|-------|
| Small (1-3 tasks) | Direct | Main | Opus (main) |
| Single expert | Foreground subagent | None | Sonnet |
| 3-8 independent | Background agents | None | Sonnet (parallel) |
| 6+ coordinated | TeamCreate → TaskCreate | Team list (separate!) | Opus (lead) |
| Large (16+) | TeamCreate → TaskCreate | Team list | Opus (lead) |

**CRITICAL**: `TeamCreate` FIRST, then `TaskCreate` inside team. Tasks created before team are **invisible** to teammates.

### Always / Never

**ALWAYS**:
1. `TaskList()` before starting — single source of truth
2. `TaskUpdate(status="in_progress")` before modifying files
3. `TaskUpdate(status="completed")` after finishing
4. Ask before medium/high risk (unless autonomy grants permit)
5. Read before Edit — never assume file contents

**NEVER**:
1. Edit files without an in_progress task
2. Have multiple teammates edit the same file
3. Manually edit `state.md` (auto-generated by `sync-tasks` hook)
4. Use Athenaeum `/chat` endpoint
5. Create documentation unless explicitly requested

---

## 3. Spec.md Format

```markdown
# Project: {name}

## Intent
{one paragraph}

## Stack
- Backend: {tech}
- Database: {tech}

## Constraints
- {constraint}

## Agents
| Role | Agent | Rationale |
|------|-------|-----------|

## Notes
{free-form}

---
Created: {date}
Protocol: V11
Tasks: Use TaskList
```

**Rules**:
- 100 lines max
- NO task list in spec.md — tasks live in TaskList
- Tasks referenced via `TaskGet`, `TaskList`, `./scripts/status`

---

## 4. Task System — Source of Truth

### TaskCreate Metadata Schema

```python
TaskCreate(
    subject="Implement DTW algorithm",
    description="...",
    activeForm="Implementing DTW",
    metadata={
        # REQUIRED
        "project": "project-name",
        "sprint": "sprint-01-mvp",          # pattern: sprint-NN-LABEL
        "risk": "medium",                    # low|medium|high

        # OPTIONAL BUT RECOMMENDED
        "agent": "spec-implementer-v11",

        # EXTENDED (smart routing)
        "complexity": "complex",             # novel|complex|medium|routine
        "scope": "medium",                   # small|medium|large
        "parallelizable": True               # default: true
    }
)
```

**Validation Rules** (schema-enforced, advisory):
- `risk=high` → requires `complexity` + `scope`
- NOT (`complexity=routine` AND `risk∈[medium,high]`)
- `type=finding` → requires `severity` + `finding` object

### Task Lifecycle

```
pending → in_progress → completed
              ↓
         (blocker created)
              ↓
         blocked (TaskUpdate with addBlockedBy)
              ↓
         (blocker resolved)
              ↓
         in_progress → completed
```

### Finding Task Schema

```python
TaskCreate(
    subject="[CRITICAL] Shell injection via create_subprocess_shell",
    metadata={
        "project": "hekaton",
        "sprint": "sprint-01-audit",
        "risk": "low",
        "type": "finding",
        "severity": "critical",            # critical|high|medium|low
        "finding": {
            "category": "security",        # security|performance|reliability|maintainability|
                                           # correctness|integration|test-coverage|observability
            "location": {
                "file": "war_room.py",
                "line_start": 1472,
                "line_end": 1478,
                "context": "asyncio.create_subprocess_shell(cmd, ...)"
            },
            "problem": "Passes LLM commands directly to shell",
            "fix": "Run inside Docker containers or use allowlist",
            "impact": "sandbox-bypass",
            "confidence": "high"           # high|medium|low
        }
    }
)
```

---

## 5. Artifact Handoff System

### Metadata Artifact Schema

```python
TaskUpdate(
    taskId="task-05",
    status="completed",
    metadata={
        "artifacts": {
            "trace_id": "uuid",                    # UUID — same trace_id propagates downstream
            "summary": "Implemented JWT auth",
            "handoff_note": "JWT_SECRET must be in .env",
            "files_changed": ["src/auth.ts"],
            "files_created": ["src/models/User.ts"],
            "api_contract": {"POST /auth/login": "{ email, password } → { token }"},
            "test_hints": ["Test token expiry at 15min"],
            "config_changes": {"JWT_SECRET": "Required env var"},
            "breaking_changes": [],
            "dependencies_added": ["jsonwebtoken@9.0.2"],
            "artifact_refs": [
                {
                    "name": "api-spec.json",
                    "path": "sessions/{project}/artifacts/{task_id}/api-spec.json",
                    "summary": "Full OpenAPI spec",
                    "size_bytes": 4200
                }
            ]
        }
    }
)
```

**Storage rule**: Artifacts ≤2KB inline in metadata; >2KB written to `sessions/{project}/artifacts/{task_id}/`.
**Extraction**: `sync-tasks` hook extracts artifacts automatically on task completion.
**Downstream access**: `TaskGet("task-08")` → `task.metadata.artifacts` available to tester.

---

## 6. Agent Roster (V11_AGENT_REGISTRY.json)

| Agent | Model | Mode | Tool Profile | Effort | Purpose |
|-------|-------|------|--------------|--------|---------|
| **spec-planner-v11** | Opus | direct | full | high | Session planning + spec.md generation |
| **spec-architect-v11** | Opus | teammate | full | max | Architecture design (complex/novel only) |
| **spec-implementer-v11** | Sonnet | teammate | coding | null | Code implementation (most frequent) |
| **spec-integrator-v11** | Sonnet | teammate | coding | null | Multi-service coordination + API contracts |
| **spec-tester-v11** | Sonnet | teammate | testing | null | L1-L4 testing + adversarial verification |
| **spec-reviewer-v11** | Opus | teammate | readonly | null | Code review (3-phase, binary VERDICT) |
| **spec-security-v11** | Opus | teammate | coding | null | Security architecture + threat modeling |
| **spec-optimizer-v11** | Opus | subagent | full | null | Performance profiling (sequential only) |
| **spec-recovery-v11** | Sonnet | direct | full | null | Rollback + recovery |

**Registry fields** (per agent):
`version`, `category`, `description`, `model`, `model_tier`, `default_mode`, `effort_level`, `tool_profile`, `triggers[]`, `capabilities[]`, `tools[]`, `handoff_to[]`, `handoff_from[]`, `teammate_messaging`, `color`, `system_prompt` (path), `v11_native`, `most_frequent`

---

## 7. Formations — 12 Agent Team Patterns

### Formation Template (Required Fields)

```
- Name: identifier
- When: trigger condition
- Teammates: roles + agents + ownership
- Task Flow: dependency diagram
- Tool Policies: formation defaults + role overrides
- Heartbeat Interval: minutes
- Specific Rules: formation-unique patterns
- Adversarial Verification: (if applicable)
```

### The 12 Formations

| # | Name | Teammates | When | Task Flow |
|---|------|-----------|------|-----------|
| 1 | **new-project** | architect, scaffolder, db-designer | Greenfield | Architect → (Scaffolder ‖ DB Designer) |
| 2 | **feature-impl** | backend, frontend, integrator, tester | Adding features | (Backend ‖ Frontend) → Integrator → Tester |
| 3 | **bug-investigation** | 3-5 hypothesis investigators | Unknown root cause | (Inv1 ‖ Inv2 ‖ Inv3) → First winner → Fix |
| 4 | **security-review** | threat-modeler, scanner, fixer | Security audit | (Modeler ‖ Scanner) → Fixer |
| 5 | **perf-optimization** | optimizer, tester | Performance | Optimizer (subagent) → Tester SEQUENTIAL |
| 6 | **code-review** | 3 reviewers (security, perf, coverage) | PR review | (All reviewers ‖) → Lead synthesis |
| 7 | **single-file** | 1 implementer | 1-3 tasks, 1 file | Claim → Read → Edit → Verify → Complete |
| 8 | **lightweight-feature** | implementer, tester | 4-8 tasks, single layer | (Impl ‖ Test) |
| 9 | **swebench-solver** | investigator, implementer, validator | SWE-bench instance | Wave 0: Investigate → Wave 1: Impl (3 iter) ↔ Wave 2: Validate |
| 10 | **business-launch** | PM, ops, growth, legal/finance, BD | Business launch | PM plan → (Ops ‖ Growth ‖ Legal ‖ BD) → Synthesis |
| 11 | **all-hands-planning** | arch, security, frontend, business | Spec validation | (All 4 ‖) → Synthesis |
| 12 | **codebase-audit** | 5 auditors (security, quality, perf, db, test) | Full audit | Phase 1: (All 5 ‖) → Phase 2: Synthesize → Phase 3: Fix |

### Cost Model (Choose Background Agents When Cheaper)

| Formation | Cost Multiplier | Recommendation |
|-----------|----------------|-----------------|
| single-file | 1.2x | Use background Sonnet agent |
| lightweight-feature | 2-2.5x | 2 background agents if independent |
| feature-impl | 3.5-5x | Team justified (coordination needed) |
| bug-investigation | 2-4x | 3 background agents if hypotheses independent |
| code-review | 2.5-3.5x | 3 background agents for parallel lenses |
| perf-optimization | 2x | Subagents (already sequential) |

### File Ownership Registry (`.formation-registry.json`)

```json
{
  "formation": "feature-impl",
  "project": "hekaton",
  "created_at": "2026-03-18T...",
  "heartbeat_interval_minutes": 10,
  "tool_policies": {
    "defaults": { "profile": "coding", "allow": [], "deny": [] },
    "per_role": { "backend-impl": { "profile": "coding" } }
  },
  "teammates": {
    "backend-impl": {
      "agent": "spec-implementer-v11",
      "agent_id": "a123456",
      "ownership": {
        "directories": ["war-room-gh200/zmq_broker/"],
        "files": ["war-room-gh200/zmq_broker/referee.py"],
        "patterns": ["war-room-gh200/**/*.py"]
      }
    }
  }
}
```

### Heartbeat Protocol (every N minutes)

1. `TaskList()` → count statuses
2. For each `in_progress`: check last file modification timestamp
3. If idle > interval → flag + message teammate
4. Check resources (disk/memory)
5. Report: "Formation pulse: 5/12 complete, 2 active, ETA ~20 min"

### Timeout Detection (3-tier)

| Tier | Threshold | Action |
|------|-----------|--------|
| 1 | 15 min | Advisory |
| 2 | 30 min | Message teammate |
| 3 | 45 min | Restart recommended |

### Adversarial Verification

**Testers** (`spec-tester-v11`):
- 2-phase: JUDGE → REPORT
- Binary STATUS: `done` | `retry`
- Default: FAIL (code must prove passing)
- Research baseline: 85.4% accuracy vs 52% single-pass (ASE'25)

**Reviewers** (`spec-reviewer-v11`):
- 3-phase: SPEC SUMMARY → CODE SUMMARY → GAP ANALYSIS
- Binary VERDICT: `approved` | `rejected`
- One lens per pass (security / perf / coverage)
- Default: FAIL

---

## 8. Hooks — 13 Enforcement Points

### Execution Order

```
PRE-TOOL:
  Read          → detect-project
  Write|Edit    → guard-write-gates → guard-enforcement
  Task          → guard-effort
  TeamCreate    → fix-team-model
  Bash          → enforce-test-coverage

POST-TOOL:
  Write|Edit    → verify-syntax → track-autonomy
  Write|Edit|Bash → (track-autonomy)
  TaskCreate|Update|List|Get → sync-tasks
  TaskList      → guard-teammate-timeout
  Task          → track-agents
  TeamCreate    → fix-team-model

POST-COMPACT:  → post-compact
STOP:          → session-end
```

### Hook Reference

| Hook | Matcher | Phase | Blocks? | Purpose |
|------|---------|-------|---------|---------|
| **detect-project** | Read | PreToolUse | No | Set `V11_PROJECT` from file path |
| **guard-write-gates** | Write/Edit | PreToolUse | No (advisory) | Task state + plan mode + file ownership warnings |
| **guard-enforcement** | Write/Edit/Bash | PreToolUse | YES (exit 2 for high-risk) | Risk + autonomy + tool policy cascade |
| **guard-effort** | Task | PreToolUse | No (advisory) | Effort level routing suggestion |
| **enforce-test-coverage** | Bash | PreToolUse | Config-dependent | Block deploy without tests |
| **fix-team-model** | TeamCreate/Agent | Pre+Post | No | Safety net for "inherit" model bug (v2.1.72+) |
| **verify-syntax** | Write/Edit | PostToolUse | No (advisory) | Type check, lint, delta memory indexing |
| **track-autonomy** | Write/Edit/Bash | PostToolUse | No | State updates + JSONL audit logging |
| **sync-tasks** | TaskCreate/Update/List/Get | PostToolUse | No | Task JSON + artifact extraction + validation |
| **guard-teammate-timeout** | TaskList | PostToolUse | No | Detect stalled teammates (3-tier) |
| **track-agents** | Task | PostToolUse | No | Agent metrics + escalation |
| **post-compact** | — | PostCompact | No | Re-inject V11 state after context clear |
| **session-end** | — | Stop | No | Save session summary |

### Shared Library (`hooks/lib/common.sh`) — Key Functions

```bash
v11_parse_input()           # Parse hook stdin JSON → V11_* vars
v11_detect_project()        # Set V11_PROJECT from file path
v11_risk_level()            # Classify: high|medium|low
v11_check_risk()            # Block high-risk operations (exit 2)
v11_check_autonomy()        # Return 0 if auto-approved, 1 if needs approval
v11_check_file_ownership()  # Validate against .formation-registry.json
v11_resolve_tool_policy()   # Full cascade: formation → role → agent → hook
# + memory indexing helpers
```

### settings.json Structure (V11 Projects)

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Read",       "hooks": [{"type": "command", "command": ".../detect-project"}] },
      { "matcher": "Write|Edit", "hooks": [{"type": "command", "command": ".../guard-write-gates"},
                                            {"type": "command", "command": ".../guard-enforcement"}] },
      { "matcher": "Task",       "hooks": [{"type": "command", "command": ".../guard-effort"}] },
      { "matcher": "Bash",       "hooks": [{"type": "command", "command": ".../enforce-test-coverage"}] }
    ],
    "PostToolUse": [
      { "matcher": "Write|Edit",               "hooks": [{"type": "command", "command": ".../verify-syntax"},
                                                          {"type": "command", "command": ".../track-autonomy"}] },
      { "matcher": "TaskCreate|Update|List|Get","hooks": [{"type": "command", "command": ".../sync-tasks"}] },
      { "matcher": "TaskList",                  "hooks": [{"type": "command", "command": ".../guard-teammate-timeout"}] },
      { "matcher": "Task",                      "hooks": [{"type": "command", "command": ".../track-agents"}] }
    ],
    "PostCompact": [{ "hooks": [{"type": "command", "command": ".../post-compact"}] }],
    "Stop":        [{ "hooks": [{"type": "command", "command": ".../session-end"}] }]
  },
  "env": {
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"
  }
}
```

---

## 9. Tool Policy Cascade (Deny-Wins)

### 5 Tool Profiles

| Profile | Scope | Agents |
|---------|-------|--------|
| **full** | All tools | planner, architect, optimizer, recovery |
| **coding** | read + write + exec + task | implementer, integrator, security |
| **testing** | read + exec (test-only) + task | tester |
| **readonly** | read + task | reviewer |
| **minimal** | task only | coordinator |

### Resolution Chain (Any Layer Can Deny)

```
Formation defaults (tool_policies.defaults)
  ↓ any deny overrides allow
Role overrides (tool_policies.per_role[role])
  ↓ any deny overrides allow
Agent registry (agents[id].tool_profile)
  ↓ any deny overrides allow
Hook enforcement (guard-enforcement)
  ↓ any deny overrides allow
Autonomy level (v11_check_autonomy)
  ↓
FINAL: DENY if any layer denies
```

### Formation Default Policies

| Formation | Default Profile | Role Overrides | Global Deny |
|-----------|-----------------|----------------|------------|
| new-project | coding | architect: full | group:deploy |
| feature-impl | coding | tester: testing | group:deploy |
| code-review | readonly | — | — |
| security-review | coding | threat-modeler: readonly | group:deploy |
| codebase-audit | readonly | — | — |

---

## 10. 5-Level Autonomy System

| Level | Name | Auto-Approve Scope |
|-------|------|-------------------|
| **A0** | Manual | None |
| **A1** | Guided | Same-category repeats |
| **A2** | Supervised | Approved file globs |
| **A3** | Trusted | All medium-risk + validation |
| **A4** | Autonomous | All non-high-risk; high-risk with history |

**Escalation path**: A0 → A1 at 5 tasks, A1 → A2 at 10, A2 → A3 at 25, A3 → A4 explicit grant.
**De-escalation**: Error → drop 1 level; 2+ errors in 10 min → A0.
**Audit trail**: `~/.agent-metrics/autonomy-audit.jsonl` (global), per-project `.audit-config.json`.

### Audit Entry Format

```json
{
  "timestamp": "ISO-8601",
  "agent_id": "a123456",
  "task_id": "task-05",
  "action": "Write",
  "file": "/path/to/file",
  "diff_summary": "Added 15 lines, removed 3",
  "diff_hash": "sha256:abc123...",
  "autonomy_level": "A2",
  "risk": "medium",
  "approved": true
}
```

**Opt-in full diffs**:
```json
// sessions/{project}/.audit-config.json
{ "capture_diffs": true, "max_diff_size_kb": 50, "retention_days": 30 }
```

---

## 11. Memory System — Semantic Search

### Architecture

```
Sources: spec.md, tasks, notes/*.md, artifacts
  → Chunker (400-token, 80-overlap, heading-aware)
  → SQLite FTS5 (BM25) + Vector embeddings
  → Hybrid search (70% vector + 30% BM25)
  → Results with file + line citations
```

### Storage

- **Location**: `sessions/{project}/.memory-index/memory.sqlite`
- **Chunking**: 400 tokens, 80-token overlap, markdown-heading boundaries
- **Backends** (auto-detected, degrading gracefully):
  1. sentence-transformers (best quality)
  2. TF-IDF with numpy (fallback)
  3. BM25-only FTS5 (keyword fallback)

### Agent Usage

```python
# Agents use MCP tool instead of guessing file paths
project_memory_search("authentication decision", limit=5)
# Returns: matched chunks with file + line citations
```

### Indexing Triggers

- `sync-tasks` hook — on task completion
- `verify-syntax` hook — on markdown writes
- Manual: `./scripts/index-project-memory PROJECT`

### MCP Server

```
~/v11/mcp-tools/memory-search/server.py
```

Exposes: `project_memory_search`, `project_memory_context`

---

## 12. JSON Schemas (8 Validators — Advisory, Never Blocking)

### task-metadata.schema.json

| Property | Type | Required | Values |
|----------|------|----------|--------|
| project | string | YES | — |
| sprint | string | YES | pattern: `sprint-\d{2}-.+` |
| gate | string | NO | pattern: `gate-\d+-.+` |
| risk | enum | YES | low/medium/high |
| type | enum | NO | standard/discovery/finding (default: standard) |
| severity | enum | if type=finding | critical/high/medium/low |
| complexity | enum | if risk=high | novel/complex/medium/routine |
| scope | enum | if risk=high | small/medium/large |
| parallelizable | boolean | NO | default: true |
| agent | string | NO | — |
| artifacts | object | NO | (nested schema) |
| finding | object | if type=finding | (nested schema) |

**Validation rules** (cross-field):
- `risk=high` → `complexity` + `scope` required
- NOT (`complexity=routine` AND `risk∈[medium,high]`)
- `type=finding` → `severity` + `finding` required

### task-state.schema.json (Read-Only)

```json
{
  "total_tasks": 20,
  "completed_tasks": 5,
  "in_progress_count": 3,
  "active_task_ids": ["task-05", "task-08"],  // array, NOT scalar
  "findings_summary": { "critical": 1, "high": 2, "medium": 4, "low": 1 },
  "sprint_breakdown": { "sprint-01-mvp": { "total": 8, "completed": 5 } },
  "artifact_count": 3,
  "total_artifact_size_bytes": 12800
}
```

### formation-registry.schema.json

Validates `.formation-registry.json`:
- `formation`: enum of 12 formation names
- `teammates`: object, max 5 entries
- `heartbeat_interval_minutes`: integer 5-30
- `tool_policies`: nested schema (defaults + per_role)
- Each teammate: `agent`, `agent_id`, `ownership` (directories/files/patterns)

### autonomy-state.schema.json

- `level`: 0-4
- `grants`: array of `{file_glob, expires_at, granted_by, reason}`
- `history`: recent actions + outcomes
- `error_count_window`: count in last 10 min

---

## 13. Scripts Reference (34 Tools)

### Project Management

| Script | Usage | Purpose |
|--------|-------|---------|
| `scaffold PROJECT` | `./scripts/scaffold hekaton` | Create project from templates |
| `status [PROJECT]` | `./scripts/status hekaton --sprint sprint-01` | Progress by sprint/gate |
| `handoff [PROJECT]` | `./scripts/handoff hekaton` | Continuation prompt |
| `plan-sync` | `./scripts/plan-sync hekaton` | Snapshot to `~/.claude/plans/` |
| `plan-resume` | `./scripts/plan-resume hekaton` | Resume from plan file |

### Formation Management

| Script | Purpose |
|--------|---------|
| `create-formation-registry FORMATION PROJECT` | Create `.formation-registry.json` |
| `formation-heartbeat [PROJECT]` | Formation health report |
| `team-status` | Show active Agent Teams |

### Validation & Debugging

| Script | Purpose |
|--------|---------|
| `validate-config [PROJECT]` | Validate JSON against all schemas |
| `resolve-policy AGENT_ID TOOL_NAME` | Debug tool policy resolution chain |
| `v11-compliance-check PROJECT` | 10-gate V11 compliance |
| `v11-compliance-check --scan` | Scan all projects |

### Codebase Audit

| Script | Purpose |
|--------|---------|
| `audit-codebase PROJECT PATH` | Multi-agent parallel audit (5 lenses) |
| `synthesize-findings PROJECT` | Deduplicate + rank findings |
| `findings-to-spec PROJECT` | Convert findings → spec.md tasks |

### Memory & Research

| Script | Purpose |
|--------|---------|
| `index-project-memory PROJECT` | Build/update memory index |
| `maintain-memory-index PROJECT --stats/--prune/--rebuild` | Maintenance operations |

### Benchmarking

| Script | Purpose |
|--------|---------|
| `v11-benchmark [--tier 0/1/2]` | System-level benchmark |
| `audit-query --project P --since 1h` | Query proof-of-work audit trail |

---

## 14. Effort Levels

| Level | When | Default? |
|-------|------|----------|
| **high** | Architecture, security, implementation, bug fixes, refactoring | YES |
| **medium** | Testing, validation, coordination, optimization | No |
| **low** | Formatting, linting, scanning, simple checks | No |

Hook `guard-effort` advises (advisory, never blocks).

---

## 15. Risk Matrix

| Risk | Examples | Action |
|------|----------|--------|
| **Low** | Read files, check status | Proceed |
| **Medium** | Edit code, create files, restart services | Check autonomy grants |
| **High** | Delete data, deploy, auth changes, secrets | Explicit approval required |

---

## 16. Environment Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `V11_HOME` | `~/v11` | V11 root |
| `SESSIONS_ROOT` | `~/sessions` | Project sessions |
| `PROJECT_ROOT` | `~/hekaton-core` | Platform root |
| `V11_AGENT_ID` | (set during spawn) | Current agent instance UUID |
| `V11_PROJECT` | (detected by hooks) | Active project |
| `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` | `"1"` | Enable Agent Teams |

---

## 17. Version History (Selected — v11.0.0 to v11.4.2)

| Version | Date | Key Addition |
|---------|------|-------------|
| **v11.4.2** | 2026-03-08 | Concrete Agent() spawn template; nested delegation; token economy (Opus → Sonnet) |
| **v11.4.1** | 2026-03-08 | Decision router (ASCII tree); 12 situation playbooks; migration tooling |
| **v11.4.0** | 2026-03-07 | Production hardening; plan-sync/resume; DAAO; structured interviews (SCOPE→STACK→AGENTS→RISK→TASKS) |
| **v11.3.0** | 2026-03-06 | Orchestrator journal at `~/.claude/skills/team-orchestrator/journal/` |
| **v11.2.0** | 2026-03-05 | Session orchestrator (6-phase); `/v11` as primary entry point |
| **v11.1.0** | 2026-02-27 | CRITICAL: TeamCreate BEFORE TaskCreate; V10→V11 full rename; 24-bug sprint |
| **v11.0.0** | 2026-02-17 | Artifact handoffs; adversarial verification; schema validation; tool policy cascade; formation heartbeat; semantic memory; agent renaming |

---

## 18. Design Principles

| Principle | Implementation |
|-----------|---------------|
| **Tasks as Source of Truth** | TaskList is the only persistent state; state.md is derived |
| **Deny-Wins Tool Policy** | Any layer can deny; zero default to allow |
| **Artifact Handoffs over Prompts** | Structured metadata beats natural language for agent-to-agent context |
| **Adversarial Verification** | Testers/reviewers default to FAIL; code proves success |
| **File Ownership Registry** | `.formation-registry.json` prevents multi-agent collisions |
| **Memory over Hardcoding** | Agents query `project_memory_search` instead of guessing paths |
| **Risk-Gated Autonomy** | Autonomous systems require proof of capability (5 levels) |
| **Formation Patterns** | Pre-built, tested coordination templates over ad-hoc spawning |
| **Hybrid Search** | 70% semantic + 30% BM25 for robustness against vocabulary mismatch |

---

## 19. Patterns Reference

### Discovery Task Pattern

```python
# Phase 1: Discovery teammate shares findings
TaskCreate(
    subject="[DISCOVERY] Analyze War Room ZMQ topology",
    metadata={
        "project": "hekaton",
        "sprint": "sprint-01-foundation",
        "risk": "low",
        "type": "discovery"
    }
)
TaskUpdate(
    taskId="discovery-task-01",
    status="completed",
    metadata={
        "artifacts": {
            "trace_id": "uuid",
            "summary": "ZMQ topology findings",
            "handoff_note": "Use DEALER-ROUTER for async reply; PUSH-PULL for fire-and-forget"
        }
    }
)
```

### Nested Delegation Pattern (v11.4.2)

```python
# Team lead spawns background subagent
Agent(
    prompt="Analyze ZMQ latency on ipc:// socket. Report p50/p95/p99.",
    subagent_type="performance-optimizer",
    run_in_background=True
)
# Subagent reports back via SendMessage(to="team-lead")
```

### Formation Chaining (Sprints)

```
Sprint 01: new-project formation (scaffold + schema)
Sprint 02: feature-impl formation (debate loop)
Sprint 03: security-review formation (SITREP encryption)
Sprint 04: codebase-audit formation (pre-G5 review)
```

---

## 20. Integration Points for Hekaton

### What Hekaton Should Adopt Verbatim

| Component | Adoption Priority | Notes |
|-----------|-------------------|-------|
| **Task schema** (complexity, scope, risk, artifacts, type=finding) | CRITICAL | Enables routing, Bayesian updates, adversarial verification |
| **5-level autonomy** (A0-A4) | CRITICAL | Gate-progression maps to autonomy level increase |
| **Artifact handoff** (trace_id, handoff_note, api_contract) | CRITICAL | War Room personas need structured output passing |
| **Formation heartbeat** (3-tier timeout) | HIGH | 24hr endurance runs require stall detection |
| **Adversarial verification** (tester defaults FAIL) | HIGH | Auditor persona IS adversarial tester |
| **File ownership registry** | HIGH | Prevents War Room agent collision on shared files |
| **Memory search** (MCP tool) | MEDIUM | Track cross-mission patterns in episodic tier |
| **Tool policy cascade** (deny-wins) | MEDIUM | Control which agents can touch which infra |
| **Proof-of-work audit trail** | LOW | Useful post-G5 for compliance |

### What Hekaton Replaces / Extends

| V11 Component | Hekaton Equivalent | Notes |
|---------------|-------------------|-------|
| `spec-tester-v11` | **Auditor persona** (Qwen2.5-Coder-14B-Instruct AWQ-INT4) | On-GH200, issues PASS/FAIL via ZMQ |
| `spec-implementer-v11` | **Sapper persona** (Qwen2.5-Coder-32B-Instruct AWQ-INT4) | On-GH200, builds artifacts |
| `spec-architect-v11` | **Architect persona** (Llama-3.3-70B-Instruct AWQ-INT4) | On-GH200, routes tasks |
| `spec-reviewer-v11` | No direct equivalent | Covered by Auditor in War Room |
| Formation `feature-impl` | **War Room debate loop** | asyncio Actor-Model replaces formation pattern |
| `project_memory_search` MCP | **6-tier memory system** | pgvector episodic + semantic (Track 2, G7) |
| `sync-tasks` hook | **SITREP sync + mission tracking** | PostgreSQL-based, with encryption |
| LangGraph checkpointing | **24hr endurance hook** | Already in requirements.txt |
| `V11_AGENT_REGISTRY.json` | **VCV registry** | Capability vectors instead of agent profiles (Track 2, G11) |
| Formation heartbeat | **asyncio monitor coroutine** | Polls ZMQ bus health, not file timestamps |

### Key Integration Rules

1. **Use V11 task schema** for all Hekaton work tasks — complexity, scope, risk, artifacts
2. **Map gate progression to autonomy level** — G0=A1, G3=A2, G5=A3, G11=A4
3. **Implement finding tasks** for all gate review output (type=finding, severity=critical/high)
4. **One file owner per War Room module** — use `.formation-registry.json` pattern
5. **Artifact handoffs between Claude agents** — hekaton-swarm hands off to hekaton-bridge using trace_id
6. **Run adversarial verification on every SITREP** — Auditor is adversarial by default
7. **Memory search before spawning new agents** — check episodic tier for prior mission patterns

---

## 21. Critical Implementation Warnings

1. **TeamCreate FIRST** — tasks created before team are invisible to teammates (separate task lists)
2. **Schema validation is advisory** — violations print warnings but don't block; hook does NOT enforce schema directly
3. **Deny-wins requires ALL 5 layers** — partial implementation gives false security
4. **Memory index is not a task list** — it's a search cache; never use it as source of truth
5. **Heartbeat requires active monitoring** — it's a loop, not a one-time check
6. **Autonomy levels require history** — A3/A4 need proven track record, not just count
7. **Artifact trace_id must propagate** — downstream agents verify same trace; broken trace breaks provenance
8. **state.md is read-only** — auto-generated by `sync-tasks` hook; manual edits will be overwritten
9. **guard-write-gates is advisory only** — ownership violations print warnings, not blocks; guard-enforcement is the enforcer
10. **post-compact is critical for long sessions** — without it, V11 state is lost after context clear

---

*Audit complete. All V11 patterns catalogued for Hekaton harness integration.*
*Source: `~/v11/` | Auditor: Explore agent (very thorough) | Date: 2026-03-18*
