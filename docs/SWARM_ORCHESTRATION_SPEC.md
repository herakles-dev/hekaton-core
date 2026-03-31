# Hekaton Swarm Orchestration Spec

> **The Endgame**: 10 models, zero idle cycles, every agent contributes to every mission.
> Not a relay race — an orchestra.

## Core Principle

GPU time is paid by the hour. Every idle model-second is wasted money. The orchestration
engine's job is to keep ALL 10 models productively occupied at ALL times during a mission.

At 5 minutes per mission on Formation D ($2.49/hr GH200):
- 10 models × 5 min = 50 model-minutes available
- Current system uses ~12 model-minutes (4 active models × 3 min average)
- **Utilization: 24%**
- Target: **80%+** utilization of available model-compute

---

## The Orchestra Model

### Mission Lifecycle Phases

Every mission flows through 5 phases. Each phase uses a different subset of models.
The key insight: phases OVERLAP — while the Sapper codes, the Worker builds the code map.

```
Phase 0: PLAN          [Architect + Command]           ~5s
Phase 1: INTEL         [Researcher + Worker + Reasoner + Executor + Command]  ~3s parallel
Phase 2: BUILD+REVIEW  [Sapper ↔ Auditor (loop)] + [Worker background]       ~30-180s
Phase 3: GATE          [Auditor_2 + Worker + Reasoner + Executor + Researcher] ~3s parallel
Phase 4: LEARN         [Worker + Researcher]           ~2s parallel (overlaps Phase 0 of next task)
```

### Phase 0: PLAN (Architect + Command)

**Who:** Architect (14B), Command (7B)
**When:** Start of mission
**Duration:** ~5 seconds

```
Directive arrives (e.g., "Build a Flask task manager with auth")
    ↓
Architect (14B) decomposes into task list with DEPENDS_ON, FILES_PRODUCED
    ↓
Command (7B) reviews the plan:
  - Classifies each task: SIMPLE (→ secondary lane) or COMPLEX (→ primary lane)
  - Checks task ordering: are dependencies satisfied?
  - Flags integration risks: "Task 4 imports from Task 2 — ensure API contract"
  - Assigns: which lane, what priority
    ↓
OUTPUT: Annotated task list with routing + risk flags
```

**Why Command matters:** The Architect is a planner, not an orchestrator. It produces a
list but doesn't think about execution strategy. Command is the tactical coordinator —
it knows that a 7B Sapper can handle "create models" but not "implement JWT auth".

### Phase 1: INTEL (5 agents in parallel)

**Who:** Researcher, Worker, Reasoner, Executor, Command
**When:** Before EACH task in the debate loop (not just the first)
**Duration:** ~3 seconds (all parallel)

```
Task N received (e.g., "Create CRUD API endpoints using models from Task 1")
    ↓ PARALLEL DISPATCH (all start simultaneously):

Researcher ──► Athenaeum + Gemini: "Flask CRUD patterns, SQLAlchemy session management"
  OUTPUT: RESEARCH BRIEF with exact import statements and API references

Worker ──► Reads all project files, builds:
  OUTPUT: CODE MAP — function registry, import graph, class hierarchy
  OUTPUT: DEPENDENCY CHECKLIST — "you need: from models import User, Task, db"

Reasoner ──► Analyzes task requirements:
  OUTPUT: APPROACH ADVISORY — "Use Flask Blueprint pattern, not direct app routes.
           Task 1 used create_app() factory — you must follow the same pattern."

Executor ──► Pre-checks execution environment:
  OUTPUT: RUNTIME ADVISORY — "Test command should be: pytest tests/test_api.py -v.
           SQLite DB will be at /app/test.db. Flask test client requires app_context."

Command ──► Cross-references with task plan:
  OUTPUT: INTEGRATION NOTES — "Task 3 depends on Task 1's User model. Task 4 will
           import from this file — expose routes via Blueprint, not direct @app.route."
    ↓
ALL 5 OUTPUTS MERGED INTO "INTELLIGENCE BRIEF" (~800 tokens)
    ↓
Sapper receives: task description + intelligence brief + existing file context
```

**Why this changes everything:** The Sapper currently enters round 1 blind — it has the
task description and a truncated file dump. With the intel swarm, it gets:
- Exact import statements it needs (from Researcher)
- A map of every function in the project (from Worker)
- The recommended approach (from Reasoner)
- The test command and runtime setup (from Executor)
- Integration constraints from the task plan (from Command)

