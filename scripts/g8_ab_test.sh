#!/usr/bin/env bash
# G8 A/B Test: Router vs No-Router comparison
# ============================================
# Runs N missions with the hybrid router (Arm B), then N missions without (Arm A).
# Compares PASS rate, latency, rounds, and estimated API cost.
#
# Usage:
#   g8_ab_test.sh [--missions N] [--vllm-host HOST] [--output-dir DIR]
#                 [--strategy STRATEGY] [--dry-run]
#
# Options:
#   --missions N      Missions per arm (default: 10)
#   --vllm-host HOST  vLLM API host (default: localhost)
#   --output-dir DIR  Results root (default: results/g8)
#   --strategy S      Router strategy: confidence-first | cost-first | quality-first
#                     (default: confidence-first)
#   --dry-run         Print commands without executing
#
# Exit codes:
#   0  Both arms completed; comparison written to output-dir/g8_comparison.json
#   1  Aborted (3 consecutive failures) or missing dependencies

set -uo pipefail

# ── Defaults ──────────────────────────────────────────────────────────────────

MISSIONS=10
VLLM_HOST="localhost"
OUTPUT_DIR="results/g8"
STRATEGY="confidence-first"
DRY_RUN=false

# Mission timeout seconds
MISSION_TIMEOUT=300

# Stagger between missions (prevents GPU contention)
STAGGER_SECS=30

# Abort threshold
ABORT_CONSEC_FAIL=3

# ── Mission goals (rotated modulo N) ─────────────────────────────────────────

GOALS=(
    "Build a Flask REST API with /health endpoint, SQLite, and pytest tests"
    "Build a CLI calculator with argparse and unittest"
    "Build a Python Markdown-to-HTML converter with tests"
    "Build a FastAPI WebSocket echo server with tests"
    "Build a Python key-value store with TTL and pytest tests"
)
GOALS_COUNT=${#GOALS[@]}

# ── Parse arguments ───────────────────────────────────────────────────────────

while [[ $# -gt 0 ]]; do
    case "$1" in
        --missions)
            MISSIONS="${2:?--missions requires a value}"
            shift 2
            ;;
        --vllm-host)
            VLLM_HOST="${2:?--vllm-host requires a value}"
            shift 2
            ;;
        --output-dir)
            OUTPUT_DIR="${2:?--output-dir requires a value}"
            shift 2
            ;;
        --strategy)
            STRATEGY="${2:?--strategy requires a value}"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=true
            shift
            ;;
        -h|--help)
            sed -n '/^# Usage:/,/^[^#]/p' "$0" | head -20
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

# ── Locate project root ───────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEKATON_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LOOP_SCRIPT="$HEKATON_ROOT/scripts/war-room-mock/adversarial_loop_gh200.py"
ROUTER_CONFIG="$HEKATON_ROOT/config/router.yaml"

