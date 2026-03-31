import os
#!/usr/bin/env python3
"""G8 Complexity Scorer Validation.

Validates the ComplexityScorer against measured G5/G7 data from the
calibration dataset, builds a confusion matrix, and scans real evidence
files via RouterCalibration.calibrate_from_results().

Usage:
    python3 scripts/g8_scorer_validation.py

Target: >=85% accuracy at threshold 0.65.
"""
from __future__ import annotations

import json
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup
# ---------------------------------------------------------------------------
HEKATON_ROOT = Path(os.environ.get("HEKATON_ROOT", Path(__file__).parent.parent))

from router.complexity_scorer import ComplexityScorer
from router.calibration import RouterCalibration

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
THRESHOLD = 0.65          # From config/router.yaml calibration.complexity_threshold
DATASET_PATH = HEKATON_ROOT / "war-room-gh200/router/calibration_dataset.json"
RESULTS_DIR  = HEKATON_ROOT / "results"
MEASURED_SOURCES = {"g5-measured", "g7-measured"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_measured_entries(dataset_path: Path) -> list[dict]:
    """Return only the g5-measured / g7-measured entries from the dataset."""
    with open(dataset_path) as f:
        data = json.load(f)
    return [e for e in data["entries"] if e["source"] in MEASURED_SOURCES]


def predict_route(score: float, threshold: float = THRESHOLD) -> str:
    return "api" if score > threshold else "local"


def confusion_matrix(results: list[dict]) -> dict:
    """Return TP / FP / FN / TN counts.

    Positive class = 'api' (escalation).
    """
    tp = fp = fn = tn = 0
    for r in results:
        pred  = r["predicted_route"]
        truth = r["expected_route"]
        if truth == "api" and pred == "api":
            tp += 1
        elif truth == "local" and pred == "api":
            fp += 1
        elif truth == "api" and pred == "local":
            fn += 1
        else:  # both local
            tn += 1
    return {"TP": tp, "FP": fp, "FN": fn, "TN": tn}


def metrics_from_cm(cm: dict) -> dict:
    tp, fp, fn, tn = cm["TP"], cm["FP"], cm["FN"], cm["TN"]
    total = tp + fp + fn + tn
    accuracy  = (tp + tn) / total if total else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall    = tp / (tp + fn) if (tp + fn) else 0.0
    f1        = (2 * precision * recall / (precision + recall)
                 if (precision + recall) else 0.0)
    return {
        "accuracy":  round(accuracy, 4),
        "precision": round(precision, 4),
        "recall":    round(recall, 4),
        "f1":        round(f1, 4),
    }


def sep(char="=", width=72):
    print(char * width)


# ---------------------------------------------------------------------------
# Main validation
# ---------------------------------------------------------------------------

def validate_scorer():
    sep()
    print("G8 COMPLEXITY SCORER VALIDATION")
    print(f"Threshold : {THRESHOLD}")
    print(f"Dataset   : {DATASET_PATH}")
    sep()

    # Load dataset
    entries = load_measured_entries(DATASET_PATH)
    print(f"\nLoaded {len(entries)} measured entries "
          f"({sum(1 for e in entries if e['source'] == 'g5-measured')} g5-measured, "
          f"{sum(1 for e in entries if e['source'] == 'g7-measured')} g7-measured)")

    # Run scorer (no calibration data — heuristics only)
    scorer = ComplexityScorer()
    results: list[dict] = []

    for entry in entries:
        task     = entry["task"]
        language = entry.get("language", "python")
        expected = entry["expected_route"]

        assessment = scorer.assess(task, language=language)
        predicted  = predict_route(assessment.score, THRESHOLD)
        correct    = predicted == expected

        results.append({
            "id":              entry["id"],
            "source":          entry["source"],
            "task":            task,
            "language":        language,
            "expected_route":  expected,
            "score":           assessment.score,
            "level":           assessment.level,
            "predicted_route": predicted,
            "correct":         correct,
            "signals":         assessment.signals,
        })

    # Confusion matrix + metrics
    cm   = confusion_matrix(results)
    mets = metrics_from_cm(cm)

    sep()
    print("RESULTS PER ENTRY")
    sep("-")
    header = f"{'ID':>3}  {'Source':12}  {'Lang':10}  {'Score':6}  {'Level':8}  {'Expected':6}  {'Predicted':9}  {'OK':3}"
    print(header)
    print("-" * len(header))
    for r in results:
        ok_flag = "YES" if r["correct"] else "NO "
        print(
            f"{r['id']:>3}  {r['source']:12}  {r['language']:10}  "
            f"{r['score']:.3f}  {r['level']:8}  {r['expected_route']:6}  "
            f"{r['predicted_route']:9}  {ok_flag}"
        )

    # Misclassified
    misclassified = [r for r in results if not r["correct"]]
    sep()
    print(f"\nMISCLASSIFIED TASKS ({len(misclassified)} / {len(results)})")
    if misclassified:
        sep("-")
        for r in misclassified:
            print(f"\n  ID       : {r['id']}  ({r['source']})")
            print(f"  Task     : {r['task'][:90]}")
            if len(r['task']) > 90:
                print(f"             ...{r['task'][90:140]}")
            print(f"  Language : {r['language']}")
            print(f"  Score    : {r['score']:.3f}  (threshold={THRESHOLD})")
            print(f"  Level    : {r['level']}")
            print(f"  Expected : {r['expected_route']}  →  Predicted: {r['predicted_route']}")
            print(f"  Signals  : {'; '.join(r['signals'])}")
    else:
        print("  None — perfect classification!")

    sep()
    print("\nCONFUSION MATRIX  (positive class = 'api')")
    sep("-")
    print(f"  True  Positive  (TP): {cm['TP']:3d}   — API escalation, correctly routed to API")
    print(f"  False Positive  (FP): {cm['FP']:3d}   — local task, incorrectly escalated to API")
    print(f"  False Negative  (FN): {cm['FN']:3d}   — API task, incorrectly kept local")
    print(f"  True  Negative  (TN): {cm['TN']:3d}   — local task, correctly kept local")

    sep()
    print("\nMETRICS")
    sep("-")
    print(f"  Accuracy  : {mets['accuracy']:.4f}  ({mets['accuracy']*100:.1f}%)")
    print(f"  Precision : {mets['precision']:.4f}  ({mets['precision']*100:.1f}%)")
    print(f"  Recall    : {mets['recall']:.4f}  ({mets['recall']*100:.1f}%)")
    print(f"  F1 Score  : {mets['f1']:.4f}  ({mets['f1']*100:.1f}%)")

    gate_status = "PASS" if mets["accuracy"] >= 0.85 else "FAIL"
    sep()
    print(f"\nG8 TARGET: accuracy >= 85%")
    print(f"Measured accuracy: {mets['accuracy']*100:.1f}%")
    print(f"Scorer accuracy gate: {gate_status}")

    # Breakdown by source
    sep()
    print("\nBREAKDOWN BY SOURCE")
    sep("-")
    for src in ("g5-measured", "g7-measured"):
        subset   = [r for r in results if r["source"] == src]
        n_ok     = sum(1 for r in subset if r["correct"])
        acc      = n_ok / len(subset) if subset else 0.0
        print(f"  {src:12}  {n_ok}/{len(subset)} correct  ({acc*100:.1f}%)")

    # Breakdown by expected route
    sep("-")
    print("BREAKDOWN BY EXPECTED ROUTE")
    sep("-")
    for route in ("local", "api"):
        subset = [r for r in results if r["expected_route"] == route]
        n_ok   = sum(1 for r in subset if r["correct"])
        acc    = n_ok / len(subset) if subset else 0.0
        print(f"  expected={route:5}  {n_ok}/{len(subset)} correct  ({acc*100:.1f}%)")

    return mets, misclassified


# ---------------------------------------------------------------------------
# RouterCalibration against real evidence files
# ---------------------------------------------------------------------------

def run_calibration_scan():
    sep()
    print("\nROUTER CALIBRATION: scanning real evidence files")
    print(f"Results dir: {RESULTS_DIR}")
    sep("-")

    cal = RouterCalibration()

    # Count evidence files first
    evidence_files = list(RESULTS_DIR.rglob("evidence*.json"))
    print(f"Found {len(evidence_files)} evidence file(s)")

    if not evidence_files:
        print("  No evidence files found — calibration not possible yet.")
        return None

    # Show a few representative paths
    print("\nSample files:")
    for ef in sorted(evidence_files)[:6]:
        rel = ef.relative_to(RESULTS_DIR)
        print(f"  {rel}")
    if len(evidence_files) > 6:
        print(f"  ... ({len(evidence_files) - 6} more)")

    calibration = cal.calibrate_from_results(RESULTS_DIR)

    print(f"\nTotal missions parsed : {calibration.get('total_missions', 0)}")
    print(f"Overall pass rate     : {calibration.get('overall_pass_rate', 0):.1%}")

    by_complexity = calibration.get("by_complexity", {})
    if by_complexity:
        print("\nBy complexity level:")
        for level in ("trivial", "simple", "medium", "complex", "novel"):
            d = by_complexity.get(level)
            if d:
                print(f"  {level:8}  count={d['count']:3d}  pass_rate={d['pass_rate']:.1%}  "
                      f"avg_score={d.get('avg_score', 0):.3f}")

    by_language = calibration.get("by_language", {})
    if by_language:
        print("\nBy language:")
        for lang, d in sorted(by_language.items(), key=lambda x: -x[1]["count"]):
            print(f"  {lang:12}  count={d['count']:3d}  pass_rate={d['pass_rate']:.1%}")

    by_goal_type = calibration.get("by_goal_type", {})
    if by_goal_type:
        print("\nBy goal type:")
        for gt, d in sorted(by_goal_type.items(), key=lambda x: -x[1]["count"]):
            print(f"  {gt:20}  count={d['count']:3d}  pass_rate={d['pass_rate']:.1%}")

    # Compute optimal threshold from real data
    optimal = cal.optimal_threshold(calibration, target_cost_reduction=0.40)
    print(f"\nOptimal threshold (from evidence data): {optimal:.2f}")
    print(f"Configured threshold (router.yaml)    : {THRESHOLD:.2f}")
    print(f"Threshold delta                        : {abs(optimal - THRESHOLD):.2f}")

    # Re-run scorer WITH calibration data against measured entries
    sep()
    print("\nSCORER WITH CALIBRATION DATA (evidence-backed)")
    sep("-")
    print("  NOTE: FAIL missions in results store final_score=0.0.")
    print("  RouterCalibration maps score 0.0 → 'trivial' level, contaminating")
    print("  the by_complexity stats.  The calibration adjustment may shift scores")
    print("  downward for medium/complex tasks, worsening FN rate on API tasks.")
    print()
    entries = load_measured_entries(DATASET_PATH)
    scorer_cal = ComplexityScorer(calibration_data=calibration)
    cal_results: list[dict] = []
    for entry in entries:
        assessment = scorer_cal.assess(entry["task"], language=entry.get("language", "python"))
        predicted  = predict_route(assessment.score, THRESHOLD)
        cal_results.append({
            "id":              entry["id"],
            "expected_route":  entry["expected_route"],
            "predicted_route": predicted,
            "correct":         predicted == entry["expected_route"],
            "score":           assessment.score,
            "level":           assessment.level,
            "signals":         assessment.signals,
        })

    cm_cal   = confusion_matrix(cal_results)
    mets_cal = metrics_from_cm(cm_cal)
    n_changed = sum(1 for r, rc in zip([e["expected_route"] for e in entries], cal_results)
                    if r != rc["predicted_route"])
    print(f"  Accuracy  (with calibration): {mets_cal['accuracy']:.4f}  ({mets_cal['accuracy']*100:.1f}%)")
    print(f"  Changed predictions          : {n_changed}")
    if mets_cal["accuracy"] < 0.85:
        print("  VERDICT: calibration data degrades heuristic accuracy —")
        print("           current evidence files are not suitable for scorer calibration.")
        print("           Use heuristics-only scorer (ComplexityScorer()) for G8.")

    return calibration, mets_cal


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mets, misclassified = validate_scorer()
    cal_result = run_calibration_scan()

    sep()
    print("\nSUMMARY")
    sep("=")
    print(f"  Measured entries             : 29 (12 g5 + 17 g7)")
    print(f"  Threshold                    : {THRESHOLD}")
    print(f"  Accuracy  (heuristics only)  : {mets['accuracy']*100:.1f}%")
    print(f"  Precision                    : {mets['precision']*100:.1f}%")
    print(f"  Recall                       : {mets['recall']*100:.1f}%")
    print(f"  F1 score                     : {mets['f1']*100:.1f}%")
    print(f"  Misclassifications           : {len(misclassified)}")
    if cal_result:
        _, mets_cal = cal_result
        print(f"  Accuracy  (with calibration) : {mets_cal['accuracy']*100:.1f}%")
    gate_status = "PASS" if mets["accuracy"] >= 0.85 else "FAIL"
    print(f"\n  G8 SCORER GATE (>=85%)       : {gate_status}")
    sep()
