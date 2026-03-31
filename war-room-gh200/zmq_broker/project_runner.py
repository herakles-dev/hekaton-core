"""
project_runner.py — Multi-task project orchestrator for the War Room.

Replaces single-mission loops for application building. The Architect decomposes
a high-level goal into a task list, then each task runs through its own
Sapper→Executor→Auditor debate loop. Artifacts accumulate in a workspace.

Flow:
    1. Architect receives project directive → decomposes into N tasks
    2. For each task (sequential):
       a. Sapper writes code (multi-file format)
       b. Executor runs code in sandbox → real test results
       c. Auditor reviews code + test output → PASS/FAIL
       d. On PASS: git commit, update workspace
       e. On FAIL after max_rounds: skip or retry
    3. Scribe compiles project-level SITREP
    4. Athenaeum ingests project knowledge

Usage (CLI):
    python3 project_runner.py \\
        --goal "Build a Flask REST API for user management with CRUD endpoints and tests" \\
        --vllm-host localhost \\
        --language python

Usage (library):
    from project_runner import run_project
    result = await run_project(
        goal="Build a Flask REST API...",
        vllm_host="localhost",
        language="python",
    )
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_HEKATON_ROOT = Path(__file__).parents[2]
_ZMQ_BROKER_DIR = Path(__file__).parent

# Ensure sibling directories are on sys.path for imports (adversarial_loop_gh200,
# prompt_engine, formations, etc.) regardless of how this script is launched.
# Sprint 30 fix: fresh GH200 instances had ModuleNotFoundError without this.
for _p in [
    str(_HEKATON_ROOT),
    str(_HEKATON_ROOT / "scripts" / "war-room-mock"),
    str(_HEKATON_ROOT / "war-room-gh200"),
]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adversarial_loop_gh200 import (
    VLLMBackend,
    DebateLogger,
    DebateEvent,
    Sitrep,
    run_debate,
    load_prompt,
    estimate_tokens,
    _DEFAULT_MAX_ROUNDS,
    _DEFAULT_ROUND_TIMEOUT,
    _DEFAULT_MAX_TOKENS,
    _DEFAULT_TEMPERATURE,
    _DEFAULT_PASS_THRESH,
    _DEFAULT_PERSONA_CTX,
    _DEFAULT_PERSONA_PORTS,
    _IPC_DIR,
    _AGENTS_DIR,
)

try:
    from parse_verdict import parse_sapper_verdict
except ImportError:
    parse_sapper_verdict = None

# Shared contracts -- log-only validation at handoff boundaries
try:
    from contracts import (
        ArchitectDecomposition,
        SapperSubmission,
        AuditorVerdict,
        validate_handoff,
    )
    _HAS_CONTRACTS = True
except ImportError:
    _HAS_CONTRACTS = False
    ArchitectDecomposition = None  # type: ignore[assignment]
    SapperSubmission = None  # type: ignore[assignment]
    AuditorVerdict = None  # type: ignore[assignment]
    def validate_handoff(data, model_class, context=""):  # type: ignore[misc]
        return None

try:
    from executor.sandbox import CodeSandbox, _DEFAULT_ENV as _EXECUTOR_DEFAULT_ENV
    HAS_EXECUTOR = True
except ImportError:
    HAS_EXECUTOR = False
    _EXECUTOR_DEFAULT_ENV: dict = {}  # type: ignore[assignment]

# Formation-aware dispatch (G12) — optional; falls back to hardcoded path
try:
    from config_loader import load_formation
    from formations.formation_bridge import build_all as _formation_build_all
    from formations.runner import FormationRunner, FormationResult
    HAS_FORMATIONS = True
except ImportError:
    HAS_FORMATIONS = False

try:
    from workspace.manager import ProjectWorkspace
    HAS_WORKSPACE = True
except ImportError:
    HAS_WORKSPACE = False

try:
    from workspace.athenaeum_bridge import AthenaeumBridge
    HAS_ATHENAEUM = True
except ImportError:
    HAS_ATHENAEUM = False

# Router (Track 2, G8) -- optional; falls back to all-local if unavailable
try:
    from router import HybridRouter, CostTracker, RoutingDecision
    HAS_ROUTER = True
except ImportError:
    HAS_ROUTER = False

# Track 3 integrations — all optional, gracefully degrade
try:
    from monitoring.meta_eval import MetaEval
    HAS_META_EVAL = True
except ImportError:
    HAS_META_EVAL = False

try:
    from memory.project_store import ProjectStore
    HAS_PROJECT_STORE = True
except ImportError:
    HAS_PROJECT_STORE = False

try:
    from memory.store import MemoryStore as _MemoryStore
    from memory.embedding import EmbeddingEngine as _MemoryEmbeddingEngine
    from memory.retrieval import MemoryRetriever
    HAS_MEMORY_RETRIEVAL = True
except ImportError:
    HAS_MEMORY_RETRIEVAL = False

try:
    from workspace.dependency_extractor import DependencyExtractor
    HAS_DEP_EXTRACTOR = True
except ImportError:
    HAS_DEP_EXTRACTOR = False

try:
    from formations.code_map import build_code_map, CodeMap as _CodeMap
    HAS_CODE_MAP = True
except ImportError:
    HAS_CODE_MAP = False

# Conservative per-persona token estimates for cost tracking
# (prompt=4000 + completion=2000 per debate round call)
_ESTIMATE_PROMPT_TOKENS = 4000
_ESTIMATE_COMPLETION_TOKENS = 2000


# ── Planning swarm gate ───────────────────────────────────────────────────────


def _should_use_planning_swarm(formation) -> bool:
    """Determine if the planning swarm should be used for this formation.

    Requires: architect role in formation + GEMINI_API_KEY for DISCOVER phase.
    Disabled by HEKATON_SKIP_PLANNING_SWARM=1 env var (for A/B testing).
    """
    if os.environ.get("HEKATON_SKIP_PLANNING_SWARM", ""):
        return False
    slots = set(getattr(formation, "persona_slots", {}).keys())
    has_architect = "architect" in slots
    has_gemini = bool(os.environ.get("GEMINI_API_KEY", ""))
    return has_architect and has_gemini


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class TaskResult:
    """Result of a single task debate."""
    task_name: str
    task_index: int
    verdict: str
    score: float
    rounds: int
    total_ms: float
    artifact: str = ""
    commit_hash: str = ""


@dataclass
class ProjectResult:
    """Result of a complete project build."""
    project_id: str
    goal: str
    language: str
    task_count: int
    tasks_passed: int
    tasks_failed: int
    task_results: list[TaskResult] = field(default_factory=list)
    total_ms: float = 0.0
    workspace_path: str = ""
    files_created: list[str] = field(default_factory=list)
    git_commits: list[str] = field(default_factory=list)
    integration_test_passed: Optional[bool] = None
    integration_test_output: str = ""

    @property
    def success(self) -> bool:
        return self.tasks_failed == 0 and self.tasks_passed > 0


# ── Formation-aware debate dispatch ───────────────────────────────────────────

async def run_formation_debate(
    task: str,
    llm: "VLLMBackend",
    formation_name: str,
    mission_id: str,
    max_rounds: int = _DEFAULT_MAX_ROUNDS,
    round_timeout: int = _DEFAULT_ROUND_TIMEOUT,
    agents_dir: Optional[Path] = None,
    memory_context: str = "",
    routing_decisions: Optional[dict] = None,
    code_map: Optional[dict] = None,
    language: str = "python",
    task_plan: str = "",
    project_context: str = "",
    existing_files: Optional[list[str]] = None,
    memory_store=None,
    episode_writer=None,
) -> "Sitrep":
    """Run a single debate task through FormationRunner instead of run_debate().

    Called when HEKATON_FORMATION env var is set to a non-empty, non-"default"
    value. Returns a Sitrep-compatible object so the rest of run_project() is
    unchanged.

    Args:
        task: Full task string (may include project progress header).
        llm: Initialised VLLMBackend (used as the InferenceBackend).
        formation_name: Bare formation name (e.g. "war-room") or an absolute
            path to a formation YAML file.
        mission_id: Unique identifier for this debate (used for IPC path scoping).
        max_rounds: Max rounds override (falls back to formation YAML value if 0).
        memory_context: Optional memory context string to prepend to the task.
            When non-empty it is injected before the task text so all formation
            personas benefit from prior mission patterns.
        routing_decisions: Optional per-persona routing dict (persona → RoutingDecision).
            When provided, applied to ``llm`` before the formation runner starts.
        round_timeout: Per-round timeout override (same fall-back rule).
        agents_dir: Directory containing persona prompt .md files.
        code_map: Optional {filename: content} dict from the project code map
            (built by run_project after each committed task). Passed into
            FormationRunner.run() so the intel swarm and review gate can
            reason about files produced by prior tasks.
    """
    if not HAS_FORMATIONS:
        raise RuntimeError(
            "Formation dispatch requested but formations module could not be "
            "imported. Check that war-room-gh200/formations/ is on sys.path."
        )

    # FIX-2: Wire routing decisions into the backend before any LLM calls.
    # set_routing_decisions() is a no-op when routing_decisions is None/empty,
    # so this is safe even when the router is disabled.
    if routing_decisions is not None:
        try:
            llm.set_routing_decisions(routing_decisions)
        except Exception:
            pass  # Non-critical — debate proceeds with current routing state

    # FIX-3: Prepend memory context so all formation personas see prior patterns.
    if memory_context:
        task = f"{task}\n\n--- MEMORY CONTEXT ---\n{memory_context}\n--- END MEMORY ---"

    # Resolve formation YAML path
    if os.path.isabs(formation_name) or formation_name.endswith(".yaml"):
        formation_path = formation_name
    else:
        formation_path = str(_HEKATON_ROOT / "config" / "formations" / f"{formation_name}.yaml")

    formation = load_formation(formation_path, project_root=_HEKATON_ROOT)

    # Override debate parameters from caller if provided
    if max_rounds > 0:
        formation.debate.max_rounds = max_rounds
    if round_timeout > 0:
        formation.debate.round_timeout_s = round_timeout

    # Build runtime parameters from formation config
    _agents_dir = agents_dir or _AGENTS_DIR
    runtime = _formation_build_all(formation, agents_dir=Path(_agents_dir))

    # Mission-scoped IPC directory prevents socket collisions between tasks
    ipc_dir = f"{_IPC_DIR}/{mission_id}"

    runner = FormationRunner(
        formation=formation,
        backend=llm,
        mission_id=mission_id,
        ipc_dir=ipc_dir,
        prompts=runtime["system_prompts"],
    )
    # Attach memory handles so post_task_learn can persist patterns
    runner._memory_store = memory_store
    runner._episode_writer = episode_writer

    fr: FormationResult = await runner.run(
        task,
        code_map=code_map,
        language=language,
        task_plan=task_plan,
        project_context=project_context,
        existing_files=existing_files,
    )

    # FormationResult satisfies the DebateOutcome protocol: it exposes
    # final_verdict, final_score, rounds_taken, total_ms, approved_artifact,
    # task, and mission_id directly.  Return it as-is — no shim needed.
    return fr  # type: ignore[return-value]


# ── Architect task decomposition ──────────────────────────────────────────────

_PROJECT_RE = re.compile(r"PROJECT\s*:\s*(.+)", re.IGNORECASE)
_TEST_CMD_RE = re.compile(r"TEST_COMMAND\s*:\s*(.+)", re.IGNORECASE)
_LANG_RE = re.compile(r"LANGUAGE\s*:\s*(\w+)", re.IGNORECASE)
_TASK_COUNT_RE = re.compile(r"TASK_COUNT\s*:\s*(\d+)", re.IGNORECASE)

# Format B (new): "TASK N: title" blocks — each block runs until the next TASK header.
# Captures the block title in group 2 and everything up to (but not including) the
# next TASK N: marker or end of string in group 2 (via DOTALL lookahead).
_TASK_BLOCK_RE = re.compile(
    r"TASK\s+(\d+)\s*:\s*(.+?)(?=\nTASK\s+\d+\s*:|$)",
    re.IGNORECASE | re.DOTALL,
)
_BLOCK_DESC_RE = re.compile(r"DESCRIPTION\s*:\s*(.+)", re.IGNORECASE)
_BLOCK_FILES_RE = re.compile(r"^FILES\s*:\s*(.+)", re.IGNORECASE | re.MULTILINE)
_BLOCK_TEST_RE = re.compile(r"TEST_CMD\s*:\s*(.+)", re.IGNORECASE)
_BLOCK_DEPENDS_RE = re.compile(r"DEPENDS_ON\s*:\s*(.+)", re.IGNORECASE)
_BLOCK_FILES_PRODUCED_RE = re.compile(r"FILES_PRODUCED\s*:\s*(.+)", re.IGNORECASE)
_INTEGRATION_TEST_RE = re.compile(r"INTEGRATION_TEST\s*:\s*(.+)", re.IGNORECASE)

# Format B (legacy): "TASKS:\n1. text\n2. text" flat list.
_TASKS_LEGACY_RE = re.compile(r"TASKS\s*:\s*\n([\s\S]+?)(?=TEST_COMMAND|$)", re.IGNORECASE)
_TASK_LINE_RE = re.compile(r"^\s*\d+\.\s*(.+)", re.MULTILINE)


def _parse_task_blocks(text: str) -> list:
    """Parse Format B (new): TASK N: title / DESCRIPTION / FILES / TEST_CMD blocks.

    Returns a list of task dicts, one per TASK block. Each dict contains:
      - "description": rich single-line string the Sapper can act on directly
      - "depends_on": raw string value of DEPENDS_ON field (default "")
      - "files_produced": raw string value of FILES_PRODUCED field (default "")

    Returns an empty list if no TASK N: markers are found (caller tries legacy format).
    """
    blocks = list(_TASK_BLOCK_RE.finditer(text))
    if not blocks:
        return []

    tasks = []
    for m in blocks:
        # group(2) contains the title line plus the rest of the block body
        body = m.group(2)
        title = body.strip().splitlines()[0].strip()

        desc_m = _BLOCK_DESC_RE.search(body)
        files_m = _BLOCK_FILES_RE.search(body)
        test_m = _BLOCK_TEST_RE.search(body)
        depends_m = _BLOCK_DEPENDS_RE.search(body)
        files_produced_m = _BLOCK_FILES_PRODUCED_RE.search(body)

        # Build a rich task string the Sapper can act on directly
        parts = [title]
        if desc_m:
            desc = desc_m.group(1).strip()
            if desc.lower() != title.lower():
                parts.append(desc)
        if files_m:
            parts.append(f"Files to create: {files_m.group(1).strip()}")
        if test_m:
            parts.append(f"Verify with: {test_m.group(1).strip()}")

        tasks.append({
            "description": " | ".join(parts),
            "depends_on": depends_m.group(1).strip() if depends_m else "",
            "files_produced": files_produced_m.group(1).strip() if files_produced_m else "",
        })

    return tasks


def _parse_legacy_task_list(text: str) -> list:
    """Parse Format B (legacy): TASKS:\\n1. text\\n2. text flat list.

    Returns a list of task strings, or empty list if no TASKS: header found.
    """
    legacy_m = _TASKS_LEGACY_RE.search(text)
    if not legacy_m:
        return []

    raw = legacy_m.group(1)
    tasks = []
    for lm in _TASK_LINE_RE.finditer(raw):
        task_text = lm.group(1).strip()
        if task_text:
            tasks.append(task_text)
    return tasks


def parse_architect_project(text: str) -> dict:
    """Parse Architect's project decomposition output.

    Supports three formats in priority order:
      1. Format B (new): TASK N: / DESCRIPTION / FILES / TEST_CMD blocks
      2. Format B (legacy): TASKS:\\n1. item\\n2. item flat list
      3. Fallback: treat the whole output as a single task (single-task goals)

    Returns:
        {
            "project_name": str,
            "tasks": list[str],        # one flat description string per task, never empty
            "task_details": list[dict], # [{description, depends_on, files_produced}] for block format
            "test_command": str,
            "integration_test": str,   # INTEGRATION_TEST field if present, else ""
            "language": str,
        }
    """
    project_match = _PROJECT_RE.search(text)
    project_name = project_match.group(1).strip() if project_match else "project"

    # 1. Try new block format first (most reliable for multi-module goals)
    task_details = _parse_task_blocks(text)

    task_details_list: list[dict] = []
    tasks: list[str]

    if task_details:
        # New block format: each entry is a dict with description + metadata
        task_details_list = task_details  # type: ignore[assignment]
        tasks = [td["description"] for td in task_details_list]
    else:
        # 2. Fall back to legacy flat list (backwards compat with pre-existing outputs)
        legacy_tasks = _parse_legacy_task_list(text)
        if legacy_tasks:
            tasks = legacy_tasks
        else:
            # 3. Last resort: whole output as one task (backwards compat for single-task goals)
            tasks = [text.strip()]
        task_details_list = [{"description": t, "depends_on": "", "files_produced": ""} for t in tasks]

    test_match = _TEST_CMD_RE.search(text)
    test_cmd = test_match.group(1).strip() if test_match else "python -m pytest tests/ -v"

    integration_test_match = _INTEGRATION_TEST_RE.search(text)
    integration_test = integration_test_match.group(1).strip() if integration_test_match else ""

    lang_match = _LANG_RE.search(text)
    language = lang_match.group(1).strip().lower() if lang_match else "python"

    return {
        "project_name": project_name,
        "tasks": tasks,
        "task_details": task_details_list,
        "test_command": test_cmd,
        "integration_test": integration_test,
        "language": language,
    }


# ── Project runner ────────────────────────────────────────────────────────────

async def run_project(
    goal: str,
    vllm_host: str = "localhost",
    language: str = "python",
    project_id: Optional[str] = None,
    output_dir: Optional[str] = None,
    max_rounds: int = _DEFAULT_MAX_ROUNDS,
    round_timeout: int = _DEFAULT_ROUND_TIMEOUT,
    max_tokens: int = _DEFAULT_MAX_TOKENS,
    temperature: float = _DEFAULT_TEMPERATURE,
    pass_thresh: float = _DEFAULT_PASS_THRESH,
    persona_ports: Optional[dict] = None,
    persona_ctx: Optional[dict] = None,
    agents_dir: Optional[str] = None,
    use_router: bool = True,
) -> ProjectResult:
    """Run a multi-task project build through the War Room.

    Args:
        goal: High-level project description (sent to Architect for decomposition)
        vllm_host: vLLM server hostname
        language: Primary language (python/node/go/rust)
        project_id: Workspace ID (auto-generated if None)
        output_dir: Base output directory for logs
        max_rounds: Max debate rounds per task
        round_timeout: Timeout per debate round
    """
    t0 = time.perf_counter()

    # Generate project ID
    if not project_id:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        project_id = f"proj-{ts}"

    # Output directory
    _output_dir = Path(output_dir) if output_dir else Path(f"results/projects/{project_id}")
    _output_dir.mkdir(parents=True, exist_ok=True)

    # Agents directory
    _agents_dir = Path(agents_dir) if agents_dir else _AGENTS_DIR

    # Formation-aware port/context resolution
    formation_name = os.environ.get("HEKATON_FORMATION", "")
    _formation = None
    if formation_name and formation_name != "default" and HAS_FORMATIONS:
        try:
            _formation_path = (
                formation_name
                if os.path.isabs(formation_name) or formation_name.endswith(".yaml")
                else str(_HEKATON_ROOT / "config" / "formations" / f"{formation_name}.yaml")
            )
            _formation = load_formation(_formation_path, project_root=_HEKATON_ROOT)
            _runtime = _formation_build_all(_formation, agents_dir=Path(_agents_dir))
            _ports = _runtime["persona_ports"]
            _ctx = _runtime["persona_ctx"]
        except Exception as _fe:
            print(f"  Formation load failed ({_fe}), falling back to default ports")
            _ports = dict(persona_ports) if persona_ports else dict(_DEFAULT_PERSONA_PORTS)
            _ctx = dict(persona_ctx) if persona_ctx else dict(_DEFAULT_PERSONA_CTX)
            _formation = None
    else:
        _ports = dict(persona_ports) if persona_ports else dict(_DEFAULT_PERSONA_PORTS)
        _ctx = dict(persona_ctx) if persona_ctx else dict(_DEFAULT_PERSONA_CTX)

    # Initialize logger
    logger = DebateLogger(gate="project", output_dir=_output_dir)

    print("=" * 70)
    print(f"  WAR ROOM PROJECT BUILD")
    print("=" * 70)
    print(f"  Goal: {goal[:80]}{'...' if len(goal) > 80 else ''}")
    print(f"  Language: {language}")
    print(f"  Project: {project_id}")
    print(f"  Output: {_output_dir}")
    if formation_name and formation_name != "default":
        print(f"  Formation: {formation_name}{' (loaded)' if _formation else ' (fallback to default)'}")
    print()

    # ── Initialize infrastructure ─────────────────────────────────────────
    executor = None
    workspace = None

    if HAS_EXECUTOR:
        executor = CodeSandbox()
        docker_ok = await executor.check_docker()
        print(f"  Executor: {'ready' if docker_ok else 'Docker not available (text-only mode)'}")
        if not docker_ok:
            executor = None

    if HAS_WORKSPACE:
        workspace = ProjectWorkspace()
        await asyncio.to_thread(workspace.create_project, project_id, language)
        print(f"  Workspace: {workspace.root / project_id}")

    # ── Initialize hybrid router ──────────────────────────────────────────
    router: Any = None
    cost_tracker: Any = None

    if use_router and HAS_ROUTER:
        try:
            router = HybridRouter()
            cost_tracker = CostTracker()
            status = router.status()
            print(f"  Router: strategy={status['strategy']} "
                  f"local={len(status['local_models'])} "
                  f"api={'yes' if status['api_configured'] else 'no'}")
        except Exception as exc:
            print(f"  Router: init failed ({exc}), proceeding with all-local routing")
            router = None
            cost_tracker = None
    elif not use_router:
        print("  Router: disabled via --no-router flag")
    else:
        print("  Router: unavailable (import failed), proceeding with all-local routing")

    # ── Initialize Track 3 subsystems ────────────────────────────────────
    meta_eval = None
    project_store = None
    dep_extractor = None
    athenaeum_bridge = None

    if HAS_META_EVAL:
        meta_eval = MetaEval(window_size=10, evolution_threshold=0.40)
        print(f"  MetaEval: active (window=10, auto-OPRO at <40% PASS)")

    if HAS_PROJECT_STORE:
        try:
            db_url = os.environ.get("HEKATON_DB_URL", "postgresql://hekaton@localhost:5470/hekaton")
            project_store = ProjectStore(database_url=db_url)
            project_store.ensure_project(project_id, name=goal[:100], language=language, description=goal)
            print(f"  ProjectStore: active (project={project_id})")
        except Exception as exc:
            print(f"  ProjectStore: init failed ({exc})")
            project_store = None

    if HAS_DEP_EXTRACTOR and project_store:
        dep_extractor = DependencyExtractor(project_store=project_store)
        print(f"  DependencyExtractor: active")

    if HAS_ATHENAEUM:
        try:
            athenaeum_bridge = AthenaeumBridge()
            if await athenaeum_bridge.is_available():
                print(f"  Athenaeum: connected")
            else:
                print(f"  Athenaeum: unavailable (will skip ingestion)")
                athenaeum_bridge = None
        except Exception as exc:
            print(f"  Athenaeum: init failed ({exc})")
            athenaeum_bridge = None

    # ── Initialize memory retriever (FIX-3) ──────────────────────────────
    # Instantiated once per project so the embedding engine is reused across
    # tasks. Retrieval itself happens inside the per-task loop below.
    memory_retriever: Any = None
    if HAS_MEMORY_RETRIEVAL and not os.environ.get("HEKATON_SKIP_MEMORY", ""):
        try:
            _mem_db_url = os.environ.get(
                "HEKATON_DB_URL",
                "postgresql://hekaton@localhost:5470/hekaton",
            )
            _mem_store = _MemoryStore(database_url=_mem_db_url)
            _mem_engine = _MemoryEmbeddingEngine()
            memory_retriever = MemoryRetriever(_mem_store, _mem_engine)
            print("  MemoryRetriever: active")
        except Exception as exc:
            print(f"  MemoryRetriever: init failed ({exc}), proceeding without memory context")
            memory_retriever = None

    # ── Step 1: Architect decomposes the goal ─────────────────────────────
    print(f"\n--- ARCHITECT: Decomposing goal ---")
    # Port→model name mapping from formation bridge (swarm multi-instance routing)
    _port_model_names = None
    if _formation is not None:
        try:
            _port_model_names = _runtime.get("port_model_names")
        except NameError:
            pass

    llm = VLLMBackend(
        host=vllm_host,
        persona_ports=_ports,
        persona_ctx=_ctx,
        max_tokens=max_tokens,
        temperature=temperature,
        logger=logger,
        port_model_names=_port_model_names,
    )

    # ── Planning swarm (Sprint 29): research-driven multi-round planning ──
    # Replaces the single-shot Architect call when a formation is loaded and
    # GEMINI_API_KEY is available.  Falls back to single-shot on any failure.
    _planning_result = None
    _planning_skeleton: dict = {}
    _planning_kb: dict = {}
    _command_routing: str = ""
    arch_output: str = ""

    if _formation is not None and _should_use_planning_swarm(_formation):
        try:
            from formations.planning_swarm import run_planning_swarm, PlanningResult
            _available_roles = set(_ports.keys())
            _swarm_prompts = _runtime.get("system_prompts", {})
            print("  Planning swarm: starting (DISCOVER → DEBATE → SCAFFOLD)")

            _planning_result = await asyncio.wait_for(
                run_planning_swarm(
                    goal=goal,
                    language=language,
                    backend=llm,
                    available_roles=_available_roles,
                    prompts=_swarm_prompts,
                ),
                timeout=round_timeout * 3,  # generous budget for multi-phase planning
            )

            arch_output = _planning_result.arch_output
            _planning_skeleton = _planning_result.skeleton
            _planning_kb = _planning_result.knowledge_base
            _command_routing = _planning_result.command_routing

            print(
                f"  Planning swarm complete: "
                f"discover={_planning_result.discover_roles}/10, "
                f"debate={_planning_result.debate_rounds} rounds, "
                f"scaffold={len(_planning_skeleton)} files, "
                f"total={_planning_result.total_ms:.0f}ms"
            )
        except Exception as _ps_exc:
            print(f"  Planning swarm failed ({_ps_exc}), falling back to single-Architect")
            _planning_result = None

    # ── Fallback: single-shot Architect decomposition ─────────────────────
    if _planning_result is None:
        architect_prompt = load_prompt("architect", _agents_dir)
        directive = (
            f"C2 Directive: {goal}\n"
            f"Language: {language}\n"
            "Decompose this into a project using Format B. "
            "Each distinct module, component, or test suite MUST be a SEPARATE TASK block. "
            "Use the TASK N: / DESCRIPTION / FILES / TEST_CMD block format. "
            "Do NOT bundle multiple modules into one task."
        )

        try:
            arch_output = await asyncio.wait_for(
                llm.generate("architect", architect_prompt, directive),
                timeout=round_timeout,
            )
        except Exception as e:
            print(f"  Architect failed: {e}")
            return ProjectResult(
                project_id=project_id, goal=goal, language=language,
                task_count=0, tasks_passed=0, tasks_failed=1,
                total_ms=(time.perf_counter() - t0) * 1000,
            )

        # Command routing (single-Architect path only — planning swarm includes this)
        if len(arch_output) > 100 and _ports.get("command"):
            try:
                from formations.on_demand import consult_command, ConsultResult as _CR
                _command_prompt = load_prompt("command", _agents_dir)
                _cmd_result = await asyncio.wait_for(
                    consult_command(llm, arch_output, _ports, _command_prompt),
                    timeout=round_timeout,
                )
                if _cmd_result.advisory:
                    _command_routing = _cmd_result.advisory
                    print(f"  Command routing:\n{_command_routing[:400]}")
            except Exception as _cmd_exc:
                print(f"  Command routing: skipped ({_cmd_exc})")

    project_plan = parse_architect_project(arch_output)
    tasks = project_plan["tasks"]
    test_cmd = project_plan["test_command"]
    integration_test_cmd = project_plan.get("integration_test", "") or test_cmd

    # Log-only validation: tasks list must have at least one entry
    validate_handoff(
        {"tasks": [{"description": t} for t in tasks]},
        ArchitectDecomposition,
        "architect",
    )

    print(f"  Project: {project_plan['project_name']}")
    print(f"  Tasks: {len(tasks)}")
    for i, t in enumerate(tasks, 1):
        print(f"    {i}. {t[:70]}{'...' if len(t) > 70 else ''}")
    print(f"  Test command: {test_cmd}")
    if _planning_skeleton:
        print(f"  Skeleton: {len(_planning_skeleton)} stub files")
    print()

    if workspace:
        workspace.update_task_progress(project_id, task_count=len(tasks))

    # ── Step 2: Execute each task through debate loop ─────────────────────
    task_results: list[TaskResult] = []
    tasks_passed = 0
    tasks_failed = 0

    # Code map: updated after every task commit, injected into next task's context
    project_code_map = _CodeMap() if HAS_CODE_MAP else None
    code_map_brief = ""

    for i, task_desc in enumerate(tasks, 1):
        print(f"--- TASK {i}/{len(tasks)}: {task_desc[:60]}... ---")

        # Build task progress header so Architect/Sapper know project state
        completed_tasks = [
            f"  {tr.task_index}. {tr.task_name} {'✓' if tr.verdict == 'PASS' else '✗'}"
            for tr in task_results
        ]
        progress_header = ""
        if completed_tasks:
            progress_header = (
                f"\n\n--- PROJECT PROGRESS ---\n"
                f"Task {i}/{len(tasks)}: \"{task_desc[:60]}\"\n"
                f"Completed:\n" + "\n".join(completed_tasks) + "\n"
                f"--- END PROGRESS ---"
            )

        # Build context: include prior files so Sapper can build on them
        project_context = ""
        if workspace:
            project_context = workspace.get_project_context(project_id, max_chars=4000)

        # Construct task with progress + project context
        full_task = task_desc + progress_header
        if project_context:
            full_task += f"\n\n--- EXISTING PROJECT FILES ---\n{project_context}\n--- END PROJECT FILES ---"
        if code_map_brief:
            full_task += f"\n\n{code_map_brief}"

        # Inject planning swarm skeleton stubs for this task's files
        if _planning_skeleton:
            # Match skeleton files to this task by checking if the task
            # description references a filename from the skeleton
            _task_lower = task_desc.lower()
            _relevant_stubs = {}
            for f, c in _planning_skeleton.items():
                _stem = Path(f).stem.lower()
                # Match on: stem in task, full path in task, or any path
                # component in task (handles src/physics.js → "physics")
                if (_stem in _task_lower
                        or f.lower() in _task_lower
                        or any(part.lower() in _task_lower for part in Path(f).parts)):
                    _relevant_stubs[f] = c
            if _relevant_stubs:
                _stub_text = "\n\n".join(
                    f"--- SKELETON: {f} ---\n{c[:800]}\n--- END SKELETON ---"
                    for f, c in list(_relevant_stubs.items())[:3]  # max 3 files, 800 chars each
                )
                if len(_stub_text) > 2500:
                    _stub_text = _stub_text[:2500] + "\n... [skeleton truncated]"
                full_task += (
                    f"\n\n{_stub_text}\n\n"
                    "IMPORTANT: Implement the stubs above. Do NOT change function signatures."
                )

        # Inject planning KB into early tasks only — KB is most valuable for
        # Inject planning KB into task 1 only — later tasks get research via
        # intel_swarm which queries Gemini live with task-specific context.
        # Cap at 1000 chars to preserve Sapper response budget.
        if _planning_kb and i == 1:
            _kb_summary = "\n".join(
                f"[{role.upper()}] {text[:100]}"
                for role, text in _planning_kb.items()
                if text and text.strip()
            )
            if _kb_summary:
                full_task += f"\n\n--- PROJECT KNOWLEDGE ---\n{_kb_summary[:1000]}\n--- END KNOWLEDGE ---"

        # Routing decision — must happen before debate loop starts
        routing_decisions: dict = {}
        if router is not None:
            try:
                routing_decisions = router.route_mission(task_desc, language=language)
                print("  Routing decisions:")
                for persona, decision in routing_decisions.items():
                    print(f"    {persona:10s}: {decision.provider:5s} -> {decision.model_id}")
            except Exception as exc:
                print(f"  Router: route_mission failed ({exc}), using all-local")
                routing_decisions = {}

        # FIX-2: Push routing decisions into the shared VLLMBackend so that
        # the next generate() calls respect the router's per-persona choices.
        # This must happen before either dispatch path is entered.
        try:
            llm.set_routing_decisions(routing_decisions)
        except Exception as exc:
            print(f"  Router: set_routing_decisions failed ({exc}), continuing with existing state")

        # FIX-3: Retrieve memory context for this task and inject it into
        # the task string for both dispatch paths.
        memory_context = ""
        if memory_retriever is not None:
            try:
                memory_context = memory_retriever.retrieve_context(
                    task=task_desc,
                    target_type=language,
                )
                if memory_context:
                    print(f"  Memory: {len(memory_context)} chars retrieved")
            except Exception as exc:
                print(f"  Memory: retrieval failed ({exc})")

        # Mission-scoped ZMQ socket paths (used by the legacy path only)
        safe_id = f"{project_id}_task{i}"
        addr_sapper_in = f"ipc://{_IPC_DIR}/{safe_id}_sapper.ipc"
        addr_auditor_in = f"ipc://{_IPC_DIR}/{safe_id}_auditor.ipc"

        if _formation is not None:
            # Formation-aware path: FormationRunner drives the debate topology.
            # memory_context and routing_decisions are applied inside the function.
            # code_map carries the structural view of files from prior tasks so
            # the intel swarm and review gate see the growing codebase, not just {}.
            _current_code_map = (
                project_code_map.files if project_code_map is not None else None
            )
            # Collect existing files for intel swarm + review gate context
            _ws_files = []
            if workspace:
                try:
                    _ws_files = workspace.list_files(project_id)
                except Exception:
                    _ws_files = []

            sitrep = await run_formation_debate(
                task=full_task,
                llm=llm,
                formation_name=formation_name,
                mission_id=safe_id,
                max_rounds=max_rounds,
                round_timeout=round_timeout,
                agents_dir=_agents_dir,
                memory_context=memory_context,
                routing_decisions=routing_decisions,
                code_map=_current_code_map,
                language=language,
                task_plan=arch_output,
                project_context=project_context,
                existing_files=_ws_files,
                memory_store=_mem_store if HAS_MEMORY_RETRIEVAL and memory_retriever else None,
                episode_writer=None,  # Episode writing handled by project_runner post-loop
            )
        else:
            # Legacy path: hardcoded architect/sapper/auditor wiring.
            # routing decisions are already wired into llm via set_routing_decisions().
            # Memory context is prepended here; adversarial_loop_gh200.run_debate()
            # also does its own retrieval internally for the legacy standalone path,
            # but when called from project_runner we pre-inject it to avoid a second
            # DB round-trip and to keep both paths consistent.
            if memory_context:
                full_task = f"{full_task}\n\n--- MEMORY CONTEXT ---\n{memory_context}\n--- END MEMORY ---"
            sitrep = await run_debate(
                task=full_task,
                llm=llm,
                addr_sapper_in=addr_sapper_in,
                addr_auditor_in=addr_auditor_in,
                max_rounds=max_rounds,
                round_timeout=round_timeout,
                pass_thresh=pass_thresh,
                logger=logger,
                agents_dir=_agents_dir,
                executor=executor,
                workspace=workspace,
                project_id=project_id,
                language=language,
            )

        # Record result
        tr = TaskResult(
            task_name=task_desc[:80],
            task_index=i,
            verdict=sitrep.final_verdict,
            score=sitrep.final_score,
            rounds=sitrep.rounds_taken,
            total_ms=sitrep.total_ms,
            artifact=sitrep.approved_artifact[:500],
        )

        if sitrep.final_verdict == "PASS":
            tasks_passed += 1

            # Write Sapper's code to workspace (formation path doesn't do this internally)
            if workspace and sitrep.approved_artifact:
                try:
                    exec_files = {}
                    if parse_sapper_verdict is not None:
                        parsed = parse_sapper_verdict(sitrep.approved_artifact)
                        exec_files = parsed.get("files", {})
                        if not exec_files and parsed.get("artifact"):
                            ext = {"python": ".py", "node": ".js", "go": ".go", "rust": ".rs"}.get(language, ".py")
                            exec_files = {f"solution{ext}": parsed["artifact"]}
                    else:
                        # Fallback: write raw artifact as single file
                        ext = {"python": ".py", "node": ".js", "go": ".go", "rust": ".rs"}.get(language, ".py")
                        exec_files = {f"task_{i}{ext}": sitrep.approved_artifact}
                    if exec_files:
                        workspace.write_files(project_id, exec_files, round_n=sitrep.rounds_taken)
                        print(f"  Files written: {list(exec_files.keys())}")
                except Exception as exc:
                    print(f"  File write warning: {exc}")

            # Git commit (blocking subprocess — offload to thread)
            if workspace:
                commit_hash = await asyncio.to_thread(
                    workspace.commit,
                    project_id,
                    f"Task {i}: {task_desc[:50]}",
                    sitrep.rounds_taken,
                    f"task-{i}",
                )
                if commit_hash:
                    tr.commit_hash = commit_hash
                    print(f"  Git: {commit_hash}")
                workspace.update_task_progress(
                    project_id, tasks_completed=tasks_passed,
                    current_task=task_desc[:50], passes=1,
                )

            # Code map: rebuild from all committed files so next task has
            # an up-to-date structural view of the growing codebase.
            if project_code_map is not None and workspace:
                try:
                    all_files: dict[str, str] = {}
                    for rel_path in workspace.list_files(project_id):
                        content = workspace.read_file(project_id, rel_path)
                        if content is not None:
                            all_files[rel_path] = content
                    if all_files:
                        project_code_map = build_code_map(all_files, language=language)
                        code_map_brief = project_code_map.to_brief(max_chars=2000)
                        print(f"  Code map: {len(project_code_map.files)} files indexed")
                except Exception as exc:
                    print(f"  Code map: update failed ({exc})")
        else:
            tasks_failed += 1

        task_results.append(tr)
        print(f"  Result: {tr.verdict} (score={tr.score:.2f}, {tr.rounds} rounds, {tr.total_ms:.0f}ms)")

        # ── Track 3: Post-task integration ─────────────────────────────────
        # MetaEval: record mission for quality trending + loop detection
        if meta_eval is not None:
            meta_eval.record_mission(
                mission_id=safe_id,
                passed=(sitrep.final_verdict == "PASS"),
                score=sitrep.final_score,
                rounds=sitrep.rounds_taken,
                artifact_preview=sitrep.approved_artifact[:500] if sitrep.approved_artifact else "",
                target_type=language,
                formation=formation_name,
            )
            # Check for auto-OPRO trigger
            if meta_eval.should_trigger_evolution():
                try:
                    from self_improve.store import PromptStore
                    from self_improve.trajectory import TrajectoryAnalyser
                    from self_improve.prompt_gen import PromptGenerator
                    from self_improve.degenerate import DegenerateDetector
                    from self_improve.staging import StagingRunner
                    from self_improve.rollback import RollbackMonitor
                    from self_improve.controller import EvolutionController

                    _db_url = os.environ.get(
                        "HEKATON_DB_URL",
                        "postgresql://hekaton@localhost:5470/hekaton",
                    )
                    _gemini_key = os.environ.get("GEMINI_API_KEY", "")
                    _store = PromptStore(database_url=_db_url)
                    _analyser = TrajectoryAnalyser(database_url=_db_url)
                    _generator = PromptGenerator(
                        api_base="https://generativelanguage.googleapis.com/v1beta/openai",
                        api_key=_gemini_key,
                        model="gemini-2.5-flash",
                    )
                    _detector = DegenerateDetector()
                    _staging = StagingRunner()
                    _rollback = RollbackMonitor(store=_store)
                    _evolution = EvolutionController(
                        store=_store,
                        analyser=_analyser,
                        generator=_generator,
                        detector=_detector,
                        staging=_staging,
                        rollback=_rollback,
                    )
                    # EvolutionController.evolve_all() is synchronous — run in
                    # a thread pool to avoid blocking the asyncio event loop.
                    _evo_results = await asyncio.to_thread(_evolution.evolve_all)
                    meta_eval.mark_evolution_triggered()
                    for _r in _evo_results:
                        print(f"  META-EVAL: OPRO evolution — {_r.summary()}")
                except Exception as e:
                    print(f"  META-EVAL: OPRO evolution failed — {e}")
                    meta_eval.mark_evolution_triggered()  # Don't retry immediately

        # DependencyExtractor: parse imports from written files
        if dep_extractor is not None and sitrep.final_verdict == "PASS" and workspace:
            try:
                written_files = {}
                for fpath in workspace.list_files(project_id):
                    content = workspace.read_file(project_id, fpath)
                    if content:
                        written_files[fpath] = content
                if written_files:
                    deps = dep_extractor.extract_from_files(project_id, written_files, language=language)
                    if deps:
                        print(f"  Dependencies: {len(deps)} edges extracted")
            except Exception as exc:
                print(f"  DependencyExtractor: {exc}")

        # ProjectStore: record decision from Auditor verdict
        if project_store is not None:
            try:
                decision_text = f"Task {i}: {task_desc[:60]} -> {sitrep.final_verdict}"
                rationale = None
                if sitrep.final_verdict == "PASS":
                    rationale = f"Auditor approved (score={sitrep.final_score:.2f}, {sitrep.rounds_taken} rounds)"
                else:
                    rationale = f"Auditor rejected after {sitrep.rounds_taken} rounds (score={sitrep.final_score:.2f})"
                project_store.write_decision(
                    project_id=project_id,
                    mission_id=safe_id,
                    decision_type="verdict",
                    persona="auditor",
                    decision=decision_text,
                    rationale=rationale,
                    round_number=sitrep.rounds_taken,
                )
            except Exception as exc:
                print(f"  ProjectStore decision: {exc}")

        # Memory: write episodic entry then check for consolidation
        try:
            from memory.store import MemoryStore
            from memory.embedding import EmbeddingEngine
            from memory.episode_writer import EpisodeWriter
            from memory.consolidator import SemanticConsolidator

            _mem_db_url = os.environ.get(
                "HEKATON_DB_URL",
                "postgresql://hekaton@localhost:5470/hekaton",
            )
            _mem_store = MemoryStore(database_url=_mem_db_url)
            _embed_engine = EmbeddingEngine()
            _ep_writer = EpisodeWriter(store=_mem_store, embedding_engine=_embed_engine)

            # Collect raw debate events from the sitrep if available
            _debate_events = getattr(sitrep, "events", None) or []
            _episode_id = _ep_writer.write_mission_episode(
                mission_id=safe_id,
                task=task_desc,
                target_name=project_id,
                target_type=language,
                final_verdict=sitrep.final_verdict,
                final_score=sitrep.final_score,
                rounds_taken=sitrep.rounds_taken,
                debate_events=_debate_events,
            )
            if _episode_id != -1:
                print(f"  MEMORY: Episode {_episode_id} written ({sitrep.final_verdict})")

                # Consolidation check: runs in thread pool (sync, numpy-heavy)
                _consolidator = SemanticConsolidator(
                    store=_mem_store, embedding_engine=_embed_engine
                )
                _should_consolidate = await asyncio.to_thread(
                    _consolidator.consolidate_check, language
                )
                if _should_consolidate:
                    _pattern_ids = await asyncio.to_thread(_consolidator.consolidate, language)
                    if _pattern_ids:
                        print(f"  MEMORY: Consolidated {len(_pattern_ids)} semantic patterns from episodes")
        except Exception as e:
            print(f"  MEMORY: Episode write / consolidation failed — {e}")

        # Continuous learning: extract error->fix patterns from debate events
        try:
            from formations.learn import post_task_learn as _post_task_learn
            _learn_events = getattr(sitrep, "events", None) or []
            _learn_summary = await _post_task_learn(
                events=_learn_events,
                task=task_desc,
                language=language,
                mission_id=safe_id,
            )
            if _learn_summary["patterns_found"] > 0:
                print(f"  LEARN: {_learn_summary['patterns_found']} pattern(s) extracted, "
                      f"{_learn_summary['knowledge_gaps']} gap(s) ({_learn_summary['gaps_used']} used)")
        except Exception as e:
            logging.getLogger(__name__).debug("Post-task learning failed: %s", e)

        # Record estimated token usage to cost tracker
        if cost_tracker is not None:
            for persona, decision in routing_decisions.items():
                # Each debate round generates approximately one persona call;
                # multiply conservative per-call estimates by rounds taken.
                rounds_taken = max(sitrep.rounds_taken, 1)
                cost_tracker.record(
                    persona=persona,
                    provider=decision.provider,
                    model_id=decision.model_id,
                    prompt_tokens=_ESTIMATE_PROMPT_TOKENS * rounds_taken,
                    completion_tokens=_ESTIMATE_COMPLETION_TOKENS * rounds_taken,
                    mission_id=safe_id,
                )

        print()

    # ── Step 3: Final integration test ────────────────────────────────────
    _integration_test_passed: Optional[bool] = None
    _integration_test_output: str = ""

    if executor and workspace and tasks_passed > 0:
        print("--- INTEGRATION TEST ---")
        print(f"  Command: {integration_test_cmd}")
        int_result = await executor.execute_existing(
            project_id=project_id,
            command=integration_test_cmd,
            language=language,
            env=_EXECUTOR_DEFAULT_ENV,
        )
        _integration_test_passed = int_result.exit_code == 0
        _integration_test_output = (int_result.stdout or "") + (int_result.stderr or "")
        print(f"  Exit code: {int_result.exit_code} ({'PASS' if _integration_test_passed else 'FAIL'})")
        print(f"  Tests: {int_result.test_summary or 'no test output'}")
        if int_result.stdout:
            for line in int_result.stdout.strip().splitlines()[-10:]:
                print(f"    {line}")
        print()

    # ── Step 4: Compile results ───────────────────────────────────────────
    total_ms = (time.perf_counter() - t0) * 1000
    files = workspace.list_files(project_id) if workspace else []
    commits = [tr.commit_hash for tr in task_results if tr.commit_hash]

    await llm.close()
    logger.close()

    result = ProjectResult(
        project_id=project_id,
        goal=goal,
        language=language,
        task_count=len(tasks),
        tasks_passed=tasks_passed,
        tasks_failed=tasks_failed,
        task_results=task_results,
        total_ms=total_ms,
        workspace_path=str(workspace.root / project_id) if workspace else "",
        files_created=files,
        git_commits=commits,
        integration_test_passed=_integration_test_passed,
        integration_test_output=_integration_test_output,
    )

    # Print summary
    print("=" * 70)
    print(f"  PROJECT BUILD COMPLETE")
    print("=" * 70)
    print(f"  Goal: {goal[:60]}")
    print(f"  Tasks: {tasks_passed}/{len(tasks)} passed, {tasks_failed} failed")
    print(f"  Files: {len(files)}")
    print(f"  Commits: {len(commits)}")
    print(f"  Time: {total_ms/1000:.1f}s")
    if workspace:
        print(f"  Workspace: {workspace.root / project_id}")
    print(f"  Result: {'SUCCESS' if result.success else 'PARTIAL' if tasks_passed > 0 else 'FAILED'}")
    print("=" * 70)

    # ── Cost summary ──────────────────────────────────────────────────────
    if cost_tracker is not None:
        summary = cost_tracker.session_summary()
        print()
        print("  ROUTING COST SUMMARY")
        print(f"  Total calls:    {summary['total_calls']}")
        print(f"  Local calls:    {summary['local_calls']}")
        print(f"  API calls:      {summary['api_calls']}")
        print(f"  Actual cost:    ${summary['total_cost']:.4f}")
        print(f"  Baseline (API): ${summary['api_baseline_cost']:.4f}")
        print(f"  Savings:        {summary['savings_pct']:.1f}%")
        print(f"  Prompt tokens:  {summary['total_prompt_tokens']:,}")
        print(f"  Compl. tokens:  {summary['total_completion_tokens']:,}")
        print("=" * 70)

    # ── Track 3: Post-project integration ─────────────────────────────────
    # Update project stats
    if project_store is not None:
        try:
            project_store.update_project_stats(
                project_id, task_count=len(tasks),
                pass_count=tasks_passed, total_rounds=sum(tr.rounds for tr in task_results),
            )
        except Exception as exc:
            print(f"  ProjectStore stats: {exc}")

    # Athenaeum: ingest project knowledge for future retrieval
    if athenaeum_bridge is not None and tasks_passed > 0:
        try:
            await athenaeum_bridge.ingest_findings(
                mission_id=project_id,
                task=goal[:100],
                verdict="PASS" if result.success else "PARTIAL",
                score=sum(tr.score for tr in task_results) / max(len(task_results), 1),
                findings=[tr.task_name for tr in task_results if tr.verdict == "PASS"],
                artifact="\n".join(f"- {f}" for f in result.files_created[:20]),
            )
            print(f"  Athenaeum: project knowledge ingested")
        except Exception as exc:
            print(f"  Athenaeum ingest: {exc}")

    # MetaEval: print session progress
    if meta_eval is not None:
        progress = meta_eval.get_session_progress()
        print(f"\n  META-EVAL: {progress['missions']} missions, "
              f"PASS rate {progress['pass_rate']:.0%}, "
              f"status={progress['status']}, direction={progress['direction']}")
        if progress['is_looping']:
            print(f"  ⚠ LOOP DETECTED: {progress['loop_detail']}")

    # Save result JSON
    result_path = _output_dir / "project_result.json"
    result_path.write_text(json.dumps({
        "project_id": result.project_id,
        "goal": result.goal,
        "language": result.language,
        "task_count": result.task_count,
        "tasks_passed": result.tasks_passed,
        "tasks_failed": result.tasks_failed,
        "total_ms": round(result.total_ms, 1),
        "success": result.success,
        "files": result.files_created,
        "commits": result.git_commits,
        "tasks": [
            {
                "name": tr.task_name,
                "verdict": tr.verdict,
                "score": tr.score,
                "rounds": tr.rounds,
                "commit": tr.commit_hash,
            }
            for tr in result.task_results
        ],
        "integration_test_passed": result.integration_test_passed,
        "integration_test_output": result.integration_test_output[-2000:] if result.integration_test_output else "",
    }, indent=2))
    print(f"  Results: {result_path}")

    # Workspace cleanup — delete ephemeral project dir to free LPDDR5X memory
    if workspace and project_id:
        try:
            workspace.delete_project(project_id)
        except Exception:
            logging.getLogger(__name__).debug("Workspace cleanup failed for %s", project_id, exc_info=True)

    return result


# ── Spec-driven multi-phase orchestration ─────────────────────────────────────

def _load_spec_file(path: str):
    """Load a project spec from a YAML file or a War Room text file.

    YAML format (preferred — matches config/example-spec.yaml):
        mission: "Build a Flask REST API"
        language: python
        phases:
          - number: 1
            name: "Core scaffold"
            description: "Flask app, health endpoint, project structure"
            formation: precision-strike
            tasks:
              - "Create Flask app factory with /health endpoint"
              - "Add requirements.txt and Dockerfile"
          - number: 2
            name: "Authentication"
            ...

    Text format (War Room Command model output — MISSION: / PHASE N: blocks):
        Any text containing MISSION: and PHASE N: markers is passed through
        spec_parser.parse_command_output().

    Returns a ProjectSpec instance.
    """
    from spec_parser import ProjectSpec, Phase, parse_command_output

    raw = Path(path).read_text()

    # Try YAML first (canonical file format).
    if path.endswith(".yaml") or path.endswith(".yml"):
        import yaml
        data = yaml.safe_load(raw)

        # Build ProjectSpec from the dict.
        mission = data.get("mission", "")
        language = data.get("language", "python")
        phases_raw = data.get("phases", [])
        phases = []
        for i, p in enumerate(phases_raw, start=1):
            phases.append(Phase(
                number=p.get("number", i),
                name=p.get("name", f"Phase {i}"),
                description=p.get("description", ""),
                formation=p.get("formation", "precision-strike"),
                tasks=p.get("tasks", []),
            ))
        spec = ProjectSpec(mission=mission, language=language, phases=phases, raw_output=raw)
        return spec

    # Otherwise assume War Room Command model text output.
    return parse_command_output(raw)


async def run_spec(
    spec_path: str,
    vllm_host: str = "localhost",
    trust_level: int = 1,
    max_cost_usd: float = 2.00,
    max_runtime_minutes: float = 180.0,
    max_total_rounds: int = 200,
) -> int:
    """Load a project spec and execute it through the command layer.

    This is the entry point for --spec mode. It:
      1. Loads and parses the spec file (YAML or text).
      2. Creates a PhaseOrchestrator with the given budget/trust settings.
      3. Calls orchestrator.run() — executes all phases sequentially, passing
         cross-phase context (WorkspaceManager state) from phase N to N+1.
      4. Prints the orchestration summary and returns an exit code (0 = success).

    Args:
        spec_path:            Path to the spec file (YAML or text).
        vllm_host:            vLLM server hostname.
        trust_level:          Initial autonomy level (0=Manual, 1=Guided, …, 4=Autonomous).
        max_cost_usd:         Budget cap in USD.
        max_runtime_minutes:  Wall-clock cap in minutes.
        max_total_rounds:     Aggregate debate-round cap across all phases.

    Returns:
        0 if all phases completed successfully, 1 otherwise.
    """
    from spec_parser import ProjectSpec
    from phase_orchestrator import PhaseOrchestrator, BudgetState, TrustLevel

    print("=" * 70)
    print("  COMMAND LAYER: LOADING SPEC")
    print("=" * 70)
    print(f"  Spec: {spec_path}")

    try:
        spec: ProjectSpec = _load_spec_file(spec_path)
    except Exception as exc:
        print(f"  ERROR: failed to load spec — {exc}")
        return 1

    if not spec.mission:
        print("  ERROR: spec has no MISSION defined")
        return 1

    if not spec.phases:
        print("  ERROR: spec has no phases")
        return 1

    print(f"  Mission: {spec.mission}")
    print(f"  Language: {spec.language}")
    print(f"  Phases: {len(spec.phases)}")
    print(f"  Total tasks: {spec.total_tasks}")
    print(f"  Trust: A{trust_level} ({TrustLevel.name(trust_level)})")
    print()

    budget = BudgetState(
        max_cost_usd=max_cost_usd,
        max_runtime_minutes=max_runtime_minutes,
        max_total_rounds=max_total_rounds,
    )

    orchestrator = PhaseOrchestrator(
        spec=spec,
        vllm_host=vllm_host,
        trust_level=trust_level,
        budget=budget,
    )

    orch_result = await orchestrator.run()

    # Persist final state alongside the spec for cross-session continuity.
    state_path = Path(spec_path).with_suffix(".state.json")
    try:
        orchestrator.save_state(str(state_path))
        print(f"  State saved: {state_path}")
    except Exception as exc:
        print(f"  State save warning: {exc}")

    return 0 if orch_result.success else 1


# ── CLI ───────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="War Room Project Builder — multi-task application construction",
    )

    # ── Mode selection: --goal (single-phase) XOR --spec (multi-phase) ──────
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--goal", "-g",
        help="High-level project description for the Architect to decompose (single-phase mode)",
    )
    mode.add_argument("--spec", "-s",
        metavar="SPEC_FILE",
        help=(
            "Path to a project spec file (YAML or War Room text format). "
            "Activates multi-phase orchestration via the Command layer. "
            "Mutually exclusive with --goal."
        ),
    )

    # ── Shared options ────────────────────────────────────────────────────────
    p.add_argument("--vllm-host",
        default=os.environ.get("HEKATON_VLLM_HOST", "localhost"),
        help="vLLM host (default: localhost)",
    )
    p.add_argument("--language", "-l", default="python",
        choices=["python", "node", "go", "rust", "bash"],
        help="Primary language for --goal mode (default: python); ignored when --spec is used",
    )
    p.add_argument("--project-id",
        help="Project workspace ID (auto-generated if not provided; --goal mode only)",
    )
    p.add_argument("--output-dir",
        help="Output directory for logs and results (--goal mode only)",
    )
    p.add_argument("--max-rounds", type=int, default=_DEFAULT_MAX_ROUNDS,
        help=f"Max debate rounds per task (default: {_DEFAULT_MAX_ROUNDS})",
    )
    p.add_argument("--timeout", type=int, default=_DEFAULT_ROUND_TIMEOUT,
        help=f"Per-round timeout in seconds (default: {_DEFAULT_ROUND_TIMEOUT})",
    )
    p.add_argument("--agents-dir",
        help="Override agents directory path",
    )
    p.add_argument("--no-router", action="store_true",
        help="Disable hybrid router (all personas route local, no cost tracking)",
    )

    # ── --spec mode options ───────────────────────────────────────────────────
    p.add_argument("--trust-level", type=int, default=1,
        choices=[0, 1, 2, 3, 4],
        help=(
            "Command layer autonomy level for --spec mode: "
            "0=Manual, 1=Guided (default), 2=Supervised, 3=Trusted, 4=Autonomous"
        ),
    )
    p.add_argument("--max-cost", type=float, default=2.00,
        metavar="USD",
        help="Budget cap in USD for --spec mode (default: 2.00)",
    )
    p.add_argument("--max-runtime", type=float, default=180.0,
        metavar="MINUTES",
        help="Wall-clock cap in minutes for --spec mode (default: 180)",
    )
    p.add_argument("--max-total-rounds", type=int, default=200,
        help="Aggregate debate-round cap across all phases for --spec mode (default: 200)",
    )

    return p.parse_args()


if __name__ == "__main__":
    args = parse_args()

    if args.spec:
        # ── Multi-phase spec-driven mode ─────────────────────────────────────
        exit_code = asyncio.run(run_spec(
            spec_path=args.spec,
            vllm_host=args.vllm_host,
            trust_level=args.trust_level,
            max_cost_usd=args.max_cost,
            max_runtime_minutes=args.max_runtime,
            max_total_rounds=args.max_total_rounds,
        ))
        sys.exit(exit_code)

    else:
        # ── Single-goal mode (original behaviour, unchanged) ─────────────────
        result = asyncio.run(run_project(
            goal=args.goal,
            vllm_host=args.vllm_host,
            language=args.language,
            project_id=args.project_id,
            output_dir=args.output_dir,
            max_rounds=args.max_rounds,
            round_timeout=args.timeout,
            agents_dir=args.agents_dir,
            use_router=not args.no_router,
        ))
        sys.exit(0 if result.success else 1)
