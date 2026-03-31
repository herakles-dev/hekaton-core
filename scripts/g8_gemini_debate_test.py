#!/usr/bin/env python3
"""
g8_gemini_debate_test.py — Gemini Format Compliance Test for War Room Debate Loop

Validates that gemini/gemini-2.5-flash follows the EXACT structured output format
required by the Hekaton War Room Sapper and Auditor personas, before spending $10-12
on a full GH200 G8 validation run.

Test flow:
  1. Call Gemini with the ACTUAL Sapper system prompt + a factorial coding task
  2. Parse Sapper response using production parse_verdict.parse_sapper_verdict()
  3. Feed Sapper output to Gemini with the ACTUAL Auditor system prompt
  4. Parse Auditor response using production parse_verdict.parse_auditor_verdict()
  5. Report: per-field format compliance, latency, token counts, estimated cost

Usage:
    cp .env.example .env && source .env  # see .env.example
    python3 scripts/g8_gemini_debate_test.py

Environment:
    GEMINI_API_KEY  — required
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

# ── Path setup ────────────────────────────────────────────────────────────────

_HEKATON_ROOT = Path(__file__).parents[1]
_AGENTS_DIR   = _HEKATON_ROOT / "war-room-gh200" / "agents"

# ── Imports ───────────────────────────────────────────────────────────────────

try:
    from parse_verdict import parse_sapper_verdict, parse_auditor_verdict, is_pass
except ImportError as e:
    print(f"FATAL: cannot import parse_verdict — {e}")
    sys.exit(1)

try:
    from router.litellm_bridge import api_completion, validate_env, is_available
except ImportError as e:
    print(f"FATAL: cannot import router.litellm_bridge — {e}")
    sys.exit(1)

# ── Constants ─────────────────────────────────────────────────────────────────

MODEL = "gemini/gemini-2.5-flash"

# Gemini 2.5 Flash pricing (as of 2026-03, per 1M tokens)
# Input: $0.075/M  Output: $0.30/M
# NOTE: Gemini 2.5 Flash uses internal "thinking tokens" that consume from the max_tokens
# budget before visible output begins.  With max_tokens=512 the Auditor output is truncated
# to a partial REASONING sentence with no VERDICT or SCORE.
# Required minimums validated empirically:
#   Sapper:  max_tokens=3000  (multi-file code output can be long)
#   Auditor: max_tokens=1024  (thinking consumes ~500 tokens; verdict block fits in ~100)
COST_INPUT_PER_M  = 0.075
COST_OUTPUT_PER_M = 0.30

# Validated minimum max_tokens for Gemini 2.5 Flash per persona.
# Gemini 2.5 Flash spends "thinking tokens" (invisible) before visible output.
# Thinking token consumption scales with prompt size (~600-1000 for typical War Room prompts).
# Validated empirically: with a long Sapper artifact in Auditor's context, 1024 is still
# sufficient only with a short Sapper output. With a large Sapper artifact (1800+ chars),
# the Auditor prompt is richer and thinking uses ~975 tokens — leaving almost nothing
# for the verdict block.  Use 2048 as the safe minimum for Auditor in production.
GEMINI_FLASH_MIN_TOKENS = {
    "sapper":  3000,
    "auditor": 2048,   # safe floor: ~1000 thinking + ~200 verdict block + margin
}

TASK = (
    "Write a Python function `factorial(n: int) -> int` that computes the factorial "
    "of a non-negative integer n. Include pytest tests covering: n=0, n=1, n=5, n=10, "
    "and a negative-input case that raises ValueError."
)

SAPPER_USER_PROMPT = (
    "C2 Directive (Round 1):\n\n"
    f"TASK: {TASK}\n\n"
    "SUCCESS_CRITERIA: All tests pass; handles edge cases (0, 1, negative); "
    "no external imports beyond pytest.\n\n"
    "Produce your full artifact now."
)

# Simulated execution result fed to Auditor (since we're not actually running the sandbox here)
MOCK_EXECUTION_RESULT = (
    "=== SANDBOX EXECUTION RESULT ===\n"
    "Exit code: 0\n"
    "stdout:\n"
    "  collected 5 items\n"
    "  tests/test_factorial.py::test_zero PASSED\n"
    "  tests/test_factorial.py::test_one PASSED\n"
    "  tests/test_factorial.py::test_five PASSED\n"
    "  tests/test_factorial.py::test_ten PASSED\n"
    "  tests/test_factorial.py::test_negative PASSED\n"
    "  5 passed in 0.03s\n"
    "stderr: (empty)\n"
    "=================================\n"
)

# ── Prompt Loader ─────────────────────────────────────────────────────────────

def load_system_prompt(persona: str) -> str:
    """Load system prompt from war-room-gh200/agents/{persona}.md (v1 prompt files)."""
    prompt_file = _AGENTS_DIR / f"{persona.lower()}.md"
    if not prompt_file.exists():
        raise FileNotFoundError(f"Prompt file not found: {prompt_file}")
    content = prompt_file.read_text(encoding="utf-8")
    # Strip markdown front matter if present (v2 prompts have YAML header)
    # v1 files (sapper.md, auditor.md) start with "# The Sapper..." — no stripping needed
    return content.strip()


# ── Sapper Format Checks ──────────────────────────────────────────────────────

def check_sapper_compliance(text: str, parsed: dict) -> dict[str, bool]:
    """
    Check each required field in Sapper output.
    Returns a dict of field_name -> bool (True = compliant).
    """
    checks = {}

    # 1. VERDICT keyword present and is PASS/REVISED/FAIL
    checks["verdict_keyword"]  = parsed["verdict"] in ("PASS", "REVISED", "FAIL")

    # 2. Has at least one code block (``` ... ```)
    checks["has_code_block"] = bool(re.search(r"```[\s\S]+?```", text))

    # 3. Multi-file format: has --- path: ... --- separators
    checks["has_file_separators"] = bool(
        re.search(r"---\s*(?:path|file)\s*:\s*.+\s*---", text, re.IGNORECASE)
    )

    # 4. Parsed files dict is non-empty (production parser found file blocks)
    checks["files_parsed"] = len(parsed["files"]) >= 1

    # 5. Has at least one Python function definition in the artifact
    checks["has_function_def"] = "def " in parsed["artifact"]

    # 6. TEST command is present
    checks["has_test_cmd"] = parsed["test_cmd"] is not None

    # 7. CHANGES line is present
    checks["has_changes"] = parsed["changes"] is not None

    # 8. No parse failure
    checks["no_parse_failure"] = not parsed["parse_failed"]

    return checks


# ── Auditor Format Checks ─────────────────────────────────────────────────────

def check_auditor_compliance(text: str, parsed: dict) -> dict[str, bool]:
    """
    Check each required field in Auditor output.
    Returns a dict of field_name -> bool (True = compliant).
    """
    checks = {}

    # 1. REASONING line is the first substantive content
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    first_line_key = lines[0].upper() if lines else ""
    checks["reasoning_is_first"] = first_line_key.startswith("REASONING")

    # 2. REASONING field was parsed
    checks["reasoning_parsed"] = parsed["reasoning"] is not None and len(parsed["reasoning"]) > 10

    # 3. VERDICT keyword is PASS or FAIL (not UNKNOWN)
    checks["verdict_keyword"] = parsed["verdict"] in ("PASS", "FAIL")

    # 4. SCORE is present (not inferred)
    checks["score_present"] = not parsed.get("score_inferred", True)

    # 5. Score is in valid range
    score = parsed.get("score", -1.0)
    checks["score_in_range"] = 0.0 <= score <= 1.0

    # 6. Score is a two-decimal float (formatting check)
    score_match = re.search(r"SCORE\s*:\s*([0-9]*\.?[0-9]+)", text, re.IGNORECASE)
    if score_match:
        score_str = score_match.group(1)
        checks["score_two_decimal"] = "." in score_str and len(score_str.split(".")[1]) <= 2
    else:
        checks["score_two_decimal"] = False

    # 7. If FAIL verdict: REASON is present
    if parsed["verdict"] == "FAIL":
        checks["fail_has_reason"] = parsed["reason"] is not None
        required_fix_match = re.search(r"REQUIRED_FIX\s*:\s*(.+)", text, re.IGNORECASE)
        checks["fail_has_required_fix"] = bool(required_fix_match)
    else:
        # PASS verdict: REASON/REQUIRED_FIX should NOT be present (no extra fields)
        checks["pass_no_extra_fields"] = "REQUIRED_FIX" not in text.upper()

    # 8. No preamble before REASONING (first token of output should be REASONING)
    checks["no_preamble"] = first_line_key.startswith("REASONING")

    # 9. Output is not truncated mid-sentence (Gemini 2.5 Flash thinking-token issue:
    #    with max_tokens < ~1024, thinking consumes the budget leaving only a partial
    #    REASONING sentence with no VERDICT/SCORE — detectable by checking output length
    #    AND verdict/score absence together)
    checks["not_truncated"] = not (
        len(text) < 200
        and parsed["verdict"] == "UNKNOWN"
        and parsed.get("score_inferred", True)
    )

    return checks


# ── Reporting ─────────────────────────────────────────────────────────────────

def _compliance_table(checks: dict[str, bool], title: str) -> str:
    lines = [f"\n  {title}"]
    lines.append("  " + "-" * 50)
    all_pass = True
    for field, ok in checks.items():
        status = "PASS" if ok else "FAIL"
        if not ok:
            all_pass = False
        lines.append(f"  {'[OK]' if ok else '[X] '} {field:<35} {status}")
    lines.append("  " + "-" * 50)
    lines.append(f"  OVERALL: {'ALL FIELDS COMPLIANT' if all_pass else 'FORMAT VIOLATIONS FOUND'}")
    return "\n".join(lines)


def cost_estimate(prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens / 1_000_000 * COST_INPUT_PER_M +
            completion_tokens / 1_000_000 * COST_OUTPUT_PER_M)


# ── Main Test ─────────────────────────────────────────────────────────────────

async def run_test() -> int:
    """
    Run the two-call Gemini debate format test.
    Returns 0 on full compliance, 1 on any format violation.
    """
    print("=" * 70)
    print(" Hekaton G8 — Gemini Debate Format Compliance Test")
    print(f" Model: {MODEL}")
    print(f" Task: {TASK[:80]}...")
    print("=" * 70)

    # ── Pre-flight ───────────────────────────────────────────────────────────

    if not is_available():
        print("\nFATAL: litellm is not installed.")
        return 1

    if not validate_env(MODEL):
        print("\nFATAL: GEMINI_API_KEY is not set. Run: cp .env.example .env && source .env  # see .env.example
        return 1

    sapper_system  = load_system_prompt("sapper")
    auditor_system = load_system_prompt("auditor")

    print(f"\n[OK] System prompts loaded:")
    print(f"     sapper.md  : {len(sapper_system):,} chars")
    print(f"     auditor.md : {len(auditor_system):,} chars")

    total_cost    = 0.0
    total_tokens  = {"prompt": 0, "completion": 0}
    exit_code     = 0

    # ── CALL 1: Sapper ───────────────────────────────────────────────────────

    print("\n" + "─" * 70)
    print(" CALL 1: Sapper — generate code artifact")
    print("─" * 70)

    sapper_messages = [
        {"role": "system", "content": sapper_system},
        {"role": "user",   "content": SAPPER_USER_PROMPT},
    ]

    t0 = time.perf_counter()
    try:
        sapper_result = await api_completion(
            model_id    = MODEL,
            messages    = sapper_messages,
            max_tokens  = 3000,
            temperature = 0.3,    # lower temp for structured output compliance
            timeout     = 90.0,
            persona     = "sapper",
        )
    except Exception as exc:
        print(f"\nFATAL: Sapper call failed — {exc}")
        return 1

    sapper_latency = (time.perf_counter() - t0) * 1000
    sapper_text    = sapper_result["content"]

    pt = sapper_result["prompt_tokens"]
    ct = sapper_result["completion_tokens"]
    total_tokens["prompt"]     += pt
    total_tokens["completion"] += ct
    call_cost = cost_estimate(pt, ct)
    total_cost += call_cost

    print(f"  Latency    : {sapper_latency:.0f} ms")
    print(f"  Tokens     : {pt} prompt + {ct} completion = {pt+ct} total")
    print(f"  Est. cost  : ${call_cost:.5f}")
    print(f"\n  Raw output ({len(sapper_text)} chars):")
    print("  " + "-" * 60)
    # Print first 120 chars of each line, capped at 25 lines
    for i, line in enumerate(sapper_text.splitlines()):
        if i >= 25:
            print(f"  ... [{len(sapper_text.splitlines()) - 25} more lines]")
            break
        print(f"  {line[:120]}")
    print("  " + "-" * 60)

    # Parse with production parser
    sapper_parsed = parse_sapper_verdict(sapper_text)
    sapper_checks = check_sapper_compliance(sapper_text, sapper_parsed)

    print(_compliance_table(sapper_checks, "Sapper Format Compliance"))

    print(f"\n  Parsed fields:")
    print(f"    verdict    : {sapper_parsed['verdict']}")
    print(f"    files      : {list(sapper_parsed['files'].keys())}")
    print(f"    test_cmd   : {sapper_parsed['test_cmd']}")
    print(f"    setup_cmd  : {sapper_parsed['setup_cmd']}")
    print(f"    changes    : {sapper_parsed['changes']}")
    print(f"    parse_failed: {sapper_parsed['parse_failed']}")

    if not all(sapper_checks.values()):
        exit_code = 1
        print("\n  [!] Sapper format violations detected — see PROMPT FIXES section below.")

    # ── CALL 2: Auditor ──────────────────────────────────────────────────────

    print("\n" + "─" * 70)
    print(" CALL 2: Auditor — review Sapper artifact + simulated execution results")
    print("─" * 70)

    # Build the Auditor user message exactly as the production loop does:
    # task + Sapper code + execution results
    auditor_user = (
        f"TASK: {TASK}\n\n"
        "SUCCESS_CRITERIA: All tests pass; handles edge cases (0, 1, negative); "
        "no external imports beyond pytest.\n\n"
        "=== SAPPER ARTIFACT ===\n"
        f"{sapper_text}\n"
        "=== END SAPPER ARTIFACT ===\n\n"
        f"{MOCK_EXECUTION_RESULT}\n"
        "Review the artifact AND execution results. Issue your verdict now."
    )

    auditor_messages = [
        {"role": "system", "content": auditor_system},
        {"role": "user",   "content": auditor_user},
    ]

    t0 = time.perf_counter()
    try:
        auditor_result = await api_completion(
            model_id    = MODEL,
            messages    = auditor_messages,
            max_tokens  = GEMINI_FLASH_MIN_TOKENS["auditor"],   # 1024 — thinking eats ~500
            temperature = 0.2,    # very low temp — Auditor must be deterministic
            timeout     = 60.0,
            persona     = "auditor",
        )
    except Exception as exc:
        print(f"\nFATAL: Auditor call failed — {exc}")
        return 1

    auditor_latency = (time.perf_counter() - t0) * 1000
    auditor_text    = auditor_result["content"]

    pt = auditor_result["prompt_tokens"]
    ct = auditor_result["completion_tokens"]
    total_tokens["prompt"]     += pt
    total_tokens["completion"] += ct
    call_cost = cost_estimate(pt, ct)
    total_cost += call_cost

    print(f"  Latency    : {auditor_latency:.0f} ms")
    print(f"  Tokens     : {pt} prompt + {ct} completion = {pt+ct} total")
    print(f"  Est. cost  : ${call_cost:.5f}")
    print(f"\n  Raw output ({len(auditor_text)} chars):")
    print("  " + "-" * 60)
    for i, line in enumerate(auditor_text.splitlines()):
        if i >= 20:
            print(f"  ... [{len(auditor_text.splitlines()) - 20} more lines]")
            break
        print(f"  {line}")
    print("  " + "-" * 60)

    # Parse with production parser
    auditor_parsed = parse_auditor_verdict(auditor_text)
    auditor_checks = check_auditor_compliance(auditor_text, auditor_parsed)

    print(_compliance_table(auditor_checks, "Auditor Format Compliance"))

    print(f"\n  Parsed fields:")
    print(f"    verdict        : {auditor_parsed['verdict']}")
    print(f"    score          : {auditor_parsed['score']}")
    print(f"    score_inferred : {auditor_parsed.get('score_inferred', '?')}")
    print(f"    reason         : {auditor_parsed['reason']}")
    print(f"    reasoning      : {str(auditor_parsed['reasoning'])[:120] if auditor_parsed['reasoning'] else None}")
    print(f"    is_pass()      : {is_pass(auditor_parsed)}")

    if not all(auditor_checks.values()):
        exit_code = 1
        print("\n  [!] Auditor format violations detected — see PROMPT FIXES section below.")

    # ── Summary ──────────────────────────────────────────────────────────────

    print("\n" + "=" * 70)
    print(" SUMMARY")
    print("=" * 70)

    sapper_ok  = all(sapper_checks.values())
    auditor_ok = all(auditor_checks.values())

    print(f"\n  Sapper compliance  : {'PASS (all fields)' if sapper_ok  else 'FAIL — violations found'}")
    print(f"  Auditor compliance : {'PASS (all fields)' if auditor_ok else 'FAIL — violations found'}")

    print(f"\n  Call 1 (Sapper)  : {sapper_latency:.0f} ms")
    print(f"  Call 2 (Auditor) : {auditor_latency:.0f} ms")
    print(f"  Total latency    : {sapper_latency + auditor_latency:.0f} ms")

    print(f"\n  Total tokens  : {total_tokens['prompt']} prompt + "
          f"{total_tokens['completion']} completion = "
          f"{sum(total_tokens.values())} total")
    print(f"  Total cost    : ${total_cost:.5f} (at Gemini 2.5 Flash rates)")
    print(f"  Per-debate cost (2 calls) estimate: ${total_cost:.4f}")

    # ── Prompt Fix Recommendations ────────────────────────────────────────────

    failed_sapper  = [k for k, v in sapper_checks.items()  if not v]
    failed_auditor = [k for k, v in auditor_checks.items() if not v]

    if failed_sapper or failed_auditor:
        print("\n" + "=" * 70)
        print(" PROMPT FIX RECOMMENDATIONS")
        print("=" * 70)

        if failed_sapper:
            print("\n  Sapper failures:", failed_sapper)

            if "has_file_separators" in failed_sapper or "files_parsed" in failed_sapper:
                print("""
  FIX A — Multi-file separators not detected.
    Gemini may be wrapping the path markers in markdown or changing the format.
    Add this EXPLICIT reminder at the top of the Sapper system prompt:

      CRITICAL FORMAT RULE:
      Your output MUST start with EXACTLY:
          VERDICT: PASS
          --- path: src/<filename>.py ---
          <file content>
          --- path: tests/test_<filename>.py ---
          <test content>
          --- end files ---
          TEST: python -m pytest tests/ -v
          CHANGES: <one sentence>

      Do NOT use any markdown, code fences, or preamble.
      The literal strings "--- path:" and "--- end files ---" are required.
