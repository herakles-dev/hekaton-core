# Hekaton Core — Autonomous Development Harness

> 10-LLM autonomous coding system on NVIDIA GH200. ZeroMQ IPC debate, Gemini API escalation,
> 6-tier pgvector memory, hybrid LiteLLM routing, self-improving scaffold.
> Validated: Formation E-TQ (32B Sapper + 32K context) | 1929 tests | TurboQuant 30/30 PASS.

## Quick Start

```bash
# 1. Copy and configure environment
cp .env.example .env
# Edit .env — set HEKATON_DB_PASSWORD, GEMINI_API_KEY, LAMBDA_API_KEY

# 2. Start PostgreSQL (required for memory system)
source .env && docker compose up -d

# 3. Run the test suite
pytest tests/

# 4. Run a benchmark mission (local mock — no GPU required)
python3 scripts/run_benchmark.py --level 1

# 5. Deploy to GH200 (requires cloud API key + SSH key)
HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh YOUR_GH200_IP
```

## Architecture

10 specialized LLMs debating via ZeroMQ `ipc://` on NVIDIA GH200 unified memory:
- 6 local AWQ-INT4 models (vLLM, up to 32B Sapper)
- 4 Gemini API support roles (researcher, worker, reasoner, executor)
- Python asyncio Actor-Model referee
- 6-tier pgvector memory (episodic, semantic, procedural, resource, knowledge, core)
- Hybrid LiteLLM router (local vs API, confidence-based, 98.9% API cost savings)
- Self-improving scaffold via OPRO prompt evolution (+20% PASS rate)
- TurboQuant KV cache compression (5.33x, 7GB freed, 32K context enabled)

Full architecture: `docs/architecture.md` | Stack decisions: `spec.md`

## Formation E-TQ (Recommended)

6 local + 4 API, ~73GB VRAM, 32K context everywhere.

```bash
HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh $GH200_IP
```

Topology: `architect -> sapper -> auditor -> sapper (loop)`
Full details: `config/formations/heavy-hitter-tq.yaml`

## Key Paths

```
war-room-gh200/zmq_broker/project_runner.py  # Mission entry point
war-room-gh200/formations/runner.py          # FormationRunner — central orchestration
config/formations/                           # Formation YAML files (11 formations)
config/prompts/{role}/{small,medium,large}.md  # 31 tiered prompt files
scripts/gh200-deploy.sh                      # GH200 one-command deploy
scripts/run_benchmark.py                     # 5-level benchmark suite
research/turboquant/                         # TurboQuant KV compression (ICLR 2026)
docs/gates.md                                # G0-G15 gate criteria and results
docs/SPRINT_ROADMAP.md                       # Full sprint history
```

## Services

| Service | Port | Purpose |
|---------|------|---------|
| PostgreSQL | 5470 | Mission tracking, 6-tier memory |
| Dashboard | 8475 | Live mission view (FastAPI + WebSocket) |
| vLLM (GH200) | 8000-8060 | Model inference endpoints |

## Configuration

All configuration via environment variables — see `.env.example` for the full list.

Key variables:
- `HEKATON_DB_PASSWORD` — PostgreSQL password (required)
- `GEMINI_API_KEY` — Google AI API key (required for API-backed formations)
- `LAMBDA_API_KEY` — Lambda Labs key (required for cloud deploy scripts)
- `HEKATON_FORMATION` — Formation to use (default: `heavy-hitter-tq`)

## Validated Results

| Gate | Result | Metric |
|------|--------|--------|
| G5 — 1hr endurance | PASS | 50% PASS, 18 missions |
| G7 — 6-tier memory | PASS | +14% PASS rate |
| G8 — Hybrid router | PASS | 98.9% API cost savings |
| G10 — Self-improvement | PASS | +20% PASS rate (OPRO) |
| G12 — Plug-and-play formations | PASS | 100% PASS, 12 instances |
| TurboQuant | 30/30 PASS | 5.33x compression, 7GB freed |
| Planning Swarm | PROVEN (A/B) | Statistically significant |

## Rules

**MUST:** Load .env before docker | Read files before editing | Use `pytest tests/` for validation

**NEVER:** Commit .env to git | Deploy without local mock passing first | Run large models on CPU
