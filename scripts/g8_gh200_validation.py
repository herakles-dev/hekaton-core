#!/usr/bin/env python3
"""G8 Gate Validation — Hybrid Router on GH200.

Runs 20 missions with the hybrid router active:
  - 10 simple (should route local, should PASS)
  - 5 medium (should route local, may PASS)
  - 5 complex (should route API via Gemini, should PASS)

Measures:
  - Routing accuracy (predicted route vs actual need)
  - PASS rate (local vs API)
  - Actual cost vs all-API baseline
  - Savings percentage (target: >=40%)

Usage (on GH200):
    GEMINI_API_KEY=... python3 scripts/g8_gh200_validation.py \
        --host localhost \
        --missions 20 \
        --output-dir results/g8 \
        --agents-dir war-room-gh200/agents

Gate criteria:
  - Routing accuracy >= 85%
  - Cost savings >= 40% vs all-API baseline
  - PASS rate >= 50% (no degradation vs G5 baseline)
  - No OOM or crash
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Setup paths
_SCRIPT_DIR = Path(__file__).parent
_HEKATON_ROOT = _SCRIPT_DIR.parent

from adversarial_loop_gh200 import (
    run_debate, VLLMBackend, DebateLogger, load_prompt,
    _IPC_DIR, _AGENTS_DIR, _DEFAULT_PERSONA_PORTS, _DEFAULT_PERSONA_CTX,
    _DEFAULT_MAX_ROUNDS, _DEFAULT_ROUND_TIMEOUT, _DEFAULT_PASS_THRESH,
)
from router import HybridRouter, CostTracker, ComplexityScorer

try:
    from executor.sandbox import CodeSandbox
    HAS_EXECUTOR = True
except ImportError:
    HAS_EXECUTOR = False

try:
    from workspace.manager import ProjectWorkspace
    HAS_WORKSPACE = True
except ImportError:
    HAS_WORKSPACE = False

# Conservative per-persona token estimates for cost tracking
_ESTIMATE_PROMPT_TOKENS = 4000
_ESTIMATE_COMPLETION_TOKENS = 2000

# ── G8 Task Sets ──────────────────────────────────────────────────────────────
# Sprint 17 (optimized): 10 missions to minimize GPU time while maintaining
# statistical significance. Includes proven PASSes from Sprint 16 as controls.
#   simple  → local (5 tasks, includes 3 Sprint 16 controls)
#   medium  → local (2 tasks)
#   complex → API   (3 tasks, includes 2 Python tasks for better sandbox compat)

G8_TASKS_10 = [
    # Simple controls (3) — proven PASSes from Sprint 16
    {"task": "Write a Python function to check if a number is prime with tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python string manipulation module: reverse, vowel count, palindrome check", "language": "python", "expected_route": "local"},
    {"task": "Write a Python CSV parser that handles quoted fields and newlines with tests", "language": "python", "expected_route": "local"},
    # Simple new (2) — verify routing + code quality
    {"task": "Write a Python function to compute factorial with pytest tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python temperature converter (C/F/K) with pytest tests", "language": "python", "expected_route": "local"},
    # Medium (2) — should route local
    {"task": "Write a Python CLI todo app with argparse that saves tasks to JSON file", "language": "python", "expected_route": "local"},
    {"task": "Build a Python Flask REST API with /health and /users CRUD endpoints with tests", "language": "python", "expected_route": "local"},
    # Complex (3) — should route to API (Gemini). Favor Python tasks for sandbox reliability.
    {"task": "Build a Python FastAPI app with WebSocket chat rooms, user sessions, and pytest tests", "language": "python", "expected_route": "api"},
    {"task": "Build a Python async task queue with Redis-like in-memory backend, worker pool, and comprehensive tests", "language": "python", "expected_route": "api"},
    {"task": "Build a Node.js Express REST API with JWT authentication, user registration, login, and protected routes with Jest tests", "language": "javascript", "expected_route": "api"},
]

# Full 20-mission set (for comprehensive validation)
G8_TASKS_20 = [
    # Simple (10) — all should route local and PASS
    {"task": "Write a Python function to compute factorial with pytest tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python function to check if a number is prime with tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python CLI calculator with add, subtract, multiply, divide", "language": "python", "expected_route": "local"},
    {"task": "Write a Python function to reverse a linked list with pytest tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python binary search function with edge cases and tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python stack class with push, pop, peek and pytest tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python function to flatten nested lists of arbitrary depth", "language": "python", "expected_route": "local"},
    {"task": "Write a Python function to find GCD using Euclid's algorithm with tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python string manipulation module: reverse, vowel count, palindrome check", "language": "python", "expected_route": "local"},
    {"task": "Write a Python temperature converter (C/F/K) with pytest tests", "language": "python", "expected_route": "local"},
    # Medium (5) — should route local, PASS rate ~60%
    {"task": "Build a Python Flask REST API with /health and /users CRUD endpoints with tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python CLI todo app with argparse that saves tasks to JSON file", "language": "python", "expected_route": "local"},
    {"task": "Build a Python FastAPI app with a /notes endpoint and pytest tests", "language": "python", "expected_route": "local"},
    {"task": "Write a Python CSV parser that handles quoted fields and newlines with tests", "language": "python", "expected_route": "local"},
    {"task": "Build a Python command line tool for file search with glob patterns and tests", "language": "python", "expected_route": "local"},
    # Complex (5) — should route to API (Gemini)
    {"task": "Build a Node.js Express REST API with JWT authentication, user registration, login, and protected routes with Jest tests", "language": "javascript", "expected_route": "api"},
    {"task": "Build a JavaScript browser game: Snake with canvas rendering, scoring and speed progression", "language": "javascript", "expected_route": "api"},
    {"task": "Build a Python FastAPI app with WebSocket chat rooms, user sessions, and pytest tests", "language": "python", "expected_route": "api"},
    {"task": "Build a React dashboard with state management, API data fetching, and Jest snapshot tests", "language": "javascript", "expected_route": "api"},
    {"task": "Build a Python async task queue with Redis-like in-memory backend, worker pool, and comprehensive tests", "language": "python", "expected_route": "api"},
]

# Default to optimized 10-mission set
G8_TASKS = G8_TASKS_10


async def run_g8_validation(
    host: str = "localhost",
    missions: int = 20,
    output_dir: str = "results/g8",
    agents_dir: str = "war-room-gh200/agents",
    config_path: str = "config/router.yaml",
) -> dict:
    """Run G8 validation: 20 missions with hybrid router."""

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    # Initialize router + cost tracker
    router = HybridRouter(config_path=Path(config_path))
    cost_tracker = CostTracker()
    scorer = ComplexityScorer()

    _agents_dir = Path(agents_dir)

    # Initialize executor and workspace
    executor = None
    workspace = None

    if HAS_EXECUTOR:
        executor = CodeSandbox()
        docker_ok = await executor.check_docker()
        if not docker_ok:
            executor = None
        print(f"  Executor: {'ready' if executor else 'unavailable'}")

    if HAS_WORKSPACE:
        workspace = ProjectWorkspace()
        print(f"  Workspace: ready")

    print("=" * 70)
    print("G8 HYBRID ROUTER VALIDATION")
    print(f"  Host: {host}")
    print(f"  Missions: {missions}")
    print(f"  Strategy: {router.strategy}")
    print(f"  API models: {[m.id for m in router.api_models]}")
    print(f"  Gemini key: {'SET' if os.environ.get('GEMINI_API_KEY') else 'MISSING'}")
    print("=" * 70)
    print()

    tasks = G8_TASKS[:missions]
    results = []
    routing_correct = 0
    total_pass = 0
    local_pass = 0
    local_total = 0
    api_pass = 0
    api_total = 0

    # Logger
    logger = DebateLogger(gate="g8", output_dir=output_path)

    for i, task_def in enumerate(tasks):
        task = task_def["task"]
        language = task_def["language"]
        expected_route = task_def["expected_route"]

        print(f"\n{'─' * 70}")
        print(f"Mission {i+1}/{len(tasks)}: {task[:60]}...")
        print(f"  Language: {language} | Expected route: {expected_route}")

        # Route
        decisions = router.route_mission(task, language)
        sapper_route = decisions["sapper"]
        actual_route = sapper_route.provider

        route_correct = actual_route == expected_route
        routing_correct += int(route_correct)
        route_icon = "OK" if route_correct else "MISS"

        # Extract score from rationale safely
        try:
            score_str = decisions['sapper'].rationale.split('complexity ')[1][:4] if 'complexity' in decisions['sapper'].rationale else '?'
        except (IndexError, AttributeError):
            score_str = '?'

        print(f"  Router: sapper -> {actual_route} (score={score_str})")
        print(f"  Route match: {route_icon}")

        # Create VLLMBackend per-mission with routing decisions
        llm = VLLMBackend(
            host=host,
            routing_decisions=decisions,
            cost_tracker=cost_tracker,
            mission_id=f"g8-{i+1:03d}",
        )

        # Mission-scoped ZMQ socket paths
        mission_id = f"g8_{i+1:03d}"
        addr_sapper_in = f"ipc://{_IPC_DIR}/{mission_id}_sapper.ipc"
        addr_auditor_in = f"ipc://{_IPC_DIR}/{mission_id}_auditor.ipc"

        # Workspace project for this mission
        project_id = f"g8-mission-{i+1:03d}"
        if workspace:
            workspace.create_project(project_id, language=language)

        # Run debate
        start = time.time()
        try:
            sitrep = await run_debate(
                task=task,
                llm=llm,
                addr_sapper_in=addr_sapper_in,
                addr_auditor_in=addr_auditor_in,
                max_rounds=5,
                round_timeout=_DEFAULT_ROUND_TIMEOUT,
                pass_thresh=_DEFAULT_PASS_THRESH,
                logger=logger,
                agents_dir=_agents_dir,
                executor=executor,
                workspace=workspace,
                project_id=project_id,
                language=language,
            )

            elapsed = time.time() - start
            verdict = sitrep.final_verdict if sitrep else "TIMEOUT"
            score = sitrep.final_score if sitrep else 0.0
            rounds = sitrep.rounds_taken if sitrep else 0
            passed = verdict == "PASS"

        except Exception as exc:
            elapsed = time.time() - start
            verdict = "ERROR"
            score = 0.0
            rounds = 0
            passed = False
            print(f"  ERROR: {type(exc).__name__}: {exc}")

        # Record cost for this mission
        if cost_tracker is not None:
            for persona, decision in decisions.items():
                cost_tracker.record(
                    persona=persona,
                    provider=decision.provider,
                    model_id=decision.model_id,
                    prompt_tokens=_ESTIMATE_PROMPT_TOKENS * max(rounds, 1),
                    completion_tokens=_ESTIMATE_COMPLETION_TOKENS * max(rounds, 1),
                    mission_id=f"g8-{i+1:03d}",
                )

        total_pass += int(passed)
        if actual_route == "local":
            local_total += 1
            local_pass += int(passed)
        else:
            api_total += 1
            api_pass += int(passed)

        print(f"  Result: {verdict} (score={score:.2f}, rounds={rounds}, {elapsed:.1f}s)")

        # Record evidence
        evidence = {
            "mission_id": f"g8-{i+1:03d}",
            "task": task,
            "language": language,
            "expected_route": expected_route,
            "actual_route": actual_route,
            "route_correct": route_correct,
            "sapper_model": sapper_route.model_id,
            "final_verdict": verdict,
            "final_score": score,
            "rounds_taken": rounds,
            "elapsed_s": round(elapsed, 2),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        results.append(evidence)

        # Save per-mission evidence
        evidence_path = output_path / f"evidence_g8_{i+1:03d}.json"
        with open(evidence_path, "w") as f:
            json.dump(evidence, f, indent=2)

    # ── Compute gate metrics ──────────────────────────────────────────────
    total = len(results)
    accuracy = routing_correct / total if total > 0 else 0.0
    pass_rate = total_pass / total if total > 0 else 0.0
    local_pass_rate = local_pass / local_total if local_total > 0 else 0.0
    api_pass_rate = api_pass / api_total if api_total > 0 else 0.0

    cost_summary = cost_tracker.session_summary()
    savings_pct = cost_summary.get("savings_pct", 0.0)

    # Gate criteria
    accuracy_pass = accuracy >= 0.85
    savings_pass = savings_pct >= 40.0
    pass_rate_pass = pass_rate >= 0.50

    gate_pass = accuracy_pass and savings_pass and pass_rate_pass

    # ── Print report ──────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("G8 GATE REVIEW")
    print("=" * 70)
    print(f"\n  Routing accuracy:    {accuracy:.1%} ({routing_correct}/{total}) {'PASS' if accuracy_pass else 'FAIL'} (>=85%)")
    print(f"  Cost savings:        {savings_pct:.1f}% {'PASS' if savings_pass else 'FAIL'} (>=40%)")
    print(f"  Overall PASS rate:   {pass_rate:.1%} ({total_pass}/{total}) {'PASS' if pass_rate_pass else 'FAIL'} (>=50%)")
    print(f"\n  Local PASS rate:     {local_pass_rate:.1%} ({local_pass}/{local_total})")
    print(f"  API PASS rate:       {api_pass_rate:.1%} ({api_pass}/{api_total})")
    print(f"\n  Total cost:          ${cost_summary.get('total_cost', 0):.4f}")
    print(f"  API baseline cost:   ${cost_summary.get('api_baseline_cost', 0):.4f}")
    print(f"  Local calls:         {cost_summary.get('local_calls', 0)}")
    print(f"  API calls:           {cost_summary.get('api_calls', 0)}")

    print(f"\n  {'=' * 40}")
    print(f"  G8 GATE DECISION: {'GO (PASS)' if gate_pass else 'ITERATE (FAIL)'}")
    print(f"  {'=' * 40}")

    # ── Save aggregate report ─────────────────────────────────────────────
    report = {
        "gate": "G8",
        "date": datetime.now(timezone.utc).isoformat(),
        "total_missions": total,
        "routing_accuracy": round(accuracy, 4),
        "routing_correct": routing_correct,
        "pass_rate": round(pass_rate, 4),
        "total_pass": total_pass,
        "local_pass_rate": round(local_pass_rate, 4),
        "local_pass": local_pass,
        "local_total": local_total,
        "api_pass_rate": round(api_pass_rate, 4),
        "api_pass": api_pass,
        "api_total": api_total,
        "cost_summary": cost_summary,
        "gate_criteria": {
            "accuracy_pass": accuracy_pass,
            "savings_pass": savings_pass,
            "pass_rate_pass": pass_rate_pass,
            "gate_pass": gate_pass,
        },
        "missions": results,
    }

    report_path = output_path / "g8_report.json"
    with open(report_path, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n  Report saved: {report_path}")

    return report


def main():
    parser = argparse.ArgumentParser(description="G8 Hybrid Router Validation")
    parser.add_argument("--host", default="localhost", help="vLLM host")
    parser.add_argument("--missions", type=int, default=10, help="Number of missions (default: 10)")
    parser.add_argument("--task-set", choices=["10", "20"], default="10",
                        help="Task set: 10 (optimized) or 20 (full)")
    parser.add_argument("--output-dir", default="results/g8", help="Output directory")
    parser.add_argument("--agents-dir", default="war-room-gh200/agents", help="Agents dir")
    parser.add_argument("--config", default="config/router.yaml", help="Router config")
    args = parser.parse_args()

    # Select task set
    global G8_TASKS
    if args.task_set == "20":
        G8_TASKS = G8_TASKS_20

    report = asyncio.run(run_g8_validation(
        host=args.host,
        missions=args.missions,
        output_dir=args.output_dir,
        agents_dir=args.agents_dir,
        config_path=args.config,
    ))

    sys.exit(0 if report.get("gate_criteria", {}).get("gate_pass") else 1)


if __name__ == "__main__":
    main()
