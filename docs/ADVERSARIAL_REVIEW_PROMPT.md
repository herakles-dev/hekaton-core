# Hekaton Final Adversarial Review — GH200 Deployment Gate

> Paste this entire file as the first message in a fresh Claude Code session.
> Working directory: $PROJECT_ROOT

---

## YOUR MISSION

You are the final gate before deploying Hekaton's 10-LLM autonomous coding system to a $2.49/hr GH200 GPU. Your job: find every bug, gap, mismatch, and failure mode that will cause the system to crash, hang, or produce garbage when 10 models run a real project build.

**If you find nothing, we ship. If you find something, we fix before shipping.**

You are NOT building anything. You are DESTROYING — finding what breaks. You have no loyalty to the code. Every line is suspect until proven correct.

## WHAT HEKATON IS

An autonomous software development system:
- 10 LLM models on a GH200 GPU (96GB HBM3e, ~87GB used)
- Models debate via ZeroMQ IPC to build software projects
- Planning Swarm (Phase 0): 10 parallel Gemini research calls + multi-round architecture debate + skeleton generation
- Intel Swarm (Phase 1): 5 agents brief the Sapper before each task
- Debate Loop (Phase 2): Sapper writes code, Executor runs it, Auditor reviews — loop until PASS
- Speculative Dual-Sapper: two code generators race on retry rounds
- Review Gate (Phase 3): 6 models review code before committing
- Continuous Learning (Phase 4): error patterns stored for next task
- Mid-debate Research: Gemini Flash called on every FAIL round

## FORMATION D "PRECISION SWARM" — THE 10 AGENTS

| Agent | Model | Port | Role | Context |
|-------|-------|------|------|---------|
| architect | Phi-4 14B AWQ | 8000 | Plans tasks | 8192 |
| sapper | Qwen2.5-Coder-14B AWQ | 8001 | Writes code | 8192 |
| auditor | DeepSeek-R1-7B AWQ | 8002 | Reviews code | 8192 |
| sapper_2 | Qwen2.5-Coder-7B AWQ | 8010 | Secondary coder | 8192 |
| auditor_2 | DeepSeek-R1-7B AWQ | 8011 | Integration review | 4096 |
| command | Qwen2.5-7B AWQ | 8050 | Task routing | 4096 |
| research | Qwen2.5-3B AWQ | 8060 | Athenaeum queries | 4096 |
| worker | Qwen2.5-3B AWQ | 8020 | Dependency analysis | 4096 |
| reasoner | Qwen2.5-3B AWQ | 8030 | Logic analysis | 4096 |
| executor | Qwen2.5-3B AWQ | 8040 | Test advisory | 4096 |

## WHAT WAS JUST BUILT (Sprint 29)

1. **Planning Swarm** (`war-room-gh200/formations/planning_swarm.py`) — new module, 3-phase planning
2. **Gate Pre-Flight** (`docs/GATE_PREFLIGHT_10AGENT.md`) — 15-gate verification, all pass after fixes
3. **4 Root Cause Fixes** applied:
   - RC1: Widened `_support_roles` → on_demand_ctx now includes sapper_2, auditor_2, researcher
   - RC2: Deploy script ctx lengths raised from 2048→4096 for support models
   - RC3: on_demand_ctx now has language, task_plan, project_context, existing_files
   - RC4: Context budget reduced (project_context 4000, KB 1000, skeleton 2500)
4. **Concurrency fixes**: Gemini semaphore(3), ZMQ cleanup try/except, 429 backoff

## YOUR REVIEW PROTOCOL

Launch these 5 specialist subagents IN PARALLEL. Each traces a different failure vector.
Wait for all 5 to complete. Synthesize findings. If any CRITICAL/HIGH found, list exact fixes.

### Agent 1: "domino-tracer" (code-quality-engineer)

