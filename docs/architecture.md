# Hekaton Architecture

> Standalone architecture reference. Source of truth for system topology and tech stack.
> See also: [Memory Budget](memory-budget.md) | [Gates](phases.md)

---

## System Overview

```
HETZNER C2 (128GB RAM, 10-core)          GH200 WAR ROOM (624GB unified)
┌─────────────────────────────┐          ┌──────────────────────────────────────┐
│ payload-dispatcher (Arrow)  │          │ vLLM engine  (3 models, shared HBM3e)│
│ sitrep-collector            │──gRPC───►│ ┌────────────┐  ┌──────────────────┐ │
│ v11-orchestrator (CLI)      │◄─gRPC────│ │ Architect  │  │     Sapper       │ │
└─────────────────────────────┘          │ └─────┬──────┘  └────────┬─────────┘ │
        secure-bridge (gRPC+TLS)         │       │ PUSH             │ PUSH/PULL  │
                                         │  ZeroMQ ipc:// bus        │            │
                                         │  ┌────────────────────────┴──────────┐ │
                                         │  │  asyncio Actor-Model  (referee)   │ │
                                         │  └────────────────────────┬──────────┘ │
                                         │                           │ PUSH/PULL  │
                                         │                  ┌────────┴──────────┐ │
  Gemini API (escalation)                │                  │      Auditor      │ │
  ┌─────────────────────┐                │                  └───────────────────┘ │
  │ gemini-2.5-pro/flash│◄──── router ───│                                        │
  └─────────────────────┘                └──────────────────────────────────────┘
```

The system splits across two machines connected by a gRPC+TLS secure bridge:

- **Hetzner C2** — C2 control plane. Dispatches targets as Arrow payloads, collects encrypted SITREPs, runs the mission CLI.
- **GH200 War Room** — Inference plane. Three AWQ-INT4 LLMs served by vLLM over shared HBM3e, communicating via ZeroMQ `ipc://` sockets orchestrated by a Python asyncio referee. Complex tasks escalate to Gemini API via hybrid router (G8).

---

## Tech Stack — Track 1 (War Room Baseline, G0–G5)

| Layer | Technology | Purpose |
|-------|-----------|---------|
| Inference | vLLM (Docker latest; v0.18.0 validated Sprint 17) | Serve 3 LLMs in shared GH200 HBM3e pool |
| IPC | ZeroMQ `ipc://` | Microsecond inter-agent data transfer (no network stack) |
| Orchestration | Python asyncio | Actor-Model referee: routes messages, enforces debate loop |
| Transport | gRPC (tonic, Rust) | C2 to GH200 secure bridge (Hetzner to cloud) |
| Storage | PostgreSQL | Mission tracking, SITREP storage |
| Crypto | AES-256-GCM | SITREP encryption |

---

## Tech Stack — Track 2 (Composite Intelligence, G6–G10)

Requires G5 pass. Each layer is gated — not active until its gate criterion is met.

| Layer | Technology | Gate | Status | Purpose |
|-------|-----------|------|--------|---------|
| Inference | SGLang v0.3.1 (candidate) | G6 | DEFERRED | RadixAttention KV reuse — benchmark vs vLLM, ≥20% reduction wins |
| Memory | pgvector + PostgreSQL | G7 | PASS (2026-03-22) | 6-tier memory: episodic to semantic consolidation |
| Routing | LiteLLM + complexity scorer | G8 | PASS (Sprint 18) | Local-first with Gemini API escalation; 98.9% cost reduction |
| Self-Improve | DSPy + trajectory analyser | G10 | PASS (2026-03-23) | Prompt evolution via staging sandbox; git-versioned; +20% PASS rate via OPRO |

---

## War Room Personas

LLMs run on GH200 — they are swarm participants in the debate loop, not Claude subagents.
Complex tasks escalate to Gemini API via the hybrid router (G8). Scribe runs API-only (zero HBM3e).
Formation is selected via `HEKATON_FORMATION` env var; Formation D (Precision Swarm) is recommended.

**Active — Formation D: Precision Swarm (recommended, G11/G12 validated, ~87GB)**

| Persona | Model | HF Repo | Role | ZMQ Socket |
|---------|-------|---------|------|------------|
| The Architect | Phi-4 14B AWQ-INT4 | `stelterlab/phi-4-AWQ` | Parses C2 objective, routes tasks, defines success criteria | `PUSH` → Sapper |
| The Sapper | Qwen2.5-Coder-14B AWQ-INT4 | `Qwen/Qwen2.5-Coder-14B-Instruct-AWQ` | Builds code, exploit chains, scripts; revises on Auditor feedback | `PULL` from Architect; `PUSH/PULL` with Auditor |
| The Auditor | DeepSeek-R1-Distill-7B AWQ-INT4 | `casperhansen/deepseek-r1-distill-qwen-7b-awq` | Attacks Sapper output; finds logic flaws; issues PASS/FAIL with chain-of-thought | `PULL/PUSH` with Sapper |
| The Scribe | Gemini 2.5 Flash (API-only) | — | SITREP compilation, debate compression | API-only (no HBM3e) |

> **Scribe moved to API-only (Gemini Flash) Sprint 18 — zero HBM3e, better quality.** Config in `config/personas/scribe.yaml`.

**Legacy — Formation (Track 1, G0-G5, superseded):** Architect (Llama-3.3-70B) + Sapper (Qwen2.5-Coder-32B) + Auditor (Qwen2.5-Coder-14B). 89.4 GiB HBM3e. Superseded by Formation D at G11/G12.

