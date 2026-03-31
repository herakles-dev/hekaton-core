#!/usr/bin/env python3
"""
Benchmark runner for Hekaton War Room capability testing.

Usage:
    python3 scripts/run_benchmark.py --dry-run              # List all 30 missions
    python3 scripts/run_benchmark.py --level 1              # Run Level 1 only
    python3 scripts/run_benchmark.py --level 1 --language python  # Python Level 1 only
    python3 scripts/run_benchmark.py --level 1,2,3          # Run Levels 1-3
    python3 scripts/run_benchmark.py                        # Run all 30 missions
"""
import argparse
import json
import sys
import time
import yaml
from pathlib import Path
from datetime import datetime

BENCHMARK_DIR = Path(__file__).parent.parent / "config" / "benchmarks"
RESULTS_DIR = Path(__file__).parent.parent / "results" / "benchmarks"


def load_missions(levels=None, language=None):
    """Load missions from YAML benchmark files."""
    missions = []
    for yaml_file in sorted(BENCHMARK_DIR.glob("level*.yaml")):
        with open(yaml_file) as f:
            data = yaml.safe_load(f)
        file_level = data.get("level", 0)
        if levels and file_level not in levels:
            continue
        for m in data.get("missions", []):
            if language and m.get("language") != language:
                continue
            m["_file"] = yaml_file.name
            missions.append(m)
    return missions


def run_mission(mission, vllm_host=None):
    """Run a single mission through the War Room. Returns result dict.

    When vllm_host is provided, delegates to project_runner.run_project().
    Otherwise returns a NOT_RUN placeholder (benchmark runner not yet wired
    to GH200 — wire-up is Phase 4 work during G13 prep).
    """
    if vllm_host is None:
        return {
            "id": mission["id"],
            "name": mission["name"],
            "language": mission["language"],
            "difficulty": mission["difficulty"],
            "verdict": "NOT_RUN",
            "rounds": 0,
            "duration_s": 0,
            "error": "Pass --vllm-host HOST to run against the War Room",
        }

    # Wire to the War Room project runner
    try:
        import asyncio
        import sys as _sys
        _root = str(Path(__file__).resolve().parent.parent)
        # Add paths matching conftest.py so imports resolve the same way
        for _p in [_root, _root + "/war-room-gh200", _root + "/war-room-gh200/zmq_broker",
                   _root + "/scripts/war-room-mock"]:
            if _p not in _sys.path:
                _sys.path.insert(0, _p)
        from project_runner import run_project

        # Sanitize host — strip http:// and port if user accidentally included them
        clean_host = vllm_host.replace("http://", "").replace("https://", "").split(":")[0]

        result = asyncio.run(run_project(
            goal=mission["goal"],
            vllm_host=clean_host,
            language=mission["language"],
            round_timeout=mission.get("timeout_override") or 300,
        ))
        # ProjectResult is a dataclass with: tasks_passed, tasks_failed, task_results, files_created
        verdict = "PASS" if result.tasks_failed == 0 and result.tasks_passed > 0 else "FAIL"
        total_rounds = sum(getattr(tr, "rounds", 0) for tr in result.task_results)
        return {
            "id": mission["id"],
            "name": mission["name"],
            "language": mission["language"],
            "difficulty": mission["difficulty"],
            "verdict": verdict,
            "rounds": total_rounds,
            "duration_s": 0,  # filled by caller
            "tasks_passed": result.tasks_passed,
            "tasks_failed": result.tasks_failed,
            "files_created": result.files_created,
            "integration_test_passed": result.integration_test_passed,
        }
    except Exception as exc:
        return {
            "id": mission["id"],
            "name": mission["name"],
            "language": mission["language"],
            "difficulty": mission["difficulty"],
            "verdict": "ERROR",
            "rounds": 0,
            "duration_s": 0,
            "error": str(exc),
        }


def print_dry_run(missions):
    """Print mission list in dry-run mode."""
    print(f"\n=== BENCHMARK SUITE: {len(missions)} missions ===\n")
    print(f"{'ID':<12} {'Level':<7} {'Lang':<8} {'Name'}")
    print("-" * 60)

    current_level = None
    for m in missions:
        if m["difficulty"] != current_level:
            current_level = m["difficulty"]
            level_missions = [x for x in missions if x["difficulty"] == current_level]
            # Find level name from file data
            yaml_file = BENCHMARK_DIR / m["_file"]
            with open(yaml_file) as f:
                file_data = yaml.safe_load(f)
            print(f"\n  Level {current_level}: {file_data.get('name', '')} — {file_data.get('description', '')[:80]}")
            print()
        print(f"  {m['id']:<12} L{m['difficulty']:<6} {m['language']:<8} {m['name']}")

    print(f"\nTotal: {len(missions)} missions")

    # Summary by level
    print(f"\n{'Level':<10} {'Count':<8} {'Python':<10} {'Node'}")
    print("-" * 36)
    levels = sorted(set(m["difficulty"] for m in missions))
    for level in levels:
        level_ms = [m for m in missions if m["difficulty"] == level]
        py_count = sum(1 for m in level_ms if m["language"] == "python")
        js_count = sum(1 for m in level_ms if m["language"] == "node")
        print(f"Level {level:<5} {len(level_ms):<8} {py_count:<10} {js_count}")
    print("-" * 36)
    py_total = sum(1 for m in missions if m["language"] == "python")
    js_total = sum(1 for m in missions if m["language"] == "node")
    print(f"{'TOTAL':<10} {len(missions):<8} {py_total:<10} {js_total}")


