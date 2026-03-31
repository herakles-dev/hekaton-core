# Hekaton: Autonomous Development Harness

> V11 reimagined as a standalone, LLM-agnostic, self-improving autonomous system.
> Every V11 capability has a Hekaton equivalent — portable, configurable, and not tied to Claude Code.

---

## The Two Layers

**Layer 1: Development** — We use V11 (Claude Code hooks, Tasks, formations) to BUILD Hekaton.
**Layer 2: Runtime** — The deployed Hekaton IS an autonomous harness with V11-equivalent capabilities.

This document defines Layer 2 — what the running system provides.

---

## Complete Feature Matrix

### 1. Event System (V11 Hooks → ZMQ Event Bus)

| V11 Hook | Hekaton Runtime Equivalent | Transport | Latency |
|----------|---------------------------|-----------|---------|
| `detect-project` | Mission context injection — persona prompts loaded from YAML config | In-process | <1ms |
| `guard-write-gates` | Auditor gate — no artifact approved without explicit PASS + score | ZMQ ipc:// | <5ms |
| `guard-enforcement` | Role-based capability enforcement — personas can only act within their domain | ZMQ message filtering | <5ms |
| `guard-effort` | Complexity classifier — routes tasks to appropriate persona depth | Router scoring | <10ms |
| `enforce-test-coverage` | Auditor verification — Sapper output must pass adversarial review before SITREP | ZMQ PASS/FAIL loop | per-round |
| `verify-syntax` | Parse verdict validators — structured output must parse or round is flagged | In-process regex | <1ms |
| `track-autonomy` | Confidence tracking — Auditor score history drives autonomy escalation | PostgreSQL | <50ms |
| `sync-tasks` | Mission state persistence — every round persisted to debate JSONL + evidence JSON | Disk + DB | <100ms |
| `guard-teammate-timeout` | ZMQ heartbeat — persona timeout detection with configurable thresholds | ZMQ PING/PONG | configurable |
| `track-agents` | Persona metrics — tokens, latency, PASS rate per persona per mission | PostgreSQL | async |
| `post-compact` | Context window management — Scribe compresses debate history when context fills | In-process | per-round |
| `session-end` | Mission teardown — context wipe, SITREP encryption, evidence archive | Orchestrated | <5s |

**What this means:** Every safety check V11 runs via shell hooks, Hekaton runs via ZMQ messages at microsecond latency. The debate loop IS the enforcement engine.

### 2. Task System (V11 Tasks → Mission Tracking)

| V11 Concept | Hekaton Equivalent | Storage | Interface |
|-------------|-------------------|---------|-----------|
| `TaskCreate` | Mission intake — C2 directive received, mission record created | PostgreSQL | gRPC (from C2) or CLI |
| `TaskUpdate(in_progress)` | Debate active — round N in progress, persona working | PostgreSQL + ZMQ state | Real-time via Scribe |
| `TaskUpdate(completed)` | SITREP finalized — Auditor PASS, artifact approved, encrypted | PostgreSQL + disk | gRPC (to C2) |
| `TaskList` | Mission log — all missions with status, scores, duration | PostgreSQL | CLI or API query |
| `TaskGet` | Mission detail — full transcript, evidence, persona metrics | PostgreSQL + disk | CLI or API query |
| Task metadata (project/sprint/gate/risk) | Mission metadata (target/type/priority/confidence) | PostgreSQL JSON | Configurable schema |
| Artifact handoffs (trace_id, files_changed) | SITREP chain (mission_id, parent_mission, evidence_files) | PostgreSQL + encrypted disk | Automatic |

**What this means:** V11 tracks developer tasks. Hekaton tracks autonomous missions. Same structure, different domain.

### 3. Formation System (V11 Agent Teams → Persona Configuration)

| V11 Concept | Hekaton Equivalent | Configuration |
|-------------|-------------------|---------------|
| Formation (e.g. feature-impl) | War Room configuration — which personas, which models, what roles | `config/war-room.yaml` |
| Teammates (backend-impl, frontend-impl) | Personas (Architect, Sapper, Auditor, Scribe) | `config/personas/*.yaml` |
| File ownership per teammate | Domain ownership per persona — what each can produce/review | Persona YAML `scope` field |
| Specialist pool (route complex to experts) | Model escalation — route hard tasks to larger/API models | Router config |
| Formation registry (.formation-registry.json) | War Room manifest — active personas, ports, models, health | Runtime state |
| Heartbeat (10min poll) | ZMQ health ping (sub-second) | Configurable interval |
| Wave dependencies (Wave 0 → Wave 1) | Debate flow (Architect → Sapper → Auditor → Scribe) | ZMQ topology |
| TeamCreate | `hekaton launch --config war-room.yaml` | CLI |

#### Persona Configuration (YAML)