This should eliminate most round-1 failures. The Sapper's first attempt should be
significantly better, reducing total debate rounds from avg 3-4 to avg 1-2.

### Phase 2: BUILD + REVIEW (Sapper ↔ Auditor loop, Worker background)

**Who:** Sapper (14B), Auditor (7B), Worker (3B background)
**Secondary lane:** Sapper_2 (7B), Auditor_2 (7B)
**When:** The core debate loop
**Duration:** ~30-180 seconds per task

```
ROUND 1:
  Sapper (14B) generates code ────────────────────── ~10-30s
    MEANWHILE: Worker updates code map in background
  Sandbox executes code ──────────────────────────── ~5-60s
  Auditor reviews code + test results ────────────── ~5-10s
    ↓
  IF PASS → Phase 3 (GATE)
  IF FAIL:
    ↓ PARALLEL (before Sapper retries):
    Reasoner ──► Logic analysis of the failure
    Executor ──► Test output analysis + fix suggestion
    Researcher ──► Gemini research on error pattern
    ↓
    All feedback merged → Sapper receives enriched FAIL context

ROUND 2:
  Sapper retries with: Auditor feedback + Reasoner advisory + Executor advisory + Research
  SPECULATIVE: Sapper_2 ALSO retries with a DIFFERENT approach
    ↓
  Both sandbox-executed → Both reviewed → Best result wins

ROUND 3+ (if needed):
  Same pattern, but with accumulated context from all prior rounds
  Research escalates to WebSearch if Gemini already tried for same error
```

**The speculative execution model:** On round 2+, BOTH Sappers try to fix the code.
The primary Sapper (14B) follows the Auditor's REQUIRED_FIX literally.
The secondary Sapper (7B) gets the Reasoner's alternative approach.
Whichever passes first (or scores higher) wins.

This is like branch prediction in CPUs — compute is cheap, correctness is expensive.
Running two attempts in parallel costs 0 extra wall time (they run simultaneously)
but doubles the chance of finding a working solution.

**Worker as background code mapper:** While the Sapper generates code (10-30 seconds),
the Worker has nothing to do. Use that time to scan all project files and update the
code map. The next round's intelligence brief will have fresh data.

### Phase 3: GATE (6-model review swarm)

**Who:** Auditor_2, Worker, Reasoner, Executor, Researcher, Command
**When:** After Auditor says PASS on a task
**Duration:** ~3 seconds (all parallel)

This is the POST-TASK REVIEW GATE. The Auditor's PASS is necessary but not sufficient.
Before committing, 6 models review in parallel:

```
SAPPER'S CODE PASSED AUDITOR REVIEW
    ↓ PARALLEL REVIEW SWARM:

Auditor_2 ──► INTEGRATION CHECK
  "Does this code break any existing files? Import conflicts? Name collisions?"
  Reviews: new code vs all prior task outputs
  OUTPUT: APPROVE / FLAG {specific conflict}

Worker ──► DEPENDENCY CHECK
  "Are all imports satisfied? Any circular dependencies? Missing __init__.py?"
  Compares: new imports against project code map
  OUTPUT: APPROVE / FLAG {missing import or circular dep}

Reasoner ──► LOGIC CHECK
  "Is the implementation approach consistent with prior tasks?"
  Reviews: architectural patterns across all files
  OUTPUT: APPROVE / FLAG {pattern inconsistency}

Executor ──► RUNTIME CHECK
  "Will the integration test pass? Any obvious runtime issues?"
  Predicts: based on new code + existing code + test patterns
  OUTPUT: APPROVE / FLAG {predicted runtime failure}

Researcher ──► PATTERN CHECK
  "Does this match known working patterns from memory/Athenaeum?"
  Cross-references: against episodic memory + Athenaeum library
  OUTPUT: APPROVE / FLAG {anti-pattern detected}

Command ──► PLAN COMPLIANCE CHECK
  "Does this satisfy the Architect's success criteria for this task?"
  Cross-references: code output vs task specification
  OUTPUT: APPROVE / FLAG {unmet criterion}
    ↓
CONSENSUS ENGINE:
  6 verdicts weighted by role confidence:
    Auditor_2 (integration): weight 3 (highest — catches real breaks)
    Worker (dependency): weight 2
    Reasoner (logic): weight 1
    Executor (runtime): weight 2
    Researcher (pattern): weight 1
    Command (compliance): weight 1

  Total weight: 10
  APPROVE threshold: >= 7 (at least Auditor_2 + Executor + one other must approve)
    ↓
  IF APPROVE: commit code, proceed to Phase 4
  IF REQUEST_CHANGES: Sapper gets ONE revision round with all flags
  IF BLOCK (weight < 4): escalate to Gemini Flash for deep review
```

