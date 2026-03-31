"""G8 router calibration: run ComplexityScorer against all 200 dataset entries.

Reports routing distribution, accuracy vs expected_route, and validates
that the escalation rate is within the 20-30% target band.

Usage:
    python3 scripts/g8_calibration_full.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from router.complexity_scorer import ComplexityScorer

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DATASET_PATH = Path(os.environ.get("HEKATON_ROOT", Path(__file__).parent.parent)) / "war-room-gh200/router/calibration_dataset.json"
THRESHOLD = 0.65  # score >= threshold → api, score < threshold → local

# ---------------------------------------------------------------------------
# Load dataset
# ---------------------------------------------------------------------------
with DATASET_PATH.open() as fh:
    raw = json.load(fh)

entries = raw["entries"]
total = len(entries)
print(f"\n{'='*64}")
print(f"  Hekaton G8 Router — Full Calibration Run")
print(f"  Dataset: {DATASET_PATH.name}")
print(f"  Entries: {total}")
print(f"  Threshold: score >= {THRESHOLD} → api  |  score < {THRESHOLD} → local")
print(f"{'='*64}\n")

# ---------------------------------------------------------------------------
# Score every entry
# ---------------------------------------------------------------------------
scorer = ComplexityScorer()

local_count = 0
api_count = 0
correct_count = 0

# Breakdowns
level_counts: dict[str, dict[str, int]] = defaultdict(lambda: {"local": 0, "api": 0})
lang_counts: dict[str, dict[str, int]] = defaultdict(lambda: {"local": 0, "api": 0})

mismatches: list[dict] = []

for entry in entries:
    eid = entry["id"]
    task = entry["task"]
    language = entry.get("language", "python")
    expected_route = entry.get("expected_route", "local")

    assessment = scorer.assess(task, language=language)
    score = assessment.score
    level = assessment.level

    predicted_route = "api" if score >= THRESHOLD else "local"

    # Tally
    if predicted_route == "local":
        local_count += 1
    else:
        api_count += 1

    level_counts[level][predicted_route] += 1
    lang_counts[language][predicted_route] += 1

    if predicted_route == expected_route:
        correct_count += 1
    else:
        mismatches.append(
            {
                "id": eid,
                "task": task[:80] + ("..." if len(task) > 80 else ""),
                "language": language,
                "score": score,
                "level": level,
                "predicted": predicted_route,
                "expected": expected_route,
                "signals": assessment.signals,
            }
        )

# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------
local_pct = local_count / total * 100
api_pct = api_count / total * 100
accuracy = correct_count / total * 100

print("ROUTING DISTRIBUTION")
print(f"  {'local':<8}  {local_count:>4} / {total}  ({local_pct:5.1f}%)")
print(f"  {'api':<8}  {api_count:>4} / {total}  ({api_pct:5.1f}%)  ← escalation rate")
print()

print("ACCURACY vs expected_route")
print(f"  Correct:    {correct_count} / {total}  ({accuracy:.1f}%)")
print(f"  Mismatches: {len(mismatches)}")
print()

# Level breakdown
print("BREAKDOWN BY COMPLEXITY LEVEL")
all_levels = ["trivial", "simple", "medium", "complex", "novel"]
for lvl in all_levels:
    counts = level_counts.get(lvl)
    if not counts:
        continue
    subtotal = counts["local"] + counts["api"]
    print(
        f"  {lvl:<8}  total={subtotal:>3}"
        f"  local={counts['local']:>3}  api={counts['api']:>3}"
    )
print()

# Language breakdown
print("BREAKDOWN BY LANGUAGE")
for lang in sorted(lang_counts):
    counts = lang_counts[lang]
    subtotal = counts["local"] + counts["api"]
    print(
        f"  {lang:<14}  total={subtotal:>3}"
        f"  local={counts['local']:>3}  api={counts['api']:>3}"
    )
print()

# Mismatch detail
if mismatches:
    print(f"MISMATCHES ({len(mismatches)} entries where predicted != expected)")
    print(f"  {'ID':>4}  {'Score':>6}  {'Level':<8}  {'Pred':<6}  {'Exp':<6}  Task")
    print(f"  {'-'*4}  {'-'*6}  {'-'*8}  {'-'*6}  {'-'*6}  {'-'*40}")
    for m in mismatches:
        print(
            f"  {m['id']:>4}  {m['score']:>6.3f}  {m['level']:<8}"
            f"  {m['predicted']:<6}  {m['expected']:<6}  {m['task']}"
        )
        # Indent signals for readability
        for sig in m["signals"]:
            print(f"              signals: {sig}")
    print()
else:
    print("MISMATCHES: none — perfect agreement with expected_route\n")

# ---------------------------------------------------------------------------
# Escalation rate validation
# ---------------------------------------------------------------------------
print("ESCALATION RATE VALIDATION")
TARGET_LOW = 20.0
TARGET_HIGH = 30.0

if TARGET_LOW <= api_pct <= TARGET_HIGH:
    print(f"  PASS  Escalation rate {api_pct:.1f}% is within target [{TARGET_LOW}%, {TARGET_HIGH}%]")
else:
    print(f"  WARN  Escalation rate {api_pct:.1f}% is OUTSIDE target [{TARGET_LOW}%, {TARGET_HIGH}%]")
    if api_pct < TARGET_LOW:
        # Too few tasks sent to API — threshold is too high; lower it
        # Binary-search hint: aim for midpoint api_pct = 25%
        # Each 0.05 step in threshold shifts routing by ~N tasks
        # Provide a simple directional recommendation
        print(f"        Recommendation: LOWER threshold below {THRESHOLD}")
        print(f"        Suggested range: try 0.55–0.60 to push more tasks to API")
    else:
        print(f"        Recommendation: RAISE threshold above {THRESHOLD}")
        print(f"        Suggested range: try 0.70–0.75 to keep more tasks local")

print()
print(f"{'='*64}")
print("  Run complete.")
print(f"{'='*64}\n")