```yaml
# config/personas/sapper.yaml
name: sapper
role: builder
description: "Builds code, exploit chains, scripts; revises on Auditor feedback"

model:
  primary: "Qwen/Qwen2.5-Coder-32B-Instruct-AWQ"  # local vLLM
  fallback: "claude-sonnet-4-20250514"                    # API escalation
  quantization: AWQ-INT4
  max_tokens: 1024
  temperature: 0.7

scope:
  produces: ["code", "analysis", "exploit_chain"]
  cannot_produce: ["verdict", "sitrep"]  # only Auditor verdicts, only Scribe SITREPs

zmq:
  receives_from: ["architect"]
  sends_to: ["auditor"]
  socket_type: "PULL/PUSH"

prompt_file: "prompts/sapper.md"  # system prompt, editable, version-controlled
```

#### War Room Configuration (YAML)

```yaml
# config/war-room.yaml
name: "dev-war-room"
description: "3-persona adversarial debate + Gemini API escalation for autonomous application building"

personas:
  architect:
    config: "config/personas/architect.yaml"
    port: 8000
    gpu_memory_utilization: 0.50
  sapper:
    config: "config/personas/sapper.yaml"
    port: 8001
    gpu_memory_utilization: 0.25
  auditor:
    config: "config/personas/auditor.yaml"
    port: 8002
    gpu_memory_utilization: 0.14
  # Scribe: API-only (Gemini Flash) — zero HBM3e. See config/personas/scribe.yaml

debate:
  max_rounds: 5
  round_timeout_s: 300  # 5min per round — give models space to iterate
  pass_threshold: 0.75
  max_model_len: 4096

inference:
  engine: vllm  # or "sglang" or "litellm" (API-only)
  host: localhost

zmq:
  ipc_dir: "/tmp/hekaton"
  topology: "architect->sapper->auditor->sapper(loop)"  # Scribe: API call, not ZMQ

storage:
  database: "postgresql://localhost:5470/hekaton"
  evidence_dir: "results/"
  encryption: AES-256-GCM
```

**What this means:** Anyone can define their own War Room — swap models, add personas, change the debate topology — all via YAML. The 3-local + 1-API setup is our default, not a limit.

### 4. Autonomy System (V11 A0-A4 → Confidence-Based Autonomy)

| V11 Level | Hekaton Equivalent | Trigger |
|-----------|-------------------|---------|
| A0 Manual | Human-in-the-loop — every SITREP requires approval | Default for new targets |
| A1 Guided | Auditor-gated — PASS score ≥0.85 auto-approves same-type missions | After 5 successful missions of same type |
| A2 Supervised | Confidence-gated — missions within known domain auto-execute | After 10 missions, FPR <10% sustained |
| A3 Trusted | Autonomous — all missions auto-execute unless kill switch triggers | After G5 PASS (4hr endurance) |
| A4 Autonomous | Self-improving — system evolves own prompts and routing | After G10 PASS (prompt evolution validated) |

**Escalation mechanism:** Not edit-count based (V11), but **Auditor confidence score** based. The Auditor IS the autonomy gate.

```python
# Autonomy decision logic (runtime)
def should_auto_approve(mission, history):
    if mission.target_type not in history.known_types:
        return False  # A0: new target type, human approval

    recent = history.last_n(mission.target_type, n=5)
    avg_score = mean(r.auditor_score for r in recent)
    avg_fpr = mean(r.fpr for r in recent)

    if avg_score >= 0.85 and avg_fpr < 0.10:
        return True   # A2+: auto-approve
    if avg_score >= 0.75:
        return True   # A1: guided approval
    return False      # A0: human required
```

### 5. Artifact System (V11 Handoffs → SITREP Pipeline)

| V11 Concept | Hekaton Equivalent |
|-------------|-------------------|
| `trace_id` | `mission_id` (WR-YYYYMMDD-NNN) |
| `summary` | SITREP executive summary (Scribe-compiled) |
| `handoff_note` | Mission context for downstream consumers |
| `files_changed` | Evidence files (debate JSONL, evidence JSON, approved artifact) |
| `api_contract` | SITREP schema (JSON, versioned) |
| `test_hints` | Validation commands (validate_symbols.py, etc.) |
| `config_changes` | Mission config snapshot (model versions, thresholds) |
| `breaking_changes` | Kill switch triggers (if any) |
| External storage (>2KB) | Encrypted evidence archive (AES-256-GCM) |
| Injection on task claim | Context injection on mission start (target payload → persona prompts) |

**SITREP = V11 artifact handoff, encrypted and machine-readable.**

### 6. Memory System (V11 Semantic Memory → 6-Tier Memory)