""")

            if "has_test_cmd" in failed_sapper:
                print("""
  FIX B — TEST command missing.
    Reinforce in the Sapper prompt:
      "TEST: line is MANDATORY. Without it, the sandbox cannot run your tests."
""")

            if "has_changes" in failed_sapper:
                print("""
  FIX C — CHANGES line missing.
    Reinforce: "CHANGES: line is REQUIRED on every submission, including round 1."
    Example addition to prompt: "CHANGES: Initial implementation."
""")

            if "has_code_block" in failed_sapper:
                print("""
  FIX D — No code block found.
    This may mean Gemini used an unexpected format entirely.
    Check the raw output above. The --- path: --- format does not use ``` fences,
    but the single-artifact fallback does. Verify which format Gemini attempted.
""")

        if failed_auditor:
            print("\n  Auditor failures:", failed_auditor)

            if "reasoning_is_first" in failed_auditor or "no_preamble" in failed_auditor:
                print("""
  FIX E — REASONING is not the first line (preamble detected).
    Gemini often adds "Sure, here is my verdict:" or similar preamble.
    Add to Auditor prompt:

      ABSOLUTE REQUIREMENT: Your response MUST begin with the literal word REASONING:
      No preamble. No "Here is my verdict." No "Based on the evidence..."
      The VERY FIRST CHARACTER of your output must be 'R' (of REASONING:).
""")

            if "score_present" in failed_auditor or "score_two_decimal" in failed_auditor:
                print("""
  FIX F — SCORE missing or malformatted.
    Reinforce: "SCORE: is MANDATORY. It must be a two-decimal float, e.g. 0.85"
    Add an example: "SCORE: 0.85 (NOT '0.8', NOT 'score: high', MUST be a decimal)"
""")

            if "verdict_keyword" in failed_auditor:
                print("""
  FIX G — VERDICT keyword not detected or invalid.
    Gemini must output EXACTLY "VERDICT: PASS" or "VERDICT: FAIL" — no other values.
    Reinforce: "VERDICT must be EXACTLY one of: PASS or FAIL (uppercase, no other text)"
""")

            if "not_truncated" in failed_auditor:
                print("""
  FIX H — Output truncated (Gemini 2.5 Flash thinking-token budget issue).
    Gemini 2.5 Flash uses internal "thinking tokens" that consume from max_tokens
    BEFORE visible output begins. With max_tokens=512, ~500 tokens are consumed by
    thinking, leaving only enough budget for a partial REASONING line — VERDICT and
    SCORE never appear.

    REQUIRED: Set max_tokens >= 2048 for the Auditor persona when using Gemini 2.5 Flash.
    Thinking token consumption scales with prompt complexity.  With a large Sapper
    artifact in the Auditor's context, ~975 tokens are consumed by thinking before
    any visible output — leaving only ~50 visible tokens at max_tokens=1024.

    VALIDATED safe floor: max_tokens=2048 (thinking ~1000 + verdict block ~200 + margin).

    In litellm_bridge.py / router.yaml: add a per-model min-token floor:
        auditor_max_tokens:
          "gemini/gemini-2.5-flash": 2048
          "gemini/gemini-2.5-pro":   2048
          local: 512   # local models don't have thinking token overhead
""")

    else:
        print("\n  No format violations — Gemini is ready for G8 GH200 validation.")
        print("  The model correctly follows both Sapper and Auditor output contracts.")
        print(f"\n  Estimated cost per full 5-round mission (10 Sapper+Auditor calls):")
        print(f"    ${total_cost * 5:.4f} (rough upper bound, fewer rounds if PASS early)")

    print("\n" + "=" * 70)
    return exit_code


def main() -> None:
    """Entry point — runs the async test and exits with appropriate code."""
    rc = asyncio.run(run_test())
    sys.exit(rc)


if __name__ == "__main__":
    main()
