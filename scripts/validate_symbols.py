#!/usr/bin/env python3
"""
Symbol Table Validator — objective hallucination metric for G3.

Compares Sapper output text against ground truth symbols (from nm -D)
to compute:
  - TPR (True Positive Rate): fraction of real symbols mentioned by Sapper
  - FPR (False Positive Rate): fraction of symbols Sapper mentions that don't exist
  - Precision: real symbols / all symbols mentioned
  - Hallucination rate: 1 - Precision (G3 criterion: < 20%)

Usage:
    # From ground truth binary + Sapper output file:
    python scripts/validate_symbols.py /usr/bin/curl --sapper-output sitrep.txt

    # From ground truth binary + inline text:
    python scripts/validate_symbols.py /usr/bin/curl --text "The binary uses curl_easy_init..."

    # JSON output for automated scoring:
    python scripts/validate_symbols.py /usr/bin/curl --sapper-output sitrep.txt --json
"""
import subprocess
import re
import sys
import json
import argparse
from pathlib import Path


def get_ground_truth_symbols(binary_path: str) -> set[str]:
    """Extract all symbol names from nm -D (without version suffixes)."""
    try:
        r = subprocess.run(["nm", "-D", binary_path], capture_output=True, text=True, timeout=10)
        symbols = set()
        for line in r.stdout.strip().splitlines():
            parts = line.split()
            if parts:
                raw = parts[-1]
                # Strip version suffix like @GLIBC_2.2.5 or @CURL_OPENSSL_4
                name = raw.split("@")[0]
                symbols.add(name)
        return symbols
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return set()


def get_strings_ground_truth(binary_path: str) -> set[str]:
    """Get notable string literals from the binary for cross-reference."""
    try:
        r = subprocess.run(["strings", "-n", "8", binary_path], capture_output=True, text=True, timeout=10)
        return set(r.stdout.strip().splitlines())
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return set()


# Patterns that look like symbol/function names in LLM output
SYMBOL_PATTERN = re.compile(r'\b([a-zA-Z_][a-zA-Z0-9_]{2,})\b')

# Common English words to exclude from symbol matching
COMMON_WORDS = {
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "been", "have", "has", "had", "will", "would", "could", "should", "may",
    "might", "shall", "can", "not", "but", "its", "all", "each", "which",
    "their", "there", "these", "those", "when", "where", "how", "what", "who",
    "also", "more", "some", "any", "into", "than", "then", "them", "they",
    "very", "just", "only", "other", "such", "much", "most", "about", "over",
    "after", "before", "between", "under", "again", "further", "once",
    "binary", "function", "symbol", "analysis", "code", "data", "type",
    "file", "string", "output", "input", "error", "return", "value",
    "call", "library", "method", "class", "struct", "enum", "void",
    "char", "int", "long", "float", "double", "size", "buffer",
    "pointer", "memory", "stack", "heap", "address", "offset",
    "program", "process", "thread", "system", "target", "section",
    "header", "table", "entry", "name", "path", "format", "protocol",
    "request", "response", "connection", "server", "client", "handle",
    "option", "config", "setting", "flag", "parameter", "argument",
    "true", "false", "null", "none", "import", "export",
    "used", "uses", "using", "performs", "provides", "implements",
    "indicates", "contains", "includes", "follows", "related",
}


def extract_mentioned_symbols(text: str, ground_truth: set[str]) -> tuple[set[str], set[str]]:
    """Extract symbol-like tokens from Sapper output.

    Returns (real_symbols_mentioned, hallucinated_symbols_mentioned).
    Only counts tokens that look like C/system function names (contain underscore
    or match known symbol patterns), excluding common English words.
    """
    candidates = set(SYMBOL_PATTERN.findall(text))

    # Filter: only keep things that look like real symbol names
    # (contain underscore, or are in all lowercase with 3+ chars that match a known pattern)
    symbol_like = set()
    for c in candidates:
        c_lower = c.lower()
        if c_lower in COMMON_WORDS:
            continue
        if len(c) < 3:
            continue
        # Must contain underscore OR be a known ground truth symbol
        if "_" in c or c in ground_truth:
            symbol_like.append(c) if False else symbol_like.add(c)

    real = symbol_like & ground_truth
    hallucinated = symbol_like - ground_truth

    return real, hallucinated


def validate(binary_path: str, sapper_text: str) -> dict:
    """Run full validation. Returns scoring dict."""
    ground_truth = get_ground_truth_symbols(binary_path)
    real_mentioned, hallucinated = extract_mentioned_symbols(sapper_text, ground_truth)

    total_mentioned = len(real_mentioned) + len(hallucinated)

    tpr = len(real_mentioned) / len(ground_truth) if ground_truth else 0.0
    precision = len(real_mentioned) / total_mentioned if total_mentioned > 0 else 0.0
    fpr = len(hallucinated) / total_mentioned if total_mentioned > 0 else 0.0

    return {
        "ground_truth_count": len(ground_truth),
        "real_symbols_mentioned": len(real_mentioned),
        "hallucinated_symbols": len(hallucinated),
        "total_symbols_mentioned": total_mentioned,
        "tpr": round(tpr, 4),
        "precision": round(precision, 4),
        "fpr_hallucination_rate": round(fpr, 4),
        "g3_fpr_pass": fpr < 0.20,
        "g3_min_real_symbols_pass": len(real_mentioned) >= 3,
        "real_symbol_list": sorted(real_mentioned),
        "hallucinated_symbol_list": sorted(hallucinated),
    }


def main():
    parser = argparse.ArgumentParser(description="Validate Sapper output against binary symbols")
    parser.add_argument("binary", help="Path to ELF binary (ground truth)")
    parser.add_argument("--sapper-output", help="Path to file containing Sapper output text")
    parser.add_argument("--text", help="Inline Sapper output text")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()

    if args.sapper_output:
        sapper_text = Path(args.sapper_output).read_text()
    elif args.text:
        sapper_text = args.text
    else:
        print("Error: provide --sapper-output or --text", file=sys.stderr)
        sys.exit(1)

    result = validate(args.binary, sapper_text)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Ground truth symbols: {result['ground_truth_count']}")
        print(f"Real symbols mentioned: {result['real_symbols_mentioned']}")
        print(f"Hallucinated symbols: {result['hallucinated_symbols']}")
        print(f"TPR (coverage): {result['tpr']:.1%}")
        print(f"Precision: {result['precision']:.1%}")
        print(f"Hallucination rate (FPR): {result['fpr_hallucination_rate']:.1%}")
        print()
        if result['g3_fpr_pass']:
            print("G3 FPR criterion: PASS (< 20%)")
        else:
            print(f"G3 FPR criterion: FAIL ({result['fpr_hallucination_rate']:.1%} >= 20%)")
        if result['g3_min_real_symbols_pass']:
            print(f"G3 real symbols criterion: PASS (≥ 3 real symbols)")
        else:
            print(f"G3 real symbols criterion: FAIL (< 3 real symbols)")

        if result['hallucinated_symbol_list']:
            print(f"\nHallucinated: {', '.join(result['hallucinated_symbol_list'][:20])}")
        if result['real_symbol_list']:
            print(f"\nReal matches: {', '.join(result['real_symbol_list'][:20])}")


if __name__ == "__main__":
    main()
