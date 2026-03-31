# Hekaton Gate Execution Protocol

> A rigorous decision-making framework for Claude (PM) and the Hekaton subagent team.
> Built on 8 problem-solving frameworks from the Advanced Problem-Solving library.
> Applied to every gate transition in the Hekaton roadmap.

## Why This Exists

Research projects die from two causes: building the wrong thing, or building the right thing
with unvalidated assumptions. This protocol forces structured thinking at every gate — preventing
the cognitive biases, premature optimization, and confirmation bias that kill ambitious projects.

Every gate in the Hekaton spec is a **decision point**. This protocol defines exactly how
Claude (as PM) and the 6 hekaton subagents execute work, evaluate results, and make
go/no-go decisions at each gate.

---

## Protocol Stack

Eight problem-solving frameworks, layered into a coherent execution protocol:

| Layer | Framework | Role in Protocol |
|-------|-----------|-----------------|
| 1. Classify | **Cynefin** | Categorize each task/gate into the correct complexity domain |
| 2. Understand | **Polya Step 1** | Restate the problem; identify unknowns, data, and conditions |
| 3. Invert | **Inversion / Pre-Mortem** | Catalog failure modes BEFORE planning |
| 4. Decompose | **Problem Decomposition** | Break work into independent, testable, composable sub-tasks |
| 5. Constrain | **Theory of Constraints** | Identify the bottleneck; subordinate everything else to it |
| 6. Size | **Fermi Estimation** | Estimate unknowns to order-of-magnitude before committing |
| 7. Execute + Update | **Bayesian Reasoning** | Maintain probability estimates; update with evidence |
| 8. Review | **Cognitive Bias Audit + Five Whys** | Counter biases at review; root-cause any failures |

---

## Phase Execution Lifecycle

Every phase (0, 1A, 1B, 1C, 2A, 2B, 3A, 3B) follows this lifecycle:

```
PHASE START
  │
  ├── [1] CLASSIFY (Cynefin)
  │     What domain is this phase in?
  │     Clear → apply best practices
  │     Complicated → analyze, then act
  │     Complex → probe with safe-to-fail experiments
  │     Chaotic → act immediately, stabilize
  │
  ├── [2] UNDERSTAND (Polya Step 1)
  │     Restate the goal in your own words
  │     What are the unknowns?
  │     What data do we have?
  │     What conditions must hold?
  │     Is the condition sufficient, redundant, or contradictory?
  │
  ├── [3] INVERT (Pre-Mortem)
  │     "This phase failed. Why?"
  │     List all failure modes independently
  │     For each: define a preventive action or detection mechanism
  │     Flag any failure mode that is existential (→ must validate first)
  │
  ├── [4] DECOMPOSE (Problem Decomposition)
  │     Break into sub-tasks using the appropriate strategy:
  │       Functional: by what it does
  │       Temporal: by when it happens
  │       Risk-based: highest risk first
  │     Validate decomposition:
  │       ✓ Independence: can agents work in parallel?
  │       ✓ Testability: can each sub-task produce a verifiable result?
  │       ✓ Composability: do sub-tasks combine naturally?
  │       ✓ Balanced granularity: no sub-task is 10x larger than others?
  │
  ├── [5] CONSTRAIN (Theory of Constraints)
  │     Identify the single bottleneck in this phase
  │     Exploit it: ensure the constraint is never idle or wasted
  │     Subordinate: slow non-bottleneck work if it would create WIP pile-up
  │     WIP limit: agents should not start new work faster than the constraint processes
  │
  ├── [6] SIZE (Fermi Estimation)
  │     For each unknown quantity, estimate to order-of-magnitude:
  │       Memory requirements, compute time, data transfer size
  │       Duration, cost, resource consumption
  │     Sanity-check from a different angle
  │     Identify which sub-estimates the result is most sensitive to
  │
  ├── [7] EXECUTE (Bayesian Reasoning)
  │     Assign priors to key hypotheses before work begins
  │     As evidence arrives from agents, update posteriors
  │     Seek discriminating evidence (distinguishes hypotheses)
  │     Set decision thresholds: at what posterior do we pivot?
  │     DO NOT anchor on first results — maintain multiple hypotheses
  │
  ├── [8] GATE REVIEW (Bias Audit + Five Whys)
  │     Run the Cognitive Bias Checklist (see below)
  │     If gate PASSES: document what we learned, update priors for next phase
  │     If gate FAILS: Five Whys to root cause, then Contributing Factor Analysis
  │     Update risk register with any new risks discovered
  │
  └── GATE DECISION
        Go → proceed to next phase
        Iterate → fix specific issues, re-run gate
        Pivot → change approach based on evidence
        Kill → abandon this path (Phase 0 only)
```