def print_summary(results):
    """Print results summary table."""
    by_level = {}
    by_lang = {}
    for r in results:
        level = r["difficulty"]
        lang = r["language"]
        by_level.setdefault(level, []).append(r)
        by_lang.setdefault(lang, []).append(r)

    print("\n=== BENCHMARK RESULTS ===\n")
    print(f"{'Level':<10} {'Total':<8} {'PASS':<8} {'FAIL':<8} {'ERROR':<8} {'Rate':<8}")
    print("-" * 50)
    total_pass = 0
    total_missions = 0
    for level in sorted(by_level):
        missions = by_level[level]
        passed = sum(1 for r in missions if r["verdict"] == "PASS")
        failed = sum(1 for r in missions if r["verdict"] == "FAIL")
        errored = sum(1 for r in missions if r["verdict"] not in ("PASS", "FAIL"))
        total = len(missions)
        total_pass += passed
        total_missions += total
        rate = f"{passed / total * 100:.0f}%" if total > 0 else "N/A"
        print(f"Level {level:<5} {total:<8} {passed:<8} {failed:<8} {errored:<8} {rate:<8}")
    print("-" * 50)
    overall_rate = f"{total_pass / total_missions * 100:.0f}%" if total_missions > 0 else "N/A"
    print(
        f"{'TOTAL':<10} {total_missions:<8} {total_pass:<8} "
        f"{total_missions - total_pass:<8} {'':8} {overall_rate:<8}"
    )

    print(f"\n{'Language':<12} {'Total':<8} {'PASS':<8} {'Rate':<8}")
    print("-" * 36)
    for lang in sorted(by_lang):
        missions = by_lang[lang]
        passed = sum(1 for r in missions if r["verdict"] == "PASS")
        total = len(missions)
        rate = f"{passed / total * 100:.0f}%" if total > 0 else "N/A"
        print(f"{lang:<12} {total:<8} {passed:<8} {rate:<8}")

    # Failures detail
    failures = [r for r in results if r["verdict"] != "PASS"]
    if failures:
        print(f"\n=== NON-PASS MISSIONS ({len(failures)}) ===\n")
        for r in failures:
            error_msg = r.get("error") or ""
            truncated = error_msg[:80] + "..." if len(error_msg) > 80 else error_msg
            print(f"  [{r['verdict']:8}] {r['id']:<12} {r['name']}")
            if truncated:
                print(f"             {truncated}")


def main():
    parser = argparse.ArgumentParser(
        description="Hekaton War Room Benchmark Runner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--level",
        type=str,
        help="Comma-separated levels (e.g., 1,2,3)",
    )
    parser.add_argument(
        "--language",
        choices=["python", "node"],
        help="Filter by language",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List missions without running",
    )
    parser.add_argument(
        "--vllm-host",
        type=str,
        default=None,
        help="vLLM hostname (e.g., localhost or gh200). Do NOT include http:// or port — ports are per-persona.",
    )
    parser.add_argument(
        "--output",
        type=str,
        help="JSON output file path (default: results/benchmarks/benchmark_TIMESTAMP.json)",
    )
    args = parser.parse_args()

    levels = None
    if args.level:
        try:
            levels = [int(x.strip()) for x in args.level.split(",")]
        except ValueError:
            print(f"Error: --level must be comma-separated integers, got: {args.level!r}")
            sys.exit(1)

    missions = load_missions(levels=levels, language=args.language)

    if not missions:
        print("No missions found matching criteria.")
        sys.exit(1)

    if args.dry_run:
        print_dry_run(missions)
        return

    if args.vllm_host is None:
        print(
            "\nNOTE: --vllm-host not provided. Missions will return NOT_RUN.\n"
            "      Pass --vllm-host HOST (e.g., localhost) to run against the War Room.\n"
            "      Use --dry-run to list missions without running.\n"
        )

    print(f"\nRunning {len(missions)} benchmark missions...")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    results = []
    for i, mission in enumerate(missions, 1):
        print(f"\n[{i}/{len(missions)}] {mission['id']}: {mission['name']} ({mission['language']})")
        start = time.time()
        result = run_mission(mission, vllm_host=args.vllm_host)
        result["duration_s"] = round(time.time() - start, 1)
        results.append(result)
        verdict = result["verdict"]
        print(f"  -> {verdict} ({result['rounds']} rounds, {result['duration_s']}s)")
        if result.get("error") and verdict not in ("NOT_RUN",):
            print(f"     Error: {result['error'][:100]}")

    print_summary(results)

    # Save results
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    output_path = args.output or str(RESULTS_DIR / f"benchmark_{timestamp}.json")
    payload = {
        "timestamp": timestamp,
        "vllm_host": args.vllm_host,
        "levels": levels,
        "language_filter": args.language,
        "missions": len(results),
        "pass_count": sum(1 for r in results if r["verdict"] == "PASS"),
        "results": results,
    }
    with open(output_path, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"\nResults saved to {output_path}")


if __name__ == "__main__":
    main()