```
TRACE THE FULL EXECUTION PATH for a Node.js pinball project build on GH200.

Start at: project_runner.py run_project(goal="Build a pinball game", language="node")
End at: final ProjectResult returned

For EVERY function call in the chain, verify:
1. The variable NAMES match between caller and callee
2. The TYPES match (str where str expected, dict where dict expected)
3. None/empty handling exists (what if the value is None? Empty string? Empty dict?)
4. The RETURN value is used correctly by the caller

Specific paths to trace:
- run_project() → _should_use_planning_swarm() → run_planning_swarm() → parse_architect_project()
- Skeleton + KB injection into full_task string → run_formation_debate() → FormationRunner.run()
- FormationRunner.run() builds on_demand_ctx → _build_lane_coros() → _run_loop_producer()
- _run_loop_producer() → gather_intelligence() → 5 agent briefs → merge → inject into task
- _run_loop_producer() → speculative_sapper() → both Sappers race
- _run_loop_producer() → run_review_gate() → 6 reviewers → consensus
- post_task_learn() → memory write

For each handoff, write: CALLER(file:line) → CALLEE(file:line) | variable: TYPE | PASS/FAIL

Also verify: Does the "research" slot name vs "researcher" role name cause any persona routing
failures? Trace how formation_bridge.build_system_prompts() resolves the prompt for the
"research" slot and whether backend.generate("research", ...) routes to port 8060 correctly.

Files to read:
- war-room-gh200/zmq_broker/project_runner.py (full file)
- war-room-gh200/formations/runner.py (lines 232-750, 1394-end)
- war-room-gh200/formations/planning_swarm.py (full file)
- war-room-gh200/formations/intel_swarm.py (full file)
- war-room-gh200/formations/review_gate.py (full file)
- war-room-gh200/formations/speculative_sapper.py (full file)
- war-room-gh200/formations/formation_bridge.py (full file)
- war-room-gh200/formations/on_demand.py (full file)
- scripts/war-room-mock/adversarial_loop_gh200.py (VLLMBackend class, lines 405-625)
```

### Agent 2: "context-budget-auditor" (code-quality-engineer)

```
CALCULATE the exact token budget for the Sapper on task 2 of an 8-task pinball project.

Token estimation: 1 token ≈ 4 chars (from estimate_tokens() in adversarial_loop_gh200.py:327)

For EACH injection point, read the code and calculate max chars:
1. System prompt: Read config/prompts/sapper/large.md — count chars
2. Task description: Estimate from pinball benchmark YAML task description
3. Progress header: Calculate for 1 completed task
4. Project context: Now capped at 4000 chars (project_runner.py)
5. Code map brief: Read how build_code_map works, estimate output size
6. Skeleton injection: Now capped at 2500 chars (project_runner.py)
7. KB injection: Only task 1, so 0 for task 2
8. Intel brief: Capped at 3200 chars (intel_swarm.py _BRIEF_CHAR_LIMIT)
9. Memory context: 500 token budget (retrieval.py)
10. Worker pre-analysis advisory: Read consult_worker output size
11. Auditor feedback (round 2+): Read build_sapper_context() truncation

Sum all. Compare against:
- Sapper max_model_len: 8192 tokens
- Sapper max_tokens (response): 4096 tokens
- VLLMBackend effective_max_tokens = min(4096, 8192 - input_tokens - 16)

ALSO calculate for the AUDITOR (same task, same round):
- System prompt: Read config/prompts/auditor/medium.md
- User message: "Task: {task}\n\nSubmission (round N):\n{sapper_output}"
- Auditor max_model_len: 8192 tokens
- Auditor max_tokens: 2048

ALSO calculate for SUPPORT AGENTS (worker, reasoner, executor, command):
- Their max_model_len: 4096 tokens (from gh200-deploy.sh)
- Their prompts are SHORT (~200 tokens) + user message (~300-500 tokens)
- Do they fit? What's the margin?

ALSO check auditor_2 in review gate:
- max_model_len: 4096
- Review prompt includes code (up to 3000 chars) + project_context (up to 3000 chars)
- Does 3000 + 3000 + system_prompt exceed 4096 tokens?

Report: for each persona, {input_tokens} + {response_tokens} vs {max_model_len} → PASS/FAIL
```

### Agent 3: "concurrency-stress-tester" (code-quality-engineer)