**Why weighted consensus:** Not all reviews are equal. Auditor_2 catching a broken import
is more critical than Researcher noting an unusual pattern. The weights ensure that
integration and runtime checks have veto power.

### Phase 4: LEARN (Worker + Researcher, overlaps next task)

**Who:** Worker, Researcher
**When:** After task committed, overlapping with Phase 0 of the next task
**Duration:** ~2 seconds

```
TASK COMMITTED SUCCESSFULLY
    ↓ PARALLEL:

Worker ──► PATTERN EXTRACTION
  "What error→fix patterns appeared in this debate?"
  Extracts: error pattern, fix applied, library used, time to fix
  Writes: to episodic memory for future retrieval

Worker ──► CODE MAP UPDATE
  Updates the project-wide code map with new/modified files
  Available immediately for Phase 1 of the next task

Researcher ──► KNOWLEDGE GAP DETECTION
  "What did the Sapper NOT know that Gemini had to teach it?"
  If a research advisory was used and the fix worked:
    Write the pattern to semantic memory for permanent retention
  This becomes a "lesson learned" that helps ALL future missions
```

**Why this matters for compound intelligence:** The memory system (G7) showed +14%
improvement with episodic recall. But currently, episodes are written AFTER the mission
completes, not after each task. Writing patterns after EVERY task means task 4 can
benefit from task 2's lessons within the same mission. This is intra-mission learning.

---

## Model Utilization Matrix

For a typical 5-task mission with 3 rounds average per task:

| Phase | Arch | Sap | Sap2 | Aud | Aud2 | Cmd | Work | Reas | Exec | Res | Total Active |
|-------|------|-----|------|-----|------|-----|------|------|------|-----|-------------|
| 0 PLAN | **X** | . | . | . | . | **X** | . | . | . | . | 2/10 |
| 1 INTEL | . | . | . | . | . | **X** | **X** | **X** | **X** | **X** | 5/10 |
| 2 BUILD r1 | . | **X** | . | . | . | . | **X** | . | . | . | 2/10 |
| 2 REVIEW r1 | . | . | . | **X** | . | . | . | . | . | . | 1/10 |
| 2 FAIL consult | . | . | . | . | . | . | . | **X** | **X** | **X** | 3/10 |
| 2 BUILD r2 | . | **X** | **X** | . | . | . | **X** | . | . | . | 3/10 |
| 2 REVIEW r2 | . | . | . | **X** | . | . | . | . | . | . | 1/10 |
| 3 GATE | . | . | . | . | **X** | **X** | **X** | **X** | **X** | **X** | 6/10 |
| 4 LEARN | . | . | . | . | . | . | **X** | . | . | **X** | 2/10 |

**Average utilization across phases: ~2.8/10 = 28%**

But phases overlap! When BUILD is happening (30s), INTEL for the next task can prep:

| Time | Primary Lane | Secondary Lane | Background |
|------|-------------|---------------|------------|
| 0-3s | PLAN (Arch+Cmd) | idle | idle |
| 3-6s | INTEL (5 agents) | idle | idle |
| 6-36s | BUILD (Sapper) | idle | Worker: code map |
| 36-46s | REVIEW (Auditor) | idle | idle |
| 6-46s | — | BUILD (Sapper_2 on simple task) | — |
| 46-49s | GATE (6 agents) | GATE (if Sapper_2 done) | — |
| 49-51s | LEARN (2 agents) | — | INTEL for next task |

**With overlapping: ~50-60% effective utilization.** Major improvement from 24%.

---

## Implementation Phases

### Phase A: Review Gate (Task 17b) — HIGHEST IMPACT

Post-task 6-model review swarm. This is the quality gate that catches integration
errors before they cascade to later tasks.

**Deliverable:** `war-room-gh200/formations/review_gate.py`
**Changes:** Hook into `_run_loop_producer` after PASS, before commit
**Models used:** Auditor_2, Worker, Reasoner, Executor, Researcher, Command
**Latency added:** ~3 seconds per task pass

### Phase B: Intelligence Swarm (Pre-build briefing)

5-agent parallel intelligence gathering before each Sapper round 1.