---

## Cynefin Domain Map for Hekaton Gates

Each gate operates in a specific complexity domain. Using the wrong approach in the wrong
domain is the most common failure mode.

| Gate | Domain | Reasoning | Correct Approach |
|------|--------|-----------|-----------------|
| **G0: ZMQ Mock** | **Clear** | asyncio + ZeroMQ are documented; mock behavior is deterministic | Apply best practice. Prove then proceed. |
| **G1: Tiny Model** | **Complicated** | llama.cpp on CPU is known; debate format compliance is the challenge | Sense → Analyze → Respond. Expert engineering. |
| **G2: War Room Assembly** | **Complex** | Multi-model vLLM on GH200 is novel; OOM behavior is empirical | Probe → Sense → Respond. Measure before optimizing. |
| **G3: Target Processing** | **Complex** | Whether 4 LLMs produce coherent SITREP on real targets is unknown | Probe → Sense → Respond. Calibrate Auditor first. |
| **G4: Full Pipeline** | **Complicated** | Integrating known-working subsystems; transport is the challenge | Sense → Analyze → Respond. Expert integration. |
| **G5: Endurance** | **Complex** | 24-hour emergent behavior (memory leaks, asyncio drift) cannot be predicted | Probe → Sense → Respond. Instrument and observe. |