```
FIND every place where multiple async operations hit the same resource simultaneously.

1. Read ALL asyncio.gather() call sites in:
   - war-room-gh200/formations/planning_swarm.py
   - war-room-gh200/formations/intel_swarm.py
   - war-room-gh200/formations/review_gate.py
   - war-room-gh200/formations/speculative_sapper.py
   - war-room-gh200/formations/runner.py

   For each: How many coroutines? Do they hit the SAME vLLM port? If 5 agents
   all call backend.generate() simultaneously, do they all go to different ports
   (safe) or do some share a port (queue contention)?

2. Read VLLMBackend._generate_local() in scripts/war-room-mock/adversarial_loop_gh200.py:
   - Is there a lock/semaphore? (There shouldn't be — it's async HTTP)
   - What happens if 6 review_gate calls hit 6 different ports simultaneously?
   - What happens if 2 speculative_sapper calls hit ports 8001 and 8010?
   - Does aiohttp.ClientSession handle this correctly with one shared session?

3. Check for event loop blocking:
   - Any synchronous file I/O inside async functions? (os.path.exists, open())
   - Any time.sleep() instead of asyncio.sleep()?
   - Any CPU-bound computation in the hot path?

4. Check the Gemini semaphore:
   - Read planning_swarm.py run_discover() — is the semaphore created per-call?
   - What happens if run_discover() is called from two different projects simultaneously?
   - Does the 429 backoff in research_via_gemini (mid_debate_research.py) use asyncio.sleep?

5. ZMQ socket lifecycle:
   - Read runner.py FormationRunner.run() lines 1440-1460
   - Are IPC sockets cleaned up in a finally block?
   - What if the process crashes between socket creation and cleanup?
   - Is there a stale socket detector?

6. File descriptor count:
   - Count ZMQ sockets created for precision-swarm topology (primary + secondary lanes)
   - Count aiohttp connections (1 session, N ports)
   - Is ulimit -n 1024 sufficient? If not, what's the minimum?

Report each finding as: WHERE | WHAT | RISK (critical/high/medium/low) | FIX
```

### Agent 4: "formation-wiring-auditor" (code-quality-engineer)

```
VERIFY that all 10 agents are correctly wired end-to-end for Formation D.

For EACH of the 10 agents, trace:

1. DEFINITION: Read config/formations/precision-swarm.yaml
   - slot_name, role, port_start, prompt_tier, config path

2. PROMPT LOADING: Read formation_bridge.build_system_prompts()
   - For slot "research" (role="researcher"): what prompt file does it resolve to?
   - Does agents/research.md exist? Or does it fall back to agents/researcher.md?
   - Trace the exact fallback chain: prompt_file → base_name.md → generic

3. PORT ROUTING: Read formation_bridge.build_persona_ports() + build_port_model_names()
   - Each slot maps to a port. The port maps to a model_name.
   - When VLLMBackend.generate("sapper_2", ...) is called, trace:
     port = _persona_ports["sapper_2"] → 8010
     model_name = _port_model_names[8010] → ???
   - Does model_name match what vLLM serves on that port?
   - In gh200-deploy.sh, what --served-model-name does port 8010 get?

4. ON-DEMAND CONTEXT: Read runner.py lines 1467-1500 (after RC1 fix)
   - Which slots end up in on_demand_ctx["persona_ports"]?
   - Which are excluded (core debate actors from primary topology)?
   - The primary topology is "architect->research->sapper->auditor->sapper(loop)"
   - So core actors = {architect, research, sapper, auditor}
   - Remaining = {sapper_2, auditor_2, command, worker, reasoner, executor}
   - Are all 6 remaining in on_demand_ctx? Verify by reading the code.

5. REVIEW GATE AVAILABILITY: Read runner.py _review_gate_available()
   - _REVIEW_GATE_ROLES = {auditor_2, executor, worker, reasoner, researcher, command}
   - How many of these 6 are in on_demand_ctx after RC1 fix?
   - "researcher" is NOT a slot name — it's a role. The slot is "research".
   - Does on_demand_ctx have key "researcher" or "research"?
   - If "research", does review_gate.py check for "researcher" and miss it?
   - THIS IS THE MOST IMPORTANT CHECK. Trace exactly.

6. SPECULATIVE SAPPER: Read speculative_sapper.py sapper_2_available()
   - Checks on_demand_ctx for "sapper_2" in ports or prompts
   - After RC1 fix, is "sapper_2" in on_demand_ctx["persona_ports"]? Verify.

7. INTEL SWARM DISPATCH: Read intel_swarm.py gather_intelligence()
   - Calls backend.generate("researcher", ...) — but port is registered as "research"
   - Does VLLMBackend find port for persona "researcher"? Or does it KeyError?
   - What's the exact lookup: self._persona_ports["researcher"] → ???

Report a 10-row table: Agent | Port Routable | Prompt Loaded | In on_demand_ctx | Intel Swarm | Review Gate | Speculative | VERDICT
```