| V11 Feature | Hekaton Tier | Implementation |
|-------------|-------------|----------------|
| SQLite FTS5 (BM25 keyword) | T1: Working memory — current debate context | ZMQ state (in-process) |
| — | T2: Episodic — full debate transcripts per mission | PostgreSQL + disk |
| Memory index (BM25 + vector) | T3: Semantic — consolidated patterns from ≥5 episodes | pgvector (PostgreSQL) |
| Agent .md prompts | T4: Procedural — persona system prompts (version-controlled) | Git + prompt files |
| spec.md + gates | T5: Strategic — gate decisions, risk register, mission history | PostgreSQL |
| Autonomy state | T6: Meta-cognitive — router calibration, self-assessment scores | PostgreSQL |
| Auto-index on task completion | Auto-consolidation after mission completion | Background worker |
| MCP search tools | `/hekaton-memory search` + programmatic API | CLI + HTTP |

**What V11 provides as a plugin, Hekaton provides as a core subsystem.**

### 7. Router System (V11: Claude-only → Hekaton: Any LLM)

| V11 | Hekaton |
|-----|---------|
| Always Claude (Opus/Sonnet/Haiku) | Any LLM — local or API |
| Model selected by agent definition | Model selected by complexity + cost + latency scoring |
| No cost optimization | ≥40% cost reduction via local-first routing (G8 target) |
| No fallback | Automatic fallback: local → API on confidence drop |

```yaml
# config/router.yaml
strategy: confidence-first  # or "cost-first", "latency-first", "quality-first"

providers:
  local:
    engine: vllm
    models:
      - id: "Qwen/Qwen2.5-Coder-32B-Instruct-AWQ"
        roles: [sapper, auditor]
        cost_per_1k_tokens: 0.0  # free (local GPU)
        max_context: 4096
      - id: "ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4"
        roles: [architect]
        cost_per_1k_tokens: 0.0
        max_context: 4096
  api:
    engine: litellm
    models:
      - id: "claude-sonnet-4-20250514"
        roles: [sapper, auditor, architect]
        cost_per_1k_tokens: 0.003
        max_context: 200000
      - id: "gpt-4o"
        roles: [sapper, auditor]
        cost_per_1k_tokens: 0.005
        max_context: 128000

escalation:
  trigger: auditor_score < 0.60  # escalate to API if local quality drops
  cooldown_missions: 3            # try local again after 3 API missions
```

### 8. Self-Improvement (V11: None → Hekaton G10)

| Feature | V11 | Hekaton |
|---------|-----|---------|
| Prompt evolution | Not supported | DSPy-inspired: analyze failed missions, evolve prompts |
| A/B testing | Not supported | Staging sandbox: new prompts tested before promotion |
| Version control | Agent .md in git | Prompt versions in git, rollback on regression |
| Trajectory analysis | Not supported | Post-mission analysis: what worked, what didn't |
| Automatic improvement | Not supported | Auditor PASS rate ≥15% improvement over 5 missions |

### 9. Security (V11: Minimal → Hekaton: Core Feature)

| Feature | V11 | Hekaton |
|---------|-----|---------|
| Encryption | None (plaintext tasks) | AES-256-GCM on all SITREPs |
| Key management | N/A | Derived keys per mission |
| Context wiping | Session-end hook | Mandatory post-mission: ZMQ state + temp files |
| Kill switch | N/A | Configurable thresholds: token budget, time limit, cost cap |
| Audit trail | JSONL (plaintext) | Encrypted evidence chain |
| Access control | File ownership (honor system) | ZMQ message filtering (enforced) |

### 10. Deployment (V11: Claude Code Plugin → Hekaton: Anywhere)

| Deployment | V11 | Hekaton |
|-----------|-----|---------|
| Hardware | User's machine + Claude API | GH200, any GPU, CPU-only, or API-only |
| Installation | `npm install -g @anthropic-ai/claude-code` | `docker compose up` or `hekaton launch` |
| Configuration | `.claude/settings.json` | `config/war-room.yaml` + `config/personas/*.yaml` |
| Scaling | Single Claude session | Multi-model parallel inference |
| Portability | macOS/Linux with Claude API key | Anywhere Docker runs |

---

## What Each Gate Validates (Reframed)

| Gate | Harness Capability Being Validated |
|------|-----------------------------------|
| **G0** | Event bus (ZMQ IPC) + debate loop (asyncio Actor-Model) work |
| **G1** | LLM abstraction works — any model can fill any persona role |
| **G2** | Formation system works — N personas loaded simultaneously on shared memory |
| **G3** | Task pipeline works — real input produces structured, grounded output |
| **G4** | Full harness works — remote directive in → encrypted SITREP out, zero human |
| **G5** | Production-grade — 4hr autonomous, no state degradation, no memory leak |
| **G6** | Inference layer is optimizable — alternative engine benchmarked |
| **G7** | Memory compounds intelligence — system gets better with experience |
| **G8** | Router makes smart decisions — local vs API based on task complexity |
| **G10** | Harness improves itself — prompt evolution validated in staging |

