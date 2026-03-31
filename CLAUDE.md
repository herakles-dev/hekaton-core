# Hekaton Core

**Version:** Sprint 31 | **Dashboard:** localhost:8475 | **DB:** localhost:5470
**Stack:** Python 3.10+ · ZeroMQ · vLLM · PostgreSQL + pgvector · LiteLLM · FastAPI

## What
Autonomous 10-LLM coding harness. Coordinates local (vLLM/GH200) and API (Gemini) models through
structured ZeroMQ debate: Planning Swarm → Architect → Sapper loop → Auditor → SITREP + memory.

## Quick Start

```bash
./setup.sh                                        # Install deps, init DB, copy .env
source .env && docker compose up -d               # Start PostgreSQL
pytest tests/                                     # 1929 tests
python3 scripts/run_benchmark.py --level 1        # Mock benchmark (no GPU needed)
python3 war-room-gh200/dashboard/api.py           # Dashboard at :8475
HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh $GH200_IP  # GH200 deploy
```

## Commands

### Development
```bash
pip install -r requirements.txt   # Install Python deps
pytest tests/                     # Full test suite (1929 tests)
pytest tests/unit/                # Fast unit tests (no Docker needed)
pytest tests/ -k "turboquant"    # TurboQuant compression tests
pytest tests/ --cov=war-room-gh200 --cov-report=term-missing  # Coverage
python3 scripts/run_benchmark.py --level 1   # Level 1 benchmark (mock)
python3 scripts/run_benchmark.py --level 3   # Level 3 benchmark (real models)
```

### Docker / Database
```bash
cp .env.example .env                  # Configure environment
docker compose up -d                  # Start PostgreSQL (port 5470)
docker compose logs -f                # Follow logs
docker compose down                   # Stop services
```

### GH200 Deployment
```bash
HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh $GH200_IP
# Flags: --dry-run (validate config only), --formation NAME
```

### Running Missions
```bash
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "write a Redis cache wrapper with TTL support" \
  --vllm-host $GH200_IP \
  --language python
```

## Architecture

```
war-room-gh200/
  zmq_broker/          Mission entry point — actor model, kill switch, ZMQ bus
  formations/          FormationRunner, Planning Swarm, Auditor review gate
  memory/              6-tier pgvector store (episodic, semantic, procedural...)
  router/              LiteLLM bridge, complexity scorer, cost tracker
  prompt_engine/       Tiered prompt loader (small/medium/large per role)
  self_improve/        OPRO prompt evolution, trajectory store, staging
  dashboard/           FastAPI + WebSocket real-time mission view
  command/             Phase orchestrator, spec parser, workspace manager
config/
  formations/          11 formation YAML files (heavy-hitter-tq recommended)
  prompts/{role}/      31 prompt files across 9 roles × 3 model size tiers
  init.sql             PostgreSQL schema (run once at first deploy)
research/turboquant/   TurboQuant ICLR 2026 — KV cache compression (5.33x, 7GB freed)
scripts/               gh200-deploy.sh, run_benchmark.py, g*_validation scripts
tests/unit/            Fast tests, no external deps
tests/integration/     Requires Docker (PostgreSQL)
tests/e2e/             Full pipeline tests
```

Debate topology (Formation E-TQ): `architect → sapper → auditor → sapper (loop)`.
Transport: ZeroMQ `ipc://`. Models: 6 local (vLLM) + 4 Gemini API roles.

## Key Files

```
war-room-gh200/zmq_broker/project_runner.py   Mission entry point
war-room-gh200/formations/runner.py           FormationRunner — central orchestration
war-room-gh200/formations/planning_swarm.py   Phase 0: DISCOVER + DEBATE + SCAFFOLD
war-room-gh200/formations/review_gate.py      Adversarial rubric review gate
war-room-gh200/memory/store.py                6-tier memory read/write
war-room-gh200/router/router.py               Hybrid LLM routing logic
research/turboquant/core.py                   TurboQuant KV compression core
research/turboquant/vllm_hook.py              vLLM integration hook
config/formations/heavy-hitter-tq.yaml        Recommended formation config
scripts/gh200-deploy.sh                       One-command GH200 deploy
scripts/run_benchmark.py                      5-level benchmark suite
docs/gates.md                                 G0-G15 gate criteria + results
```

## Configuration

All config via environment variables — see `.env.example` for full list.

Required: `HEKATON_DB_PASSWORD` (PostgreSQL), `GEMINI_API_KEY` (API-backed formations).
Optional: `HEKATON_FORMATION` (default: `heavy-hitter-tq`), `HEKATON_LOG_LEVEL` (default: `INFO`),
          `HEKATON_DB_HOST` (default: `localhost`), `HEKATON_DB_PORT` (default: `5470`).
GH200 deploy only: `LAMBDA_API_KEY`.

Formation YAML: `config/formations/heavy-hitter-tq.yaml`
Role prompts: `config/prompts/{role}/{small,medium,large}.md`

## Rules

**MUST:** Load `.env` before docker commands | Read files before editing | `pytest tests/unit/` before any PR

**NEVER:** Commit `.env` to git | Run 2.7B+ models on CPU | Deploy without local mock passing first
