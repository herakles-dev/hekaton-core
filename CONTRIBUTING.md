# Contributing to Hekaton Core

Thank you for your interest in contributing.

Hekaton is a research-grade system. Contributions should maintain that standard: every change that affects
system behavior needs tests, and tests must pass before a PR is opened.

---

## Development Setup

```bash
git clone https://github.com/herakles-ai/hekaton-core.git
cd hekaton-core
./setup.sh                         # Creates venv, installs deps, copies .env
source .venv/bin/activate
cp .env.example .env               # Fill in HEKATON_DB_PASSWORD and GEMINI_API_KEY
docker compose up -d               # Start PostgreSQL (required for integration tests)
pytest tests/unit/                 # Fast unit tests — should all pass before you start
```

---

## Workflow

1. Fork the repository on GitHub
2. Create a branch: `git checkout -b feature/your-feature` or `fix/your-fix`
3. Make your changes
4. Add tests covering the new behavior
5. Run the test suite:
   ```bash
   pytest tests/unit/                          # Must pass
   pytest tests/integration/ -k "relevant"    # Run related integration tests
   ```
6. Commit with a clear message describing the change
7. Push to your fork and open a Pull Request against `main`

---

## Test Requirements

All PRs must:
- Pass `pytest tests/unit/` with zero failures
- Not reduce the test count (1929 baseline) without explicit justification
- Include new tests for any new module or behavior
- Pass `pytest tests/integration/` for changes that touch PostgreSQL, the router, or formations

Use `pytest --cov=war-room-gh200 --cov-report=term-missing` to check coverage on the module you changed.

Test layout:

```
tests/
  unit/               Fast, no external deps — run these always
  integration/        Requires Docker (PostgreSQL on port 5470)
  e2e/                Full pipeline, requires all services
    test_turboquant_*.py   10 TurboQuant modules (compression, memory, vLLM hook)
    test_memory_integration.py
    test_e2e_pipeline.py
```

---

## Code Style

- Python 3.10+ with type hints on all public functions
- Black formatting (line length 100): `black war-room-gh200/ research/ --line-length 100`
- Ruff for linting: `ruff check war-room-gh200/ research/`
- No wildcard imports
- Docstrings on all public classes and functions (Google style)
- Async functions where IO is involved — the system is asyncio throughout

---

## Architecture for Contributors

The system has six main subsystems. Contributing to one should not require deep knowledge of the others.

| Subsystem | Location | Key abstraction |
|-----------|----------|-----------------|
| ZMQ Debate Bus | `war-room-gh200/zmq_broker/` | `Actor`, `MissionQueue`, `KillSwitch` |
| Formation System | `war-room-gh200/formations/` | `FormationRunner`, `ReviewGate` |
| 6-Tier Memory | `war-room-gh200/memory/` | `MemoryStore`, `Consolidator`, `EpisodeWriter` |
| Hybrid Router | `war-room-gh200/router/` | `Router`, `ComplexityScorer`, `CostTracker` |
| Prompt Engine | `war-room-gh200/prompt_engine/` | `PromptEngine`, `PromptRegistry` |
| Self-Improvement | `war-room-gh200/self_improve/` | `Controller`, `Trajectory`, `StagingStore` |
| TurboQuant | `research/turboquant/` | `TurboQuantCore`, `VllmHook`, `LloydMax` |

Formation configurations are YAML files in `config/formations/`. Adding a new formation is a good first contribution — no Python required.

Role prompts are Markdown files in `config/prompts/{role}/{small,medium,large}.md`. Improving prompts for a specific role is another low-friction contribution.

---

## Adding a New Formation

1. Copy an existing formation: `cp config/formations/pipeline.yaml config/formations/my-formation.yaml`
2. Edit the YAML to define your topology, roles, and model assignments
3. Add a test in `tests/unit/test_formation_loader.py` verifying your YAML loads and validates
4. Run `pytest tests/unit/ -k formation` to confirm

---

## Adding Benchmark Missions

Benchmark missions live in `config/benchmarks/`. Each is a YAML file with a goal, expected output criteria, and difficulty level (1–5). Adding well-specified benchmark missions helps calibrate the system and provides reproducible evaluation targets.

---

## Reporting Issues

Use GitHub Issues. Include:

- **Steps to reproduce** — exact commands, input, environment
- **Expected behavior** — what should have happened
- **Actual behavior** — what happened instead, including full error output
- **Environment** — OS, Python version, GPU (if applicable), formation name
- **Relevant logs** — from `docker compose logs` or the dashboard

---

## Using Claude Code

This project is designed to work with [Claude Code](https://claude.ai/code). The `CLAUDE.md` file provides full architectural context. Claude Code can help you:

- Understand how any module works
- Write tests for new behavior
- Debug failing formations or memory retrieval
- Generate new formation YAML files

```bash
claude    # Open Claude Code in this directory
```

---

## Design Principles

Contributions that conflict with these will be declined:

1. **Every feature must be empirically validated.** If you claim improvement, show benchmark numbers.
2. **Simple interfaces over clever abstractions.** The system is already complex — don't add layers.
3. **Tests are not optional.** A behavior without a test is an assumption.
4. **Local-first.** The system should run meaningful workloads without cloud API keys.
5. **Fail fast and visibly.** Kill switches, error propagation, and structured logging are not optional.