---

## Implementation Status

### Track 1: Core Harness (G0-G5)

| Component | V11 Equivalent | Status | Gate |
|-----------|---------------|--------|------|
| ZMQ event bus | Hooks | DONE (G0 ✓) | G0 |
| asyncio Actor-Model referee | Formation orchestrator | DONE (G0 ✓) | G0 |
| LLM abstraction (vLLM backend) | Agent model selection | DONE (G2 ✓) | G2 |
| Multi-model loading | Agent Teams | DONE (G2 ✓) | G2 |
| Structured output parsing | — | DONE (C3/C4 fixes) | G3 |
| Token budget enforcement | — | DONE (C2 fix) | G3 |
| Structured logging (JSONL) | Audit trail | DONE (C1 fix) | G3 |
| Gate evidence artifacts | Proof-of-work | DONE (C6 fix) | G3 |
| Payload injection (target → personas) | Context injection | DONE (payload_dispatcher) | G3 |
| Hallucination detection | Adversarial verification | DONE (validate_symbols.py) | G3 |
| Unit tests (123 passing: 50 Rust + 73 Python) | — | DONE | G3 |
| Persona YAML configuration | Agent .md definitions | DONE (config/personas/*.yaml) | G4 |
| War Room YAML config | Formation registry | DONE (config/war-room.yaml) | G4 |
| YAML config loader | Formation config | DONE (config_loader.py, 293 lines) | G4 |
| Mission tracking (PostgreSQL) | Task system | DONE (mission_tracker.py, 167 lines) | G4 |
| Autonomy system (A0-A4) | Autonomy levels | DONE (autonomy.py, 210 lines) | G4 |
| SITREP encryption | Artifact pipeline | DONE (sitrep_pipeline.py + crypto.rs) | G4 |
| Debate loop V11 integration | — | DONE (adversarial_loop_gh200.py wired) | G4 |
| gRPC transport (C2 ↔ GH200) | — | DONE (6/6 RPCs: deploy, start, status, heartbeat, stream_sitreps, self_destruct) | G4 |
| Payload dispatcher | Context injection (C2-side) | DONE (dispatch.py + extract.py) | G4 |
| SITREP collector | Artifact reception (C2-side) | DONE (collector.py, decrypt + report) | G4 |
| Mission CLI (`hekaton mission start`) | Orchestration entry point | DONE (v11-orchestrator, 5-step E2E) | G4 |
| Context wiping | Session-end | DONE (context_wipe.py, wired in debate loop) | G5 |
| Kill switches | Runtime monitor | DONE (kill_switch.py, 4 thresholds, wired in debate loop) | G5 |
| Per-persona asymmetric ctx | — | DONE (deploy script + debate script, validated on GH200) | G4 |
| vLLM optimization benchmarks | — | DONE (prefix-cache default, FP8 incompatible, swap recommended) | G5 |
| 1hr build endurance | — | DONE (G5 ✓) | G5 |

### Track 2: Intelligence Layers (G6-G10)

| Component | V11 Equivalent | Status | Gate |
|-----------|---------------|--------|------|
| SGLang benchmark | — | DEFERRED | G6 |
| 6-tier memory (pgvector) | Semantic memory | DONE (G7 ✓) | G7 |
| Memory consolidation | Memory index maintenance | DONE (G7 ✓) | G7 |
| Hybrid router (LiteLLM) | Model selection | DONE (G8 ✓) | G8 |
| Cost tracking | Agent metrics | DONE (G8 ✓) | G8 |
| Prompt evolution | — (V11 doesn't have this) | TODO | G10 |
| Trajectory analysis | — (V11 doesn't have this) | TODO | G10 |
| Staging sandbox | — (V11 doesn't have this) | TODO | G10 |

---

## What Hekaton Adds Beyond V11

| Capability | V11 | Hekaton |
|-----------|-----|---------|
| Adversarial verification | Two-phase reviewer (judge→report) | Multi-round debate loop (Sapper↔Auditor, N rounds) |
| LLM diversity | Claude-only (Opus/Sonnet/Haiku) | Heterogeneous: different model per role |
| Hardware utilization | API-only | Unified memory (HBM3e + LPDDR5X), local inference |
| Inference optimization | N/A | KV cache sharing, RadixAttention, quantization |
| Self-improvement | None | Prompt evolution + trajectory analysis |
| Cost optimization | None | Local-first routing, 40%+ cost reduction |
| Encryption | None | AES-256-GCM on all outputs |
| Real-time IPC | Shell hooks (~245ms) | ZMQ ipc:// (<5ms) |
| Portability | Claude Code CLI only | Docker, bare metal, cloud, any LLM |
| Memory that compounds | Session-level SQLite | Cross-mission pgvector with semantic consolidation |