**Key insight:** 3 of 6 gates are in the Complex domain. This means:
- **Do NOT** write extensive design docs before experimenting
- **DO** run safe-to-fail probes and learn from results
- **DO** time-box experiments (don't analyze forever)
- **DO** amplify what works, dampen what doesn't

---

## Agent Delegation Protocol

### Decomposition Rules for Agent Work

When Claude (PM) delegates to hekaton subagents:

**1. Risk-Based Ordering**
Always assign highest-risk tasks first. Discovering a fundamental blocker after
completing low-risk work wastes all the low-risk effort.

```
WRONG: Build entire gRPC pipeline → then test if LLMs produce parseable output
RIGHT: Test if LLMs produce parseable output (G1 mock) → then build the full pipeline
```

**2. Independence Validation**
Before dispatching parallel agent work, verify:
```
For each pair of tasks (A, B) assigned to different agents:
  - Can A complete without any output from B? (if no → sequential)
  - Do A and B modify the same files? (if yes → sequential or coordinate)
  - Does A's failure change what B should do? (if yes → A first)
```

**3. Vertical Slices Over Horizontal Layers**
```
WRONG: Agent A builds all Neo4j code, Agent B builds all Arrow code,
       Agent C builds all gRPC code → then integrate
RIGHT: All agents build one thin end-to-end slice first (100 nodes),
       then thicken each layer incrementally
```

**4. Constraint-Aware Scheduling**
Identify the bottleneck agent (the one with the most work or highest-risk work).
Other agents subordinate their pace to the bottleneck:
```
If hekaton-graph is the bottleneck in Phase 1A:
  - hekaton-bridge: build stubs, then WAIT (don't build features graph can't feed yet)
  - hekaton-hpc: build mock allocator, then ASSIST graph agent if possible
  - Never pile up unvalidated work downstream of the bottleneck
```

### Agent Communication Template

Every agent task assignment includes:

```markdown
## Task: [Name]
**Agent:** hekaton-{name}
**Cynefin Domain:** Complex | Complicated | Clear
**Phase:** [current phase]
**Gate:** [target gate]

### Objective
[Restate in agent's domain language]

### Pre-Mortem Failure Modes
1. [How this task fails] → [Detection/Prevention]
2. [How this task fails] → [Detection/Prevention]

### Unknowns (Fermi Estimates)
- [Unknown A]: estimated [X] (sensitivity: [high/low])

### Success Criteria (Testable)
- [ ] [Specific, measurable criterion]
- [ ] [Specific, measurable criterion]

### Constraint Awareness
- Bottleneck: [what this task is waiting on or blocking]
- WIP limit: [don't start X until Y completes]

### Evidence to Report Back
- [What measurements/data Claude PM needs to update Bayesian priors]
```

---

## Gate Review: Cognitive Bias Checklist

At every gate review, Claude (PM) runs this checklist **before** making the go/no-go decision:

### Checklist

```
□ CONFIRMATION BIAS
  "Am I only looking at evidence that supports passing this gate?"
  Action: List the 3 strongest pieces of evidence AGAINST passing.

□ PLANNING FALLACY
  "Am I estimating the next phase optimistically?"
  Action: What did similar phases ACTUALLY take? Apply that ratio.

□ SUNK COST FALLACY
  "Am I continuing because we've invested too much to stop?"
  Action: If we were starting fresh today with this evidence, would we proceed?

□ ANCHORING BIAS
  "Am I anchored on the original plan despite new evidence?"
  Action: State what the evidence says independently of the plan.

□ OPTIMISM BIAS
  "Am I assuming our project is special and risks won't apply?"
  Action: What's the base rate of success for this type of work?

□ SURVIVORSHIP BIAS
  "Am I citing only successful examples of this approach?"
  Action: Who tried this and failed? Why?

□ AUTHORITY BIAS
  "Am I trusting a result because of who produced it (including myself)?"
  Action: Review the data, not the source.

□ AVAILABILITY HEURISTIC
  "Am I overweighting recent/memorable events?"
  Action: Check the log/data, not my memory.
```

### Scoring

Each bias check produces: **Clear** (no bias detected) or **Flagged** (bias present, must address).

If 3+ biases are flagged → **mandatory pause**. Reframe the gate decision from scratch.

---

## Gate Failure Protocol: Root Cause Analysis

When a gate fails, run this sequence:

### Step 1: Change Point Analysis (fast)
```
What changed since the last successful state?
- Code changes (git log)
- Configuration changes
- Environment changes
- Data/input changes
- Team/context changes
```

### Step 2: Five Whys (focused)
```
"Why did gate [X] fail?"
→ Why?
  → Why?
    → Why?
      → Why? (stop when you reach something actionable)

RULE: Never end at a person. Always end at a system/process gap.
RULE: Stop when you leave your sphere of influence.
```

### Step 3: Contributing Factor Analysis (comprehensive)
```
Classify all identified factors:
- NECESSARY: Without this, the gate would have passed
- CONTRIBUTING: Made failure more likely or more severe
- AGGRAVATING: Made recovery harder or slower
```

### Step 4: Update and Iterate
```
- Fix the necessary condition(s)
- Add detection/prevention for contributing factors
- Update the risk register
- Re-run the gate with fixes applied
```

---

## Gate-Specific Protocols

### Gate G0: ZMQ Mock (Phase W0)

**Domain:** Clear — asyncio + ZeroMQ behavior is deterministic and well-documented.

**Polya Step 1 (Understand):**
- Unknown: Does `ipc://` route correctly? Does asyncio enforce debate rounds without deadlock?
- Data: pyzmq docs, asyncio docs, `adversarial_loop.py` source
- Condition: All 5 criteria in the script must pass

**Pre-Mortem (Invert):**
- "asyncio blocks on recv" → Prevention: use `zmq.asyncio` exclusively, never `socket.recv()`
- "ZMQ drops messages under asyncio scheduling" → Detection: event count ≥ rounds × 2
- "Director sends before Sapper binds" → Prevention: `asyncio.sleep(0.005)` yield in Director
- "Debate deadlocks at max_rounds" → Detection: `TIMEOUT` result in result queue

**Bayesian Priors:**
```
P(ZMQ ipc:// routes correctly)      = 0.98  (well-tested library)
P(asyncio debate loop works)         = 0.95  (straightforward pattern)
P(G0 passes on first run)            = 0.93
```

**Evidence to collect:**
- Exit code of `python3 scripts/war-room-mock/adversarial_loop.py`
- All 5 gate criteria: debate PASS, no timeout, rounds ≤ MAX, events ≥ rounds×2, latency < 1s

**Status: PASS ✓ (2026-03-17)** — FAIL→FAIL→PASS, 14 events, ~185ms, exit 0.

---

### Gate G1: Tiny Model Integration (Phase W1)

**Domain:** Complicated — llama.cpp is known; debate format compliance is the integration challenge.

**Constraint Analysis:**
The bottleneck is **Auditor prompt calibration** — if the Auditor never issues PASS or always
issues PASS, the debate format is broken regardless of model quality.

```
Exploit: calibrate Auditor on synthetic good/bad outputs BEFORE integrating real inference
Subordinate: hekaton-bridge and hekaton-hpc wait for format confirmation before touching vLLM configs
             don't run expensive GPU sessions while format is still broken
```

**Fermi Estimates:**
```
Llama-3-8B Q4_K_M on Hetzner CPU:  ~5-15 seconds per generation
3-round debate:                     ~30-90 seconds total
Timeout per turn (safe margin):     60 seconds
asyncio overhead per hop:           ~20ms (negligible at LLM scale)
```

**Pre-Mortem (Invert):**
- "LLM output is free-form, not parseable" → Prevention: structured output constraints in system prompt
- "Auditor never reaches PASS" → Detection: max_rounds timeout fires; fix temperature + prompt
- "Auditor always issues PASS" → Detection: inject known-bad Sapper artifact; verify rejection
- "llama.cpp crashes on Hetzner" → Prevention: test `llama-cpp-python` import before full integration

---

### Gate G2: War Room Assembly (Phase W2)

**Domain:** Complex — multi-model vLLM serving on GH200 is novel; OOM behavior is empirical.

**Polya Step 1 (Understand):**
- Unknown: Does vLLM fit 4 models in 96GB HBM3e? Does ipc:// work identically on cloud?
- Data: Research doc 10 (vLLM architecture), research doc 15 (GH200 benchmarks), memory budget
- Condition: All 4 models load AND debate loop completes on GH200

**Pre-Mortem (Invert):**
- "vLLM OOM loading all 4" → Fallback config ready: Architect 70B → 8B (saves 28GB)
- "ZMQ ipc:// unavailable on cloud" → Fallback: `tcp://localhost` (~0.1ms overhead)
- "GH200 sold out on Lambda Labs" → RunPod + Vultr configs pre-written
- "SSH disconnect mid-session" → Prevention: `tmux` or `screen` for all GH200 work

**Bayesian Priors:**
```
P(vLLM loads all 4 models without OOM):  0.90  (86GB < 96GB with margin)
P(ZMQ ipc:// works on GH200):            0.95  (kernel feature, not cloud-specific)
P(debate loop completes on GPU LLM):     0.85  (asyncio timeouts may need tuning)
P(G2 passes without OOM fallback):       0.90 × 0.95 × 0.85 ≈ 0.73
```

**Decision Matrix:**
| vLLM 4-model load | ZMQ ipc:// | Debate completes | Decision |
|-------------------|-----------|-----------------|----------|
| Yes | Yes | Yes | **GO** — proceed to G3 |
| OOM | Yes | — | Fallback: Architect 70B → 8B. Re-run. |
| Yes | No | — | Switch to `tcp://localhost`. Re-run. |
| Yes | Yes | No | Tune asyncio timeouts. Re-run. |
| OOM + ipc:// fail | — | — | **PIVOT** — re-evaluate cloud provider |

**Constraint:** Lambda Labs cost. Pre-write everything locally. Single session. No exploration on GH200.

---

### Gate G3: Target Processing (Phase W3)

**Domain:** Complex — whether 4 LLMs produce coherent target intelligence is an open question.

**Polya Step 1 (Understand):**
- Unknown: Does Auditor catch real flaws in Sapper's binary analysis? Is SITREP target-specific?
- Data: curl binary (32MB), RE L1-L2 analysis, calibrated Auditor prompt
- Condition: SITREP references actual curl behavior; Auditor catches ≥1 real Sapper flaw

**Inversion — How to guarantee failure:**
- Use an uncalibrated Auditor → always PASS; debate is theater
- Skip RE preprocessing → feed raw binary bytes → Sapper hallucinates
- No human review of SITREP → can't detect generic output
- Skip synthetic calibration → don't know if Auditor can reject bad output

**Reverse each to define success criteria:**
- Calibrate Auditor on known-good AND known-bad Sapper outputs before real target
- Pre-process target: RE L1-L2, extract call graph, format as Arrow payload
- Human review: SITREP must reference curl-specific functionality (HTTP/S, options parsing, etc.)
- Auditor must reject at least one synthetic bad output during calibration

**Bayesian Update on H3 (debate improves quality):**
```
If Auditor catches real flaw in Sapper's curl analysis → H3 increases from 0.70 toward 0.85
If Auditor always issues PASS regardless → H3 drops to 0.20 → evaluate single-pass SITREP
If SITREP is generic (same for curl and any other binary) → H3 drops to 0.30
```

---

### Gate G4: Full Pipeline (Phase W4)

**Domain:** Complicated — integrating known-working subsystems. No new research questions.

**Constraint Analysis:**
The bottleneck is **gRPC payload transfer**. Binaries can be 100MB+. Transfer must complete
before War Room can start.

```
Exploit: pre-compress payloads on Hetzner (Arrow + LZ4/Zstd) before sending
Subordinate: don't optimize War Room debate speed until transfer is confirmed working
             don't run multi-binary tests until single E2E test passes
```

**Fermi Estimates:**
```
curl binary compressed Arrow payload:    ~5-10 MB
gRPC transfer (Hetzner → Lambda Labs):   5-10 MB at ~100 Mbps = ~0.5s
War Room processing (3-5 rounds):        ~30-150 seconds
SITREP encrypted payload back:          ~50 KB
Total latency target:                   < 5 min → easily achievable
```

**Pre-Mortem (Invert):**
- "gRPC transfer corrupts payload" → Prevention: SHA-256 checksum on send and receive
- "SITREP decryption fails on Hetzner" → Prevention: AES-256-GCM round-trip test locally first
- "Mission CLI hangs" → Detection: asyncio timeout on gRPC call; `asyncio.wait_for()` wrapper

---

### Gate G5: Endurance (Phase W5)

**Domain:** Complex — 24-hour emergent behavior cannot be predicted.

**Theory of Constraints:**
At this stage, the constraint shifts to **memory monitoring**. Without active HBM3e monitoring,
a slow memory leak can crash the instance mid-run, losing all 24-hour run data.

```
Exploit: monitoring must be running BEFORE 24hr test starts — alert at 90GB HBM3e
Subordinate: don't start 24hr run without confirmed active monitoring
Elevate: if HBM3e approaches 90GB, pause new missions; complete in-flight; restart vLLM
```

**Bayesian Update on H4 (24hr stable):**
```
After 1hr without leak → P(H4) increases from 0.60 toward 0.70
After 6hr without leak → P(H4) increases toward 0.80
After 12hr without leak → P(H4) increases toward 0.85
Memory leak detected at any point → investigate before continuing
```

**Pre-Mortem (Invert):**
- "vLLM KV cache grows unbounded" → Prevention: set `max_model_len` in vLLM config; measure at G2
- "asyncio coroutine leak" → Prevention: `tracemalloc` profiling at G4; fix before G5
- "SITREP quality degrades silently" → Detection: automated quality scoring vs G3 baseline
- "Kill switch doesn't fire" → Prevention: test SIGTERM handler in isolation before 24hr run

---

## Documentation Hardening

Every document in the Hekaton project is **hardened** by applying this protocol's
framework to the document itself:

### Hardening Checklist for Any Hekaton Document

```
□ CLAIMS INVENTORY
  List every factual claim in the document.
  For each: is it backed by evidence, citation, or measurement?
  Mark unvalidated claims with [UNVALIDATED].

□ INVERSION AUDIT
  "If this document is wrong, what breaks?"
  For each section: what's the worst consequence of being wrong here?
  High-consequence sections need citations or empirical validation.

□ CONTRADICTION SCAN
  Does this document contradict any other Hekaton document?
  Use Athenaeum search: query key claims against the full library.

□ ASSUMPTION REGISTER
  List every assumption (explicit or implicit).
  For each: in which gate will this assumption be validated?
  Unvalidated assumptions without a gate → add one or flag as risk.

□ FERMI SANITY CHECK
  For every number in the document:
  - Can you derive it from first principles?
  - Does it pass a sanity check from a different angle?
  - What is it most sensitive to?

□ CYNEFIN CLASSIFICATION
  Is this document treating a Complex topic as if it were Complicated?
  (Symptom: detailed plans for unprecedented work)
  Is it treating a Complicated topic as if it were Clear?
  (Symptom: cookbook instructions without analysis)
```

### Hardening Example

Before hardening (memory budget draft):
> "4 War Room models fit in 96GB HBM3e with headroom"

Hardening process:
1. **Fermi check:** Architect(35GB) + Sapper(8GB) + Auditor(4GB) + Scribe(24GB) = 71GB.
   Add KV cache + runtime overhead (15GB) = 86GB. **86GB < 96GB. Correct.**
2. **First principles:** 96GB - 71GB(weights) = 25GB for KV cache + runtime.
   At 4K context × 4 models × bfloat16: ~4 × 0.5GB = 2GB active KV. Runtime ~5GB. Total ~7GB. Fine.
3. **Sensitivity:** Most sensitive to Architect size (35GB). If 70B INT4 runs larger in practice,
   swap to Llama-3-8B (saves 28GB). Budget stays valid.

After hardening:
> "~86GB < 96GB HBM3e ✓ — sensitive to Architect size; OOM fallback pre-prepared"

---

## Protocol Invocation

### When to Run Full Protocol
- At the START of every phase (before any agent work begins)
- At every GATE REVIEW (before go/no-go decision)
- When any RISK MATERIALIZES (unexpected failure or discovery)

### When to Run Partial Protocol
- **Decomposition + Constraints only:** when assigning new agent work mid-phase
- **Bias Checklist only:** when reviewing agent results
- **Five Whys only:** when a specific task fails
- **Fermi only:** when encountering a new unknown quantity

### Quick Reference Card

```
START PHASE:
  1. Cynefin classify → pick approach
  2. Polya understand → restate unknowns
  3. Invert → pre-mortem failure modes
  4. Decompose → independent agent tasks
  5. Constrain → find bottleneck, set WIP limits
  6. Size → Fermi estimate unknowns

DURING PHASE:
  7. Bayesian update → revise priors with agent results

GATE REVIEW:
  8. Bias checklist → catch distortions
  9. Evidence assessment → do posteriors support passing?
  10. If fail → Five Whys + Contributing Factor Analysis
  11. Decision: Go / Iterate / Pivot / Kill
```

---

## References

All frameworks sourced from Athenaeum library `problem-solving` (ID: 42, 25 documents, 1,040 chunks):

| Doc ID | Framework | Primary Use in Protocol |
|--------|-----------|----------------------|
| 290 | Polya Method | Step 2: Understand the problem |
| 291 | First Principles | Gate G2: Strip assumptions from multi-model vLLM claims |
| 309 | Cynefin Framework | Step 1: Classify domain complexity |
| 312 | Bayesian Reasoning | Step 7: Update beliefs with evidence |
| 313 | Theory of Constraints | Step 5: Identify and exploit bottlenecks |
| 316 | Problem Decomposition | Step 4: Break work for parallel agents |
| 321 | Cognitive Biases | Step 8: Audit for distortions at gate review |
| 323 | Five Whys | Step 8: Root cause analysis on gate failure |
| 324 | Inversion Thinking | Step 3: Pre-mortem failure cataloging |
| 325 | Fermi Estimation | Step 6: Size unknowns before committing |
