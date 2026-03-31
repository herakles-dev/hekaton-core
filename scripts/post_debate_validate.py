#!/usr/bin/env python3
"""
Post-Debate Symbol Validation — automated G3 hallucination scoring.

Takes a debate evidence JSON (produced by adversarial_loop_gh200.py --save-sitrep
or its auto-saved evidence_*.json), extracts the approved Sapper artifact, runs
validate_symbols.py against the target binary, and appends a "symbol_validation"
key to the evidence JSON with FPR/TPR/precision metrics.

Usage:
    # Validate evidence file against /usr/bin/curl (default):
    python scripts/post_debate_validate.py results/g3/evidence_20260318T120000Z.json

    # Validate against a different binary:
    python scripts/post_debate_validate.py results/g3/evidence.json --binary /usr/bin/wget

    # Validate a --save-sitrep JSON instead of an evidence JSON:
    python scripts/post_debate_validate.py results/g3/sitrep_gh200.json

    # Dry run (don't modify the JSON, just print scorecard):
    python scripts/post_debate_validate.py results/g3/evidence.json --dry-run

Exit codes:
    0 — all G3 symbol criteria pass (FPR < 20% AND >= 3 real symbols)
    1 — one or more G3 symbol criteria fail
    2 — usage error (missing file, bad JSON, etc.)
"""

import argparse
import json
import sys
from pathlib import Path

# Resolve validate_symbols relative to this script
_SCRIPT_DIR = Path(__file__).resolve().parent
_VALIDATE_SYMBOLS = _SCRIPT_DIR / "validate_symbols.py"

try:
    from validate_symbols import validate
except ImportError:
    print(f"ERROR: Cannot import validate_symbols from {_SCRIPT_DIR}", file=sys.stderr)
    sys.exit(2)


def extract_sapper_text(evidence: dict) -> str:
    """Extract the best available Sapper artifact text from evidence JSON.

    Checks keys in priority order:
      1. approved_artifact  (primary — the Auditor-approved Sapper output)
      2. raw_transcript     (fallback — full debate transcript)
    """
    text = evidence.get("approved_artifact", "")
    if text and text.strip():
        return text

    text = evidence.get("raw_transcript", "")
    if text and text.strip():
        return text

    return ""


def print_scorecard(result: dict) -> None:
    """Print a human-readable G3 symbol validation scorecard."""
    gt = result["ground_truth_count"]
    real = result["real_symbols_mentioned"]
    halluc = result["hallucinated_symbols"]
    total = result["total_symbols_mentioned"]
    tpr = result["tpr"]
    fpr = result["fpr_hallucination_rate"]
    precision = result["precision"]
    fpr_pass = result["g3_fpr_pass"]
    min_real_pass = result["g3_min_real_symbols_pass"]

    print()
    print("=== G3 Symbol Validation ===")
    print(f"Real symbols cited: {real}/{gt} (TPR: {tpr:.1%})")

    fpr_status = "PASS" if fpr_pass else "FAIL"
    fpr_detail = f" <- {fpr_status} (threshold: <20%)"
    print(f"Hallucinated symbols: {halluc}/{total} cited (FPR: {fpr:.1%}){fpr_detail}")

    print(f"Precision: {precision:.1%}")

    c1_status = "PASS" if min_real_pass else "FAIL"
    print(f"G3 Criterion C1 (>=3 real symbols): {c1_status}")

    c2_status = "PASS" if fpr_pass else "FAIL"
    print(f"G3 Criterion C2 (FPR < 20%): {c2_status}")

    if result.get("real_symbol_list"):
        syms = result["real_symbol_list"][:15]
        print(f"\nReal matches ({len(result['real_symbol_list'])} total): {', '.join(syms)}")
        if len(result["real_symbol_list"]) > 15:
            print(f"  ... and {len(result['real_symbol_list']) - 15} more")

    if result.get("hallucinated_symbol_list"):
        syms = result["hallucinated_symbol_list"][:15]
        print(f"\nHallucinated ({len(result['hallucinated_symbol_list'])} total): {', '.join(syms)}")
        if len(result["hallucinated_symbol_list"]) > 15:
            print(f"  ... and {len(result['hallucinated_symbol_list']) - 15} more")

    print()
    overall = "PASS" if (fpr_pass and min_real_pass) else "FAIL"
    print(f"G3 Symbol Validation Overall: {overall}")
    print()


def main():
    parser = argparse.ArgumentParser(
        description="Post-debate symbol validation for G3 gate scoring",
        epilog="Reads evidence JSON from adversarial_loop_gh200.py, validates Sapper "
               "output against real binary symbols, appends metrics to the JSON.",
    )
    parser.add_argument(
        "evidence_json",
        help="Path to evidence JSON file (evidence_*.json or --save-sitrep output)",
    )
    parser.add_argument(
        "--binary", "-b",
        default="/usr/bin/curl",
        help="Path to ELF binary for ground truth symbols (default: /usr/bin/curl)",
    )
    parser.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Print scorecard but do not modify the evidence JSON",
    )
    parser.add_argument(
        "--quiet", "-q",
        action="store_true",
        help="Suppress scorecard output (just set exit code)",
    )
    args = parser.parse_args()

    # Load evidence JSON
    evidence_path = Path(args.evidence_json)
    if not evidence_path.exists():
        print(f"ERROR: Evidence file not found: {evidence_path}", file=sys.stderr)
        sys.exit(2)

    try:
        evidence = json.loads(evidence_path.read_text())
    except json.JSONDecodeError as e:
        print(f"ERROR: Invalid JSON in {evidence_path}: {e}", file=sys.stderr)
        sys.exit(2)

    # Extract Sapper text
    sapper_text = extract_sapper_text(evidence)
    if not sapper_text:
        print("ERROR: No approved_artifact or raw_transcript found in evidence JSON",
              file=sys.stderr)
        print("  Available keys:", sorted(evidence.keys()), file=sys.stderr)
        sys.exit(2)

    # Check binary exists
    binary_path = Path(args.binary)
    if not binary_path.exists():
        print(f"ERROR: Binary not found: {binary_path}", file=sys.stderr)
        print("  If running on Hetzner (not GH200), the binary must be locally available.",
              file=sys.stderr)
        sys.exit(2)

    # Run symbol validation
    result = validate(str(binary_path), sapper_text)

    # Print scorecard
    if not args.quiet:
        print_scorecard(result)

    # Append to evidence JSON (unless dry-run)
    if not args.dry_run:
        evidence["symbol_validation"] = {
            "binary": str(binary_path),
            "ground_truth_count": result["ground_truth_count"],
            "real_symbols_mentioned": result["real_symbols_mentioned"],
            "hallucinated_symbols": result["hallucinated_symbols"],
            "total_symbols_mentioned": result["total_symbols_mentioned"],
            "tpr": result["tpr"],
            "precision": result["precision"],
            "fpr_hallucination_rate": result["fpr_hallucination_rate"],
            "g3_fpr_pass": result["g3_fpr_pass"],
            "g3_min_real_symbols_pass": result["g3_min_real_symbols_pass"],
            "real_symbol_list": result["real_symbol_list"],
            "hallucinated_symbol_list": result["hallucinated_symbol_list"],
        }
        evidence_path.write_text(json.dumps(evidence, indent=2))
        if not args.quiet:
            print(f"Symbol validation appended to: {evidence_path}")

    # Exit code: 0 if all G3 symbol criteria pass, 1 if any fail
    all_pass = result["g3_fpr_pass"] and result["g3_min_real_symbols_pass"]
    sys.exit(0 if all_pass else 1)


if __name__ == "__main__":
    main()
