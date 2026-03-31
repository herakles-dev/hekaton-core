#!/usr/bin/env python3
"""Analyze debate results from JSONL logs.

Usage:
    python3 scripts/analyze-results.py                    # All projects
    python3 scripts/analyze-results.py 'results/ab_*/debate_*.jsonl'  # Specific glob
    python3 scripts/analyze-results.py --summary          # One-line per file
"""
import json
import sys
import glob


def analyze_file(f: str, summary_only: bool = False) -> dict:
    """Analyze a single debate JSONL file."""
    verdicts = []
    tasks = []
    current_task_verdicts = []
    debate_end = None

    for line in open(f):
        ev = json.loads(line)
        event = ev.get("event", "?")

        if event == "DEBATE_START":
            if current_task_verdicts:
                tasks.append(current_task_verdicts)
            current_task_verdicts = []

        if event == "VERDICT":
            v = ev.get("verdict", "?")
            s = ev.get("score", 0)
            r = ev.get("round_num", ev.get("round", "?"))
            entry = {"round": r, "verdict": v, "score": s}
            verdicts.append(entry)
            current_task_verdicts.append(entry)

        if event == "DEBATE_END":
            debate_end = ev
            if current_task_verdicts:
                tasks.append(current_task_verdicts)
            current_task_verdicts = []

    if current_task_verdicts:
        tasks.append(current_task_verdicts)

    passed = sum(1 for v in verdicts if v["verdict"] == "PASS")
    total_rounds = len(verdicts)
    best_score = max((v["score"] for v in verdicts), default=0)
    task_count = len(tasks)
    tasks_passed = sum(1 for t in tasks if any(v["verdict"] == "PASS" for v in t))

    result = {
        "file": f,
        "tasks": task_count,
        "rounds": total_rounds,
        "passed_rounds": passed,
        "tasks_passed": tasks_passed,
        "best_score": best_score,
        "avg_score": sum(v["score"] for v in verdicts) / max(total_rounds, 1),
    }

    if summary_only:
        p = "PASS" if tasks_passed > 0 else "FAIL"
        print(f"  {f:60s} {tasks_passed}/{task_count} tasks  {passed}/{total_rounds} rounds  best={best_score:.2f}  [{p}]")
    else:
        print(f"=== {f} ===")
        for i, task_verdicts in enumerate(tasks):
            print(f"  Task {i+1}:")
            for v in task_verdicts:
                marker = ">>>" if v["verdict"] == "PASS" else "   "
                print(f"    {marker} Round {v['round']}: {v['verdict']} (score={v['score']})")
        print(f"  --- Summary: {tasks_passed}/{task_count} tasks PASS, {passed}/{total_rounds} rounds PASS, best={best_score:.2f} ---")
        if debate_end:
            score = debate_end.get("score", "?")
            print(f"  Final score: {score}")
        print()

    return result


def main():
    summary_only = "--summary" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]

    pattern = args[0] if args else "results/projects/*/debate_*.jsonl"
    files = sorted(glob.glob(pattern))

    if not files:
        print(f"No files matching: {pattern}")
        return

    results = []
    for f in files:
        results.append(analyze_file(f, summary_only))

    if len(results) > 1:
        total_tasks = sum(r["tasks_passed"] for r in results)
        total_all = sum(r["tasks"] for r in results)
        total_rounds = sum(r["passed_rounds"] for r in results)
        total_all_rounds = sum(r["rounds"] for r in results)
        print(f"\n  TOTAL: {total_tasks}/{total_all} tasks PASS, {total_rounds}/{total_all_rounds} rounds PASS")


if __name__ == "__main__":
    main()
