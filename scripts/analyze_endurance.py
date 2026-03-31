#!/usr/bin/env python3
"""
Analyze Hekaton War Room endurance results and build a calibration dataset.

Usage:
    python3 scripts/analyze_endurance.py [--results-dir results/endurance] [--output FILE]

The script scans all available result sources:
- results/endurance/ER-*/ directories (mission JSON files)
- results/g3/evidence_*.json (Gate G3 binary-analysis missions)
- results/g4/**/evidence_*.json (Gate G4 application-build missions)
- results/sprint10_ab_comparison.json (Sprint 10 A/B test missions)
- results/games/ .hekaton-manifest.json (Sprint 11 game builds)
- results/logs/hekaton-game-*.log (game run logs)

Output: calibration_dataset.json to stdout or --output FILE
Summary table: stderr
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Complexity classification
# ---------------------------------------------------------------------------

COMPLEXITY_RULES = [
    # (complexity, list of keyword patterns)
    ("trivial", [
        r"\bhello[\s_-]?world\b", r"\bprint\b.*\bstatement\b", r"\bfizz\s*buzz\b",
        r"\becho\b", r"\bsay hello\b",
    ]),
    ("simple", [
        r"\bcalculator\b", r"\bfibonacci\b", r"\bfib\b", r"\bis_?prime\b",
        r"\bprime\s*(number|check|function)\b", r"\bgcd\b", r"\blcm\b",
        r"\bsorting\b", r"\bbubble\s*sort\b", r"\bmerge\s*sort\b",
        r"\bbinary\s*search\b", r"\bstack\s*class\b", r"\blinked\s*list\b",
        r"\bflatten\b", r"\bpush\b.*\bpop\b", r"\bqueue\b",
        r"\bpalindrome\b", r"\banagram\b", r"\breverse\b",
    ]),
    ("medium", [
        r"\brest\s*api\b", r"\bflask\b", r"\bexpress\b", r"\bcrud\b",
        r"\btodo\s*(app|list)\b", r"\bendpoint\b", r"\bhttp\b",
        r"\btest\s*suite\b", r"\bpytest\b", r"\bjest\b",
        r"\bscoreboard\b", r"\bleaderboard\b", r"\bcli\b.*\btool\b",
        r"\bfile\s*(manager|browser)\b", r"\bparser\b",
    ]),
    ("complex", [
        r"\bgame\b", r"\btower\s*defense\b", r"\bdungeon\b", r"\bcard\s*game\b",
        r"\bbattle\b", r"\bdeck\b", r"\bswarm\b", r"\bdebate\b",
        r"\bauth\b", r"\bdatabase\b", r"\basync\b", r"\bwebsocket\b",
        r"\bmulti.?file\b", r"\bfull.?stack\b", r"\bstealth\b",
        r"\bheist\b", r"\barena\b", r"\bneural\b",
    ]),
    ("novel", [
        r"\bml\b", r"\bmachine\s*learning\b", r"\bcompiler\b", r"\bdistributed\b",
        r"\boptimizer\b", r"\bsecurity\s*analysis\b", r"\bbinary\s*analysis\b",
        r"\bsitrep\b", r"\bexploit\b", r"\breverse\s*engineer\b",
        r"\banalyze.*binary\b", r"\belf\s*binary\b",
    ]),
]


def classify_complexity(goal: str) -> str:
    """Classify mission complexity using keyword heuristics."""
    text = goal.lower()
    # Try most specific first (novel → complex → medium → simple → trivial)
    for complexity, patterns in reversed(COMPLEXITY_RULES):
        for pattern in patterns:
            if re.search(pattern, text):
                return complexity
    return "simple"  # default fallback


def infer_goal_type(goal: str) -> str:
    """Infer a short goal-type label from the mission description."""
    text = goal.lower()
    type_map = [
        ("binary analysis", r"\banalyze.*binary\b|\bsitrep\b|\belf\b"),
        ("REST API", r"\brest\s*api\b|\bflask\b.*\bapi\b|\bexpress\b.*\bapi\b|\bendpoint\b"),
        ("tower defense", r"\btower\s*defense\b"),
        ("card game", r"\bcard\s*game\b|\bdeck\b.*\bgame\b|\bbattle\b.*\bcard\b"),
        ("dungeon", r"\bdungeon\b"),
        ("debate arena", r"\bdebate\s*arena\b|\bdebate.*game\b"),
        ("heist", r"\bheist\b"),
        ("swarm command", r"\bswarm\b.*\bcommand\b"),
        ("game", r"\bgame\b"),
        ("fibonacci", r"\bfibonacci\b|\bfib\b"),
        ("prime check", r"\bprime\b"),
        ("calculator", r"\bcalculator\b"),
        ("GCD", r"\bgcd\b"),
        ("stack", r"\bstack\b"),
        ("binary search", r"\bbinary\s*search\b"),
        ("flatten", r"\bflatten\b"),
        ("Flask app", r"\bflask\b"),
        ("pytest tests", r"\bpytest\b"),
        ("hello world", r"\bhello\s*world\b"),
    ]
    for label, pattern in type_map:
        if re.search(pattern, text):
            return label
    # Last resort: grab first meaningful noun phrase
    words = re.findall(r'\b[a-z][a-z_]+\b', text)
    for word in words:
        if word not in ('write', 'build', 'create', 'make', 'implement', 'add', 'the', 'a', 'an'):
            return word
    return "unknown"


def infer_language_from_task(task: str, mission_id: str = "") -> str:
    """Infer language from task description or mission artefacts."""
    text = (task + " " + mission_id).lower()
    if re.search(r'\bnode\.?js\b|\bnode\b|\bjavascript\b|\bnpm\b|\bjest\b|\bexpress\b', text):
        return "node"
    if re.search(r'\bpython\b|\bpytest\b|\bflask\b|\bpip\b', text):
        return "python"
    if re.search(r'\brunst\b|\bcargo\b', text):
        return "rust"
    return "python"  # default


# ---------------------------------------------------------------------------
# Parsers for each result source
# ---------------------------------------------------------------------------

def parse_evidence_file(path: Path) -> dict | None:
    """Parse a War Room evidence JSON file into a standardised mission record."""
    try:
        with open(path) as f:
            d = json.load(f)
    except Exception as e:
        print(f"  SKIP {path}: {e}", file=sys.stderr)
        return None

    task = d.get("task") or d.get("goal") or ""
    if not task:
        return None

    final_verdict = d.get("final_verdict", "")
    passed = final_verdict == "PASS" or d.get("criteria_pass", False)
    score = d.get("final_score", 0.0)
    rounds = d.get("rounds_taken", 0)
    total_ms = d.get("total_ms", 0.0)
    # Use the filename stem (which contains a unique timestamp) so evidence
    # files from the same workspace session are not collapsed together.
    mission_id = f"{d.get('mission_id', '')}_{path.stem}" if d.get("mission_id") else path.stem
    gate = d.get("gate", "unknown")

    # Detect target type
    had_payload = d.get("had_target_payload", False)
    if had_payload or gate == "g3":
        target_type = "binary-analysis"
    elif gate in ("g4", "g5"):
        target_type = "dev-build"
    else:
        target_type = "dev-build"

    # Language: look for language hint in task/manifest; fall back to heuristic
    language = infer_language_from_task(task, mission_id)

    return {
        "source": str(path),
        "source_type": "evidence",
        "gate": gate,
        "mission_id": mission_id,
        "goal": task[:200],
        "language": language,
        "pass": passed,
        "score": float(score) if score is not None else 0.0,
        "rounds": rounds,
        "duration_ms": total_ms,
        "target_type": target_type,
        "complexity": classify_complexity(task),
        "goal_type": infer_goal_type(task),
    }


def parse_sprint10_ab(path: Path) -> list[dict]:
    """Parse sprint10_ab_comparison.json into per-task mission records."""
    try:
        with open(path) as f:
            d = json.load(f)
    except Exception as e:
        print(f"  SKIP {path}: {e}", file=sys.stderr)
        return []

    records = []
    task_names_full = {
        "fibonacci": "Write a Python function to compute Fibonacci numbers.",
        "gcd": "Write a Python function to find the GCD of two numbers.",
        "stack": "Write a Python stack class with push pop and peek.",
        "binary_search": "Write a Python binary search function.",
        "flatten": "Write a Python function to flatten nested lists.",
    }

    for variant_key in ("v1_baseline", "v2_prompt_engine"):
        variant = d.get(variant_key, {})
        for r in variant.get("results", []):
            task_key = r.get("task", "")
            goal = task_names_full.get(task_key, task_key)
            verdict = r.get("verdict", "FAIL")
            passed = verdict == "PASS"
            rounds = r.get("rounds", 0)
            total_ms = r.get("total_ms", 0)
            records.append({
                "source": str(path),
                "source_type": "sprint10_ab",
                "gate": "sprint10",
                "mission_id": f"sprint10-{variant_key}-{task_key}",
                "goal": goal,
                "language": "python",
                "pass": passed,
                "score": 1.0 if passed else 0.0,
                "rounds": rounds,
                "duration_ms": float(total_ms),
                "target_type": "dev-build",
                "complexity": classify_complexity(goal),
                "goal_type": infer_goal_type(goal),
            })

    return records


def parse_game_manifest(manifest_path: Path, game_name: str) -> dict | None:
    """Parse a .hekaton-manifest.json from a game build directory."""
    try:
        with open(manifest_path) as f:
            d = json.load(f)
    except Exception as e:
        print(f"  SKIP {manifest_path}: {e}", file=sys.stderr)
        return None

    total_rounds = d.get("total_rounds", 0)
    total_passes = d.get("total_passes", 0)
    language = d.get("language", "node")

    # Infer game goal from name
    goal_map = {
        "code-heist": "Build a browser-based stealth code heist game with cards and hand mechanics",
        "debate-arena": "Build a browser-based debate arena card battle game",
        "neural-dungeon": "Build a browser-based neural dungeon game",
        "swarm-command": "Build a browser-based swarm command strategy game",
        "war-room-td": "Build a browser-based tower defense game with hekaton war-room theme",
    }
    goal = goal_map.get(game_name, f"Build a {game_name} browser game")

    # A game is PASS if it has at least 1 pass in total_passes
    passed = total_passes > 0

    return {
        "source": str(manifest_path),
        "source_type": "game_manifest",
        "gate": "sprint11",
        "mission_id": f"sprint11-{game_name}",
        "goal": goal,
        "language": language,
        "pass": passed,
        "score": 1.0 if passed else 0.0,
        "rounds": total_rounds,
        "duration_ms": 0.0,
        "target_type": "game",
        "complexity": "complex",
        "goal_type": "game",
    }


def parse_game_log(log_path: Path, game_name: str) -> dict | None:
    """Parse a hekaton-game-*.log for PASS/FAIL and rounds."""
    try:
        with open(log_path) as f:
            content = f.read()
    except Exception as e:
        print(f"  SKIP {log_path}: {e}", file=sys.stderr)
        return None

    # Extract GATE decision
    gate_match = re.search(r'GATE G\d+:\s*(PASS|FAIL)', content)
    if not gate_match:
        return None

    passed = gate_match.group(1) == "PASS"

    # Extract rounds
    rounds_match = re.search(r'took (\d+)\)', content)
    rounds = int(rounds_match.group(1)) if rounds_match else 0

    # Extract task
    task_match = re.search(r'Task:\s*(.+?)(?:\n  Log:|$)', content, re.DOTALL)
    goal = task_match.group(1).strip()[:200] if task_match else f"Build game: {game_name}"

    # Extract language from log
    language = "node"  # all sprint11 games are node

    # Score from log
    score_match = re.search(r'score=(\d+\.\d+)', content)
    score = float(score_match.group(1)) if score_match else (1.0 if passed else 0.0)

    return {
        "source": str(log_path),
        "source_type": "game_log",
        "gate": "sprint11",
        "mission_id": f"sprint11-log-{game_name}",
        "goal": goal,
        "language": language,
        "pass": passed,
        "score": score,
        "rounds": rounds,
        "duration_ms": 0.0,
        "target_type": "game",
        "complexity": "complex",
        "goal_type": "game",
    }


def parse_endurance_dir(er_dir: Path) -> list[dict]:
    """Parse an ER-* endurance directory (may contain evidence JSON files)."""
    records = []
    if not er_dir.is_dir():
        return records
    for json_file in sorted(er_dir.glob("evidence_*.json")):
        rec = parse_evidence_file(json_file)
        if rec:
            rec["source_type"] = "endurance"
            rec["gate"] = "endurance"
            records.append(rec)
    # Also check for mission result JSON directly in the directory
    for json_file in sorted(er_dir.glob("*.json")):
        if "evidence" in json_file.name:
            continue
        try:
            with open(json_file) as f:
                d = json.load(f)
            if "task" in d or "goal" in d:
                rec = parse_evidence_file(json_file)
                if rec:
                    rec["source_type"] = "endurance"
                    records.append(rec)
        except Exception:
            pass
    return records


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------

def aggregate_group(missions: list[dict]) -> dict:
    """Compute aggregated stats for a group of missions."""
    if not missions:
        return {"count": 0, "pass_rate": 0.0, "avg_score": 0.0, "avg_rounds": 0.0}
    n = len(missions)
    n_pass = sum(1 for m in missions if m["pass"])
    avg_score = sum(m["score"] for m in missions) / n
    avg_rounds = sum(m["rounds"] for m in missions) / n
    return {
        "count": n,
        "pass_rate": round(n_pass / n, 4),
        "avg_score": round(avg_score, 4),
        "avg_rounds": round(avg_rounds, 2),
    }


def build_calibration_dataset(missions: list[dict]) -> dict:
    by_complexity: dict[str, list] = defaultdict(list)
    by_language: dict[str, list] = defaultdict(list)
    by_goal_type: dict[str, list] = defaultdict(list)

    for m in missions:
        by_complexity[m["complexity"]].append(m)
        by_language[m["language"]].append(m)
        by_goal_type[m["goal_type"]].append(m)

    n_total = len(missions)
    n_pass = sum(1 for m in missions if m["pass"])

    # Slim-down mission records for output (drop verbose fields)
    slim_missions = []
    for m in missions:
        slim_missions.append({
            "goal": m["goal"],
            "language": m["language"],
            "pass": m["pass"],
            "score": m["score"],
            "rounds": m["rounds"],
            "duration_ms": m["duration_ms"],
            "complexity": m["complexity"],
            "goal_type": m["goal_type"],
            "target_type": m["target_type"],
            "gate": m["gate"],
            "mission_id": m["mission_id"],
        })

    return {
        "meta": {
            "generated_at": "2026-03-22",
            "description": "Hekaton War Room calibration dataset: historical mission outcomes",
            "sources": [
                "results/g3/evidence_*.json",
                "results/g4/**/evidence_*.json",
                "results/endurance/ER-*/ (empty at time of generation)",
                "results/sprint10_ab_comparison.json",
                "results/games/.hekaton-manifest.json",
                "results/logs/hekaton-game-*.log",
            ],
        },
        "total_missions": n_total,
        "overall_pass_rate": round(n_pass / n_total, 4) if n_total else 0.0,
        "by_complexity": {k: aggregate_group(v) for k, v in sorted(by_complexity.items())},
        "by_language": {k: aggregate_group(v) for k, v in sorted(by_language.items())},
        "by_goal_type": {k: aggregate_group(v) for k, v in sorted(by_goal_type.items())},
        "missions": slim_missions,
    }


# ---------------------------------------------------------------------------
# Summary table
# ---------------------------------------------------------------------------

def print_summary(dataset: dict) -> None:
    n = dataset["total_missions"]
    rate = dataset["overall_pass_rate"]
    print(f"\n{'='*62}", file=sys.stderr)
    print(f"  HEKATON CALIBRATION DATASET SUMMARY", file=sys.stderr)
    print(f"{'='*62}", file=sys.stderr)
    print(f"  Total missions : {n}", file=sys.stderr)
    print(f"  Overall PASS   : {rate:.1%}  ({sum(1 for m in dataset['missions'] if m['pass'])}/{n})", file=sys.stderr)

    print(f"\n  By Complexity:", file=sys.stderr)
    print(f"  {'Complexity':<12} {'Count':>6} {'PASS%':>7} {'Avg Score':>10} {'Avg Rounds':>11}", file=sys.stderr)
    print(f"  {'-'*50}", file=sys.stderr)
    for name, stats in sorted(dataset["by_complexity"].items()):
        print(
            f"  {name:<12} {stats['count']:>6} {stats['pass_rate']:>7.1%} "
            f"{stats['avg_score']:>10.3f} {stats['avg_rounds']:>11.1f}",
            file=sys.stderr
        )

    print(f"\n  By Language:", file=sys.stderr)
    print(f"  {'Language':<12} {'Count':>6} {'PASS%':>7}", file=sys.stderr)
    print(f"  {'-'*28}", file=sys.stderr)
    for name, stats in sorted(dataset["by_language"].items()):
        print(f"  {name:<12} {stats['count']:>6} {stats['pass_rate']:>7.1%}", file=sys.stderr)

    print(f"\n  By Goal Type:", file=sys.stderr)
    print(f"  {'Goal Type':<20} {'Count':>6} {'PASS%':>7}", file=sys.stderr)
    print(f"  {'-'*36}", file=sys.stderr)
    for name, stats in sorted(dataset["by_goal_type"].items(), key=lambda x: -x[1]["count"]):
        print(f"  {name:<20} {stats['count']:>6} {stats['pass_rate']:>7.1%}", file=sys.stderr)

    print(f"\n  Mission detail:", file=sys.stderr)
    print(f"  {'Gate':<10} {'Pass':<5} {'Score':>6} {'Rds':>4}  Goal", file=sys.stderr)
    print(f"  {'-'*72}", file=sys.stderr)
    for m in dataset["missions"]:
        status = "PASS" if m["pass"] else "FAIL"
        goal_preview = m["goal"][:45].replace("\n", " ")
        print(f"  {m['gate']:<10} {status:<5} {m['score']:>6.2f} {m['rounds']:>4}  {goal_preview}", file=sys.stderr)
    print(f"{'='*62}\n", file=sys.stderr)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Analyze Hekaton endurance results.")
    parser.add_argument(
        "--results-dir",
        default="results/endurance",
        help="Directory containing ER-* endurance run subdirectories (default: results/endurance)",
    )
    parser.add_argument(
        "--output",
        help="Write JSON output to FILE instead of stdout",
    )
    parser.add_argument(
        "--all-sources",
        action="store_true",
        default=True,
        help="Also scan g3/, g4/, sprint10_ab_comparison.json, games/, logs/ (default: True)",
    )
    args = parser.parse_args()

    # Resolve results root relative to script location
    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parent  # hekaton/
    results_root = repo_root / "results"

    missions: list[dict] = []
    seen_mission_ids: set[str] = set()

    def add(rec: dict | None) -> None:
        if rec is None:
            return
        mid = rec.get("mission_id", "")
        # De-duplicate by mission_id — keep the most recent/PASS version
        if mid in seen_mission_ids:
            # Replace only if this one is PASS and previous was FAIL
            for i, existing in enumerate(missions):
                if existing.get("mission_id") == mid:
                    if rec["pass"] and not existing["pass"]:
                        missions[i] = rec
                    return
        seen_mission_ids.add(mid)
        missions.append(rec)

    def add_many(recs: list[dict]) -> None:
        for r in recs:
            add(r)

    # 1. Scan endurance directories
    endurance_dir = Path(args.results_dir)
    if not endurance_dir.is_absolute():
        endurance_dir = repo_root / endurance_dir
    print(f"Scanning endurance dir: {endurance_dir}", file=sys.stderr)
    er_count = 0
    if endurance_dir.exists():
        for er_dir in sorted(endurance_dir.iterdir()):
            if not er_dir.is_dir() or not er_dir.name.startswith("ER-"):
                continue
            recs = parse_endurance_dir(er_dir)
            if recs:
                print(f"  {er_dir.name}: {len(recs)} missions", file=sys.stderr)
                add_many(recs)
                er_count += len(recs)
    print(f"  Endurance total: {er_count} missions", file=sys.stderr)

    # 2. G3 evidence files
    g3_dir = results_root / "g3"
    print(f"Scanning g3: {g3_dir}", file=sys.stderr)
    g3_count = 0
    if g3_dir.exists():
        for evf in sorted(g3_dir.glob("evidence_*.json")):
            rec = parse_evidence_file(evf)
            if rec:
                rec["source_type"] = "g3"
                # G3 missions are binary-analysis / novel
                rec["target_type"] = "binary-analysis"
                rec["complexity"] = "novel"
                rec["goal_type"] = "binary analysis"
                add(rec)
                g3_count += 1
    print(f"  G3 total: {g3_count} missions", file=sys.stderr)

    # 3. G4 evidence files
    g4_dir = results_root / "g4"
    print(f"Scanning g4: {g4_dir}", file=sys.stderr)
    g4_count = 0
    if g4_dir.exists():
        for evf in sorted(g4_dir.rglob("evidence_*.json")):
            rec = parse_evidence_file(evf)
            if rec:
                rec["source_type"] = "g4"
                # Override gate label if needed
                if rec["gate"] in ("g2",):
                    rec["gate"] = "g4"
                add(rec)
                g4_count += 1
    print(f"  G4 total: {g4_count} missions", file=sys.stderr)

    # 4. Sprint 10 A/B comparison
    sprint10_path = results_root / "sprint10_ab_comparison.json"
    print(f"Scanning sprint10_ab_comparison.json", file=sys.stderr)
    sprint10_recs = parse_sprint10_ab(sprint10_path)
    print(f"  Sprint10 total: {len(sprint10_recs)} missions", file=sys.stderr)
    add_many(sprint10_recs)

    # 5. Game manifests
    games_dir = results_root / "games"
    print(f"Scanning games: {games_dir}", file=sys.stderr)
    game_count = 0
    if games_dir.exists():
        for game_dir in sorted(games_dir.iterdir()):
            if not game_dir.is_dir():
                continue
            manifest = game_dir / ".hekaton-manifest.json"
            if manifest.exists():
                rec = parse_game_manifest(manifest, game_dir.name)
                if rec:
                    add(rec)
                    game_count += 1
    print(f"  Games (manifest) total: {game_count} missions", file=sys.stderr)

    # 6. Game logs (supplement manifests with actual PASS/FAIL from log)
    logs_dir = results_root / "logs"
    print(f"Scanning game logs: {logs_dir}", file=sys.stderr)
    log_count = 0
    if logs_dir.exists():
        for log_file in sorted(logs_dir.glob("hekaton-game-*.log")):
            game_name = log_file.stem.replace("hekaton-game-", "")
            rec = parse_game_log(log_file, game_name)
            if rec:
                # Prefer log PASS/FAIL over manifest (log has actual verdict)
                # Update the matching manifest entry if present
                log_mission_id = f"sprint11-{game_name}"
                found = False
                for existing in missions:
                    if existing.get("mission_id") == log_mission_id:
                        existing["pass"] = rec["pass"]
                        existing["score"] = rec["score"]
                        existing["rounds"] = rec["rounds"]
                        existing["goal"] = rec["goal"] if len(rec["goal"]) > 50 else existing["goal"]
                        found = True
                        break
                if not found:
                    add(rec)
                log_count += 1
    print(f"  Game logs total: {log_count} processed", file=sys.stderr)

    print(f"\nTotal unique missions collected: {len(missions)}", file=sys.stderr)

    if not missions:
        print("ERROR: No missions found. Nothing to calibrate.", file=sys.stderr)
        sys.exit(1)

    dataset = build_calibration_dataset(missions)
    print_summary(dataset)

    json_output = json.dumps(dataset, indent=2)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json_output)
        print(f"Output written to {args.output}", file=sys.stderr)
    else:
        print(json_output)


if __name__ == "__main__":
    main()