**Deliverable:** `war-room-gh200/formations/intel_swarm.py`
**Changes:** Hook into `_run_loop_producer` before first Sapper call
**Models used:** Researcher, Worker, Reasoner, Executor, Command
**Latency added:** ~3 seconds per task (parallel, not sequential)

### Phase C: Code Map Generator (Background)

Worker builds and maintains a structured code map of the entire project.

**Deliverable:** `war-room-gh200/formations/code_map.py`
**Changes:** Background coroutine in FormationRunner that runs during Sapper generation
**Models used:** Worker (3B, ~2 seconds per scan)
**Data:** Stored in workspace, injected into all agent contexts

### Phase D: Speculative Dual-Sapper (Round 2+)

Both Sappers race to fix the code on retry rounds.

**Deliverable:** Modify `_run_loop_producer` to dispatch to both Sapper and Sapper_2
**Changes:** Parallel VLLMBackend.generate() calls, first-PASS-wins
**Models used:** Sapper (14B) + Sapper_2 (7B)
**Latency:** Zero added (parallel execution)

### Phase E: Continuous Learning (Post-task)

Worker extracts error→fix patterns, Researcher detects knowledge gaps.

**Deliverable:** `war-room-gh200/formations/learn.py`
**Changes:** Hook into FormationRunner after task commit
**Models used:** Worker + Researcher
**Data:** Written to episodic + semantic memory tiers

### Phase F: Consensus Engine

Weighted voting system for the review gate + final verdict decisions.

**Deliverable:** Part of review_gate.py
**Models used:** All reviewers
**Logic:** Weighted verdicts with role-based confidence scores

---

## Execution Order

```
DONE:    [12] Secondary topology (dual-lane)
RUNNING: [13] Support layer (on-demand agents)
RUNNING: [14] Mid-debate research (Gemini + WebSearch)
         ↓ adversarial review on both
NEXT:    [A] Review gate (6-model post-task review)
         [B] Intelligence swarm (5-model pre-build briefing)
         ↓ these are the two highest-impact additions
THEN:    [C] Code map generator (Worker background)
         [D] Speculative dual-Sapper
         ↓ these maximize model utilization
THEN:    [E] Continuous learning (post-task pattern extraction)
         [F] Consensus engine (weighted voting)
         ↓ these compound intelligence over time
FINALLY: [16] Integration test + full adversarial review
         [GH200] Benchmark run with full 10-agent orchestra
```

---

## Success Metrics

| Metric | Current (4-agent) | Target (10-agent orchestra) |
|--------|-------------------|----------------------------|
| Model utilization | 24% | 60%+ |
| Round 1 PASS rate | ~20% | 50%+ (intel swarm effect) |
| Average rounds to PASS | 3-4 | 1.5-2.5 |
| Cross-file integration errors | Common | Rare (review gate catches) |
| L3 benchmark PASS rate | 40-60% (estimated) | 70%+ |
| L4 benchmark PASS rate | 15-30% (estimated) | 40%+ |
| L5 full-stack PASS rate | 10-20% (estimated) | 25%+ |
| Research utilization | 1 call/mission | 5-8 calls/mission |
| Gemini cost per mission | ~$0.001 | ~$0.005-0.01 |

---

## Key Design Decisions

1. **No new ZMQ topology for support agents.** They're called via HTTP, not ZMQ.
   ZMQ is for the debate loop (sequential message passing). Support agents are
   stateless HTTP calls that return a text advisory.

2. **Parallel dispatch, not sequential.** All intel/review calls use asyncio.gather().
   10 parallel HTTP calls to local vLLM complete in the time of the slowest one.

3. **Advisory injection, not control flow.** Support agents produce TEXT that's
   injected into the Sapper's context. They don't make routing decisions or control
   the debate loop. This keeps the architecture simple and debuggable.

4. **Weighted consensus, not unanimous.** A 3B Worker flagging a style issue
   shouldn't block a submission that the 7B Auditor approved. Weights encode
   the trust hierarchy.

5. **Budget-free for local models.** Gemini has call limits. Local models have
   ZERO incremental cost. Call them as often as useful. The only constraint is
   latency (keep parallel calls under 5 seconds).

6. **Code map is the shared brain.** Instead of each agent independently reading
   project files, the Worker maintains a structured code map that all agents receive.
   This is cheaper (one model reads files, all benefit) and more consistent
   (everyone sees the same view of the project).