---

## Port Allocations

| Service | Port | Notes |
|---------|------|-------|
| PostgreSQL | 5470 | localhost only (Hetzner C2) |
| gRPC Bridge | TBD | Ephemeral per mission |
| vLLM API — The Architect | 8000 | GH200 only, not externally exposed |
| vLLM API — The Sapper | 8001 | GH200 only, not externally exposed |
| vLLM API — The Auditor | 8002 | GH200 only, not externally exposed |

Per-persona vLLM ports are defined in `config/personas/*.yaml` (architect: 8000, sapper: 8001, auditor: 8002).

---

## Deployment Topology

### Hetzner C2 — Control Plane

| Spec | Value |
|------|-------|
| RAM | 128 GB |
| CPU | 10-core |
| Role | C2 orchestration, mission dispatch, SITREP collection |

Components deployed here:

- `c2-local-master/v11-orchestrator/` — Mission CLI entry point
- `c2-local-master/payload_dispatcher/` — Formats targets as Arrow payloads for GH200 (W3.0)
- `c2-local-master/sitrep_collector/` — Receives and stores encrypted SITREPs (W4.2)
- `secure-bridge/` — gRPC+TLS transport layer (tonic, Rust); AES-256-GCM crypto
- `docker-compose.yml` — PostgreSQL on port 5470

### GH200 — Inference Plane

| Spec | Value |
|------|-------|
| Unified memory | 624 GB (HBM3e + LPDDR5X via NVLink-C2C) |
| HBM3e (GPU-side) | 96 GB |
| LPDDR5X (Grace CPU-side) | 480 GB |
| Role | LLM inference, debate execution, code execution sandbox |

Components deployed here:

- `war-room-gh200/vllm-config/` — vLLM Docker launch configs for 3 personas
- `war-room-gh200/zmq_broker/` — ZeroMQ referee + asyncio Actor-Model orchestration
- `war-room-gh200/executor/sandbox.py` — Docker-based sandboxed code execution (Grace CPU)
- `war-room-gh200/workspace/` — Project file management on LPDDR5X
- `war-room-gh200/memory/` — 6-tier memory subsystem (G7, pgvector + PostgreSQL)
- `war-room-gh200/agents/` — System prompts for 4 personas (Scribe: API-only, Sprint 18)

Memory placement on GH200 (Sprint 17, 3-model, no cpu-offload):

| What | Where | Size |
|------|-------|------|
| Model weights + KV cache (3 models) | HBM3e | ~89.4 GiB (util 0.14+0.25+0.50) |
| Free HBM3e headroom | HBM3e | ~8.4 GiB |
| Debate context buffers | LPDDR5X | Minimal |
| Code execution workspace | LPDDR5X | ~10-50 MB per build |
| Memory system (pgvector) | LPDDR5X | <1 GB |

---

## Data Flow

How a mission flows end-to-end through the system:

```
1. DISPATCH (Hetzner C2)
   Operator → v11-orchestrator CLI
           → payload_dispatcher formats target as Arrow payload
           → secure-bridge sends over gRPC+TLS to GH200

2. ROUTING (GH200 — Architect)
   Architect receives Arrow payload via vLLM API (port 8000)
   Parses objective, defines success criteria, routes task
   PUSH → Sapper via ZeroMQ ipc://

3. BUILD (GH200 — Sapper)
   Sapper receives task via PULL from Architect (port 8001)
   Generates code / exploit chain / script
   PUSH → Auditor via ZeroMQ ipc://

4. ADVERSARIAL REVIEW (GH200 — Auditor)
   Auditor receives Sapper output via PULL (port 8002)
   Attacks output: finds logic flaws, missing cases
   Issues PASS or FAIL verdict
   PUSH result → Sapper (FAIL triggers revision loop)
   Loop continues until PASS or max rounds reached

5. SITREP COMPILATION (GH200 — Referee + Scribe API)
   asyncio referee calls Scribe (Gemini 2.5 Flash, API-only) to compile debate transcript into SITREP
   (zero HBM3e; API call via LiteLLM)

6. ENCRYPTION + RETURN (GH200 → Hetzner C2)
   Referee SITREP → AES-256-GCM encryption (secure-bridge/src/crypto.rs)
   Encrypted payload → gRPC stream back to Hetzner C2
   sitrep_collector receives, stores to PostgreSQL (port 5470)

7. MEMORY WRITE (G7+, GH200)
   Episode writer records mission outcome → episodic tier (pgvector)
   Consolidator checks: if ≥5 matching episodes → semantic abstraction
   Next mission retrieval pulls relevant patterns (500 token budget)
```

The asyncio Actor-Model referee (`war-room-gh200/zmq_broker/`) coordinates steps 2-5: it routes ZeroMQ messages between personas, enforces debate round limits, and triggers the SITREP pipeline on debate completion.

---

## Source of Truth

This document is extracted from `CLAUDE.md` (the authoritative project instructions). For gate criteria, sprint history, and risk register see:

- `CLAUDE.md` — Full project instructions including gate status
- `docs/GATE_PROTOCOL.md` — 8-framework gate execution protocol
- `docs/memory-budget.md` — HBM3e allocation per persona
- `docs/SPRINT_ROADMAP.md` — Sprint history and current sprint
- `spec.md` — War Room phases, gates, risks (V11 spec format)