# Resolve output dir relative to project root if not absolute
if [[ "$OUTPUT_DIR" != /* ]]; then
    OUTPUT_DIR="$HEKATON_ROOT/$OUTPUT_DIR"
fi

# ── Preflight checks ──────────────────────────────────────────────────────────

echo "=== G8 A/B Test: Router vs No-Router ==="
echo "  Missions per arm : $MISSIONS"
echo "  vLLM host        : $VLLM_HOST"
echo "  Output dir       : $OUTPUT_DIR"
echo "  Strategy         : $STRATEGY"
echo "  Dry-run          : $DRY_RUN"
echo "  Started          : $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo ""

if [[ "$DRY_RUN" == "false" ]]; then
    if [[ ! -f "$LOOP_SCRIPT" ]]; then
        echo "ERROR: adversarial_loop_gh200.py not found at: $LOOP_SCRIPT" >&2
        exit 1
    fi
    if ! command -v python3 &>/dev/null; then
        echo "ERROR: python3 not found in PATH" >&2
        exit 1
    fi
    if [[ ! -f "$ROUTER_CONFIG" ]]; then
        echo "WARN: router.yaml not found at $ROUTER_CONFIG — router will use defaults"
    fi
fi

mkdir -p "$OUTPUT_DIR/baseline" "$OUTPUT_DIR/router"

# ── Helper: run one mission ────────────────────────────────────────────────────
#
# run_mission <arm> <mission_index> <goal>
#   arm = "baseline" | "router"
#   mission_index = 1-based integer
#   goal = task string
#
# Returns 0 on PASS (exit code 0 from loop script), 1 on FAIL/timeout.

run_mission() {
    local arm="$1"
    local idx="$2"
    local goal="$3"

    local arm_dir="$OUTPUT_DIR/$arm"
    local mission_id
    mission_id="g8-$(date -u +%Y%m%d)-${arm}-$(printf '%02d' "$idx")"

    local cmd=(
        python3 "$LOOP_SCRIPT"
        --task "$goal"
        --vllm-host "$VLLM_HOST"
        --output-dir "$arm_dir"
        --max-rounds 5
        # prompt engine is on by default (Sprint 10+); omit --no-prompt-engine to keep it active
    )

    if [[ "$arm" == "router" ]]; then
        cmd+=(--router)
        if [[ -f "$ROUTER_CONFIG" ]]; then
            cmd+=(--router-config "$ROUTER_CONFIG")
        fi
    fi

    if [[ "$DRY_RUN" == "true" ]]; then
        echo "  [DRY-RUN] ${cmd[*]}"
        return 0
    fi

    local log_file="$arm_dir/mission_${idx}.log"
    local start_ts
    start_ts=$(date +%s)

    echo "  Running: mission $idx/$MISSIONS | arm=$arm | goal=${goal:0:60}..."

    # Run with timeout; capture exit code without set -e killing us
    local exit_code=0
    timeout "$MISSION_TIMEOUT" "${cmd[@]}" >"$log_file" 2>&1 || exit_code=$?

    local end_ts
    end_ts=$(date +%s)
    local elapsed=$(( end_ts - start_ts ))

    if [[ $exit_code -eq 0 ]]; then
        echo "  -> PASS  (${elapsed}s)"
    elif [[ $exit_code -eq 124 ]]; then
        echo "  -> TIMEOUT (${elapsed}s > ${MISSION_TIMEOUT}s)"
        # Write a sentinel so compare_results can count it as FAIL
        echo '{"timed_out":true}' >> "$log_file"
    else
        echo "  -> FAIL  (exit=$exit_code, ${elapsed}s)"
    fi

    return $exit_code
}

# ── Helper: run an arm ────────────────────────────────────────────────────────
#
# run_arm <arm>  →  populates $OUTPUT_DIR/<arm>/
# Sets ARM_PASS_COUNT and ARM_TOTAL_COUNT globals on return.

ARM_PASS_COUNT=0
ARM_TOTAL_COUNT=0

run_arm() {
    local arm="$1"
    local consec_fail=0
    local pass_count=0
    local aborted=false

    echo ""
    echo "=== ARM: $arm ==="

    for (( i=1; i<=MISSIONS; i++ )); do
        local goal_idx=$(( (i - 1) % GOALS_COUNT ))
        local goal="${GOALS[$goal_idx]}"

        if run_mission "$arm" "$i" "$goal"; then
            (( pass_count++ )) || true
            consec_fail=0
        else
            (( consec_fail++ )) || true
            if (( consec_fail >= ABORT_CONSEC_FAIL )); then
                echo ""
                echo "ABORT: $ABORT_CONSEC_FAIL consecutive failures in arm=$arm at mission $i"
                echo "       Partial results saved to $OUTPUT_DIR/$arm/"
                aborted=true
                break
            fi
        fi

        # Stagger between missions (skip after last)
        if (( i < MISSIONS )) && [[ "$aborted" == "false" ]] && [[ "$DRY_RUN" == "false" ]]; then
            echo "  Staggering ${STAGGER_SECS}s..."
            sleep "$STAGGER_SECS"
        fi
    done

    ARM_PASS_COUNT=$pass_count
    ARM_TOTAL_COUNT=$(( MISSIONS ))   # full count even if aborted (compare reflects actual)

    echo ""
    echo "  Arm summary: pass=$pass_count / $MISSIONS"

    if [[ "$aborted" == "true" ]]; then
        return 1
    fi
    return 0
}

# ── Run Arm A: baseline (no router) ───────────────────────────────────────────

BASELINE_PASS=0
BASELINE_TOTAL=$MISSIONS

if ! run_arm "baseline"; then
    echo "WARN: Baseline arm aborted early. Continuing to router arm..."
    BASELINE_PASS=$ARM_PASS_COUNT
    BASELINE_TOTAL=$MISSIONS
else
    BASELINE_PASS=$ARM_PASS_COUNT
fi

# ── Run Arm B: router ─────────────────────────────────────────────────────────

ROUTER_PASS=0
ROUTER_TOTAL=$MISSIONS

if ! run_arm "router"; then
    echo "WARN: Router arm aborted early."
    ROUTER_PASS=$ARM_PASS_COUNT
    ROUTER_TOTAL=$MISSIONS
else
    ROUTER_PASS=$ARM_PASS_COUNT
fi

# ── Compare results via embedded Python helper ────────────────────────────────

echo ""
echo "=== COMPARING RESULTS ==="

COMPARE_OUTPUT="$OUTPUT_DIR/g8_comparison.json"

if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY-RUN] Would run compare_results.py on $OUTPUT_DIR"
    echo "[DRY-RUN] Output: $COMPARE_OUTPUT"
    exit 0
fi

python3 - <<PYTHON_EOF
"""
compare_results.py (embedded)
Parses all evidence JSON files from baseline/ and router/ arms,
computes PASS rate, avg rounds, avg latency, API calls, and cost delta.
Writes structured comparison to $COMPARE_OUTPUT and prints summary table.
"""
import json
import os
import sys
import glob
from pathlib import Path
from datetime import datetime, timezone

OUTPUT_DIR = "${OUTPUT_DIR}"
COMPARE_OUTPUT = "${COMPARE_OUTPUT}"
BASELINE_DIR = os.path.join(OUTPUT_DIR, "baseline")
ROUTER_DIR   = os.path.join(OUTPUT_DIR, "router")


def load_evidence_files(arm_dir: str) -> list[dict]:
    """Collect all evidence_*.json files from arm_dir (recursively)."""
    pattern = os.path.join(arm_dir, "**", "evidence_*.json")
    files = sorted(glob.glob(pattern, recursive=True))
    records = []
    for f in files:
        try:
            with open(f) as fh:
                data = json.load(fh)
            data["_source_file"] = f
            records.append(data)
        except (json.JSONDecodeError, OSError) as e:
            print(f"  WARN: Could not read {f}: {e}", file=sys.stderr)
    return records


def arm_stats(records: list[dict]) -> dict:
    """Compute aggregate stats for one arm."""
    if not records:
        return {
            "missions": 0,
            "pass_count": 0,
            "fail_count": 0,
            "pass_rate": 0.0,
            "avg_rounds": None,
            "avg_latency_ms": None,
            "api_calls": 0,
            "estimated_cost_usd": 0.0,
            "missions_detail": [],
        }

    pass_count = 0
    rounds_list = []
    latency_list = []
    api_calls_total = 0
    cost_total = 0.0
    detail = []

    for rec in records:
        verdict = rec.get("final_verdict", "FAIL")
        if verdict == "PASS":
            pass_count += 1

        rounds = rec.get("rounds_taken")
        if rounds is not None:
            rounds_list.append(rounds)

        latency = rec.get("total_ms")
        if latency is not None:
            latency_list.append(latency)

        # Router metadata (present when --router flag was used)
        router_meta = rec.get("router_metadata", {}) or {}
        api_calls_total += router_meta.get("api_calls", 0)
        cost_total += router_meta.get("estimated_cost_usd", 0.0)

        detail.append({
            "mission_id": rec.get("mission_id", "?"),
            "task": (rec.get("task") or "")[:80],
            "verdict": verdict,
            "score": rec.get("final_score"),
            "rounds": rounds,
            "total_ms": latency,
            "api_calls": router_meta.get("api_calls", 0),
            "cost_usd": router_meta.get("estimated_cost_usd", 0.0),
        })

    n = len(records)
    return {
        "missions": n,
        "pass_count": pass_count,
        "fail_count": n - pass_count,
        "pass_rate": round(pass_count / n, 4) if n else 0.0,
        "avg_rounds": round(sum(rounds_list) / len(rounds_list), 2) if rounds_list else None,
        "avg_latency_ms": round(sum(latency_list) / len(latency_list), 1) if latency_list else None,
        "api_calls": api_calls_total,
        "estimated_cost_usd": round(cost_total, 4),
        "missions_detail": detail,
    }


def pass_rate_delta(router_rate: float, baseline_rate: float) -> float:
    """Signed delta in percentage points."""
    return round((router_rate - baseline_rate) * 100, 2)


def cost_reduction_pct(router_cost: float, baseline_cost: float) -> float | None:
    """Percentage cost reduction (positive = savings).  None if baseline cost is zero."""
    if baseline_cost == 0.0:
        return None
    return round((1.0 - router_cost / baseline_cost) * 100, 2)


def g8_verdict(pass_rate_pct_delta: float, cost_pct_reduction: float | None) -> str:
    """G8 gate criteria: >=85% routing accuracy implied by PASS delta, >=40% cost reduction."""
    # Proxy: treat pass_rate improvement >=0 as accuracy gate not violated
    # True routing accuracy requires the calibration dataset (separate step).
    accuracy_ok = pass_rate_pct_delta >= -5.0  # tolerate up to -5pp (not a regression)
    cost_ok = cost_pct_reduction is not None and cost_pct_reduction >= 40.0

    if accuracy_ok and cost_ok:
        return "LIKELY_PASS — delta OK, cost reduction >= 40%"
    elif accuracy_ok and cost_pct_reduction is None:
        return "PARTIAL — delta OK, cost tracking unavailable (all local?)"
    elif accuracy_ok:
        return f"PARTIAL — delta OK, but cost reduction {cost_pct_reduction:.1f}% < 40%"
    else:
        return f"LIKELY_FAIL — pass rate regression {pass_rate_pct_delta:+.1f}pp"


# ── Main ──────────────────────────────────────────────────────────────────────

baseline_records = load_evidence_files(BASELINE_DIR)
router_records   = load_evidence_files(ROUTER_DIR)

if not baseline_records:
    print("WARN: No evidence files found in baseline/. Stats will be empty.", file=sys.stderr)
if not router_records:
    print("WARN: No evidence files found in router/. Stats will be empty.", file=sys.stderr)

b = arm_stats(baseline_records)
r = arm_stats(router_records)

delta_pp    = pass_rate_delta(r["pass_rate"], b["pass_rate"])
cost_red    = cost_reduction_pct(r["estimated_cost_usd"], b["estimated_cost_usd"])
verdict_str = g8_verdict(delta_pp, cost_red)

comparison = {
    "generated_at": datetime.now(timezone.utc).isoformat(),
    "gate": "G8",
    "strategy": "${STRATEGY}",
    "baseline": b,
    "router": r,
    "delta": {
        "pass_rate_pp": delta_pp,
        "avg_rounds_diff": (
            round(r["avg_rounds"] - b["avg_rounds"], 2)
            if r["avg_rounds"] is not None and b["avg_rounds"] is not None
            else None
        ),
        "avg_latency_ms_diff": (
            round(r["avg_latency_ms"] - b["avg_latency_ms"], 1)
            if r["avg_latency_ms"] is not None and b["avg_latency_ms"] is not None
            else None
        ),
        "cost_reduction_pct": cost_red,
        "api_calls_router": r["api_calls"],
    },
    "g8_preliminary_verdict": verdict_str,
}

# Write JSON
Path(COMPARE_OUTPUT).write_text(json.dumps(comparison, indent=2))
print(f"Comparison written to: {COMPARE_OUTPUT}")

# ── Print summary table ───────────────────────────────────────────────────────

W = 58
print()
print("=" * W)
print(f"  G8 A/B COMPARISON SUMMARY  (strategy: ${STRATEGY})")
print("=" * W)
print(f"  {'Metric':<28}  {'Baseline':>10}  {'Router':>10}  {'Delta':>8}")
print(f"  {'-'*28}  {'-'*10}  {'-'*10}  {'-'*8}")

def fmt(val, fmt_str="{}", suffix=""):
    if val is None:
        return "    N/A"
    return fmt_str.format(val) + suffix

b_pct = f"{b['pass_rate']*100:.1f}%"
r_pct = f"{r['pass_rate']*100:.1f}%"
d_pct = f"{delta_pp:+.1f}pp"

print(f"  {'PASS rate':<28}  {b_pct:>10}  {r_pct:>10}  {d_pct:>8}")
print(f"  {'Missions (evidence files)':<28}  {b['missions']:>10}  {r['missions']:>10}  {'':>8}")
print(f"  {'PASS count':<28}  {b['pass_count']:>10}  {r['pass_count']:>10}  {'':>8}")

avg_r_b = fmt(b["avg_rounds"], "{:.2f}")
avg_r_r = fmt(r["avg_rounds"], "{:.2f}")
avg_r_d = fmt(
    comparison["delta"]["avg_rounds_diff"],
    "{:+.2f}"
)
print(f"  {'Avg rounds per mission':<28}  {avg_r_b:>10}  {avg_r_r:>10}  {avg_r_d:>8}")

avg_l_b = fmt(b["avg_latency_ms"], "{:.0f}", "ms")
avg_l_r = fmt(r["avg_latency_ms"], "{:.0f}", "ms")
avg_l_d = fmt(
    comparison["delta"]["avg_latency_ms_diff"],
    "{:+.0f}", "ms"
)
print(f"  {'Avg latency per mission':<28}  {avg_l_b:>10}  {avg_l_r:>10}  {avg_l_d:>8}")

b_cost = f"\${b['estimated_cost_usd']:.4f}"
r_cost = f"\${r['estimated_cost_usd']:.4f}"
d_cost = fmt(cost_red, "{:.1f}", "%") if cost_red is not None else "   N/A"
print(f"  {'Est. API cost (USD)':<28}  {b_cost:>10}  {r_cost:>10}  {d_cost:>8}")

print(f"  {'API calls (router escalations)':<28}  {'N/A':>10}  {r['api_calls']:>10}  {'':>8}")
print("=" * W)
print(f"  G8 preliminary verdict: {verdict_str}")
print("=" * W)
print()
print("  Full calibration accuracy requires:")
print("    python3 war-room-gh200/router/calibrate.py --dataset results/calibration_dataset.json")
print()
PYTHON_EOF

echo ""
echo "=== G8 A/B TEST COMPLETE ==="
echo "  Baseline: $BASELINE_PASS / $BASELINE_TOTAL PASS"
echo "  Router  : $ROUTER_PASS / $ROUTER_TOTAL PASS"
echo "  Comparison: $COMPARE_OUTPUT"
echo "  Finished : $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo ""
echo "  Next: /hekaton-gate review g8"