### Agent 5: "error-recovery-fuzzer" (code-quality-engineer)

```
For each of these 15 failure scenarios, trace the EXACT code path and verify
the system survives (doesn't crash, hangs, or corrupt state):

PLANNING PHASE:
1. GEMINI_API_KEY is empty → does planning swarm skip discover? Does debate still run?
2. All 10 Gemini calls return 429 → does planning swarm degrade? What does Architect see?
3. run_debate() Architect generates invalid Format B (no TASK blocks) → what happens?
4. run_scaffold() Sapper generates empty output → what happens?
5. Planning swarm raises unexpected Exception → does fallback to single-Architect work?

DEBATE LOOP:
6. vLLM on port 8001 (sapper) is down → backend.generate() raises → what happens?
7. Auditor produces output with no PASS/FAIL keyword → verdict extraction returns what?
8. ZMQ inbox.recv_string() times out → does _run_loop_producer handle it?
9. Sapper produces code that crashes the Docker executor → sandbox returns what?
10. All 5 debate rounds produce FAIL → what's the final TaskResult?

SUPPORT AGENTS:
11. Intel swarm: all 5 agents fail → task proceeds without brief? Verify.
12. Review gate: auditor_2 flags BLOCK → entire submission marked FAIL? Verify path.
13. Speculative sapper: both Sappers timeout → fallback to single-Sapper? Verify.
14. Mid-debate research: Gemini + WebSearch both fail → Sapper retries without advisory?
15. Memory retriever: PostgreSQL is down → project still runs? Verify HAS_MEMORY_RETRIEVAL check.

For each scenario, write:
SCENARIO N: {description}
CODE PATH: {file:line → file:line → ...}
OUTCOME: {what happens}
VERDICT: PASS (survives) / FAIL (crashes or hangs)
FIX: {if FAIL, what to fix}

Files to read:
- war-room-gh200/zmq_broker/project_runner.py (run_project function)
- war-room-gh200/formations/runner.py (_run_loop_producer, _run_loop_reviewer)
- war-room-gh200/formations/planning_swarm.py (run_planning_swarm, run_discover, run_debate)
- war-room-gh200/formations/intel_swarm.py (gather_intelligence)
- war-room-gh200/formations/review_gate.py (run_review_gate)
- war-room-gh200/formations/speculative_sapper.py (speculative_sapper)
- war-room-gh200/formations/mid_debate_research.py (mid_debate_research, research_via_gemini)
- war-room-gh200/executor/sandbox.py (CodeSandbox.execute)
```

## AFTER ALL 5 AGENTS COMPLETE

Synthesize their findings into a single table:

| # | Severity | Agent | Finding | File:Line | Fix |
|---|----------|-------|---------|-----------|-----|

If 0 CRITICAL and 0 HIGH findings: **VERDICT: SHIP IT**
If any CRITICAL: **VERDICT: FIX BEFORE DEPLOY** — list exact fixes
If only HIGH/MEDIUM: **VERDICT: SHIP WITH KNOWN RISKS** — document mitigations

Then update docs/GATE_PREFLIGHT_10AGENT.md with the final verdict.

## KEY FILES (read these first for orientation)

```
docs/GATE_PREFLIGHT_10AGENT.md          — 15-gate verification (all currently PASS)
docs/SWARM_ORCHESTRATION_SPEC.md        — Full orchestra design document
config/formations/precision-swarm.yaml  — Formation D definition (10 personas)
scripts/gh200-deploy.sh                 — GH200 deployment script (model configs)
war-room-gh200/formations/runner.py     — Central orchestration (FormationRunner)
war-room-gh200/zmq_broker/project_runner.py — Mission entry point
war-room-gh200/formations/planning_swarm.py — Planning swarm (Sprint 29, NEW)
CLAUDE.md                               — Full project reference
```

## RULES

- Read EVERY file before making claims about it
- Do NOT fix anything — only report findings
- Do NOT skip agents — all 5 must run
- Do NOT assume anything works because tests pass — tests use mocks, GH200 uses real vLLM
- Focus on INTEGRATION boundaries — that's where mock tests can't catch real bugs
- The "research" vs "researcher" naming is the #1 suspect — trace it exhaustively
