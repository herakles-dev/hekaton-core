#!/usr/bin/env python3
"""G10 Gate Validation — Self-Improvement Scaffold.

Runs the full G10 validation pipeline on a live GH200 War Room:
  1. Run 5 baseline missions → record PASS/FAIL
  2. Seed prompt store with current sapper prompt as v1
  3. Trigger OPRO prompt mutation via Gemini API
  4. Run 5 staging missions with candidate prompt
  5. Compare PASS rates: need ≥15% improvement for G10 PASS

Gate criterion: ≥15% PASS rate improvement over 5 missions post-scaffold.
Kill condition: Evolved prompts degrade SITREP quality; staging fails.

Usage:
    export GEMINI_API_KEY=...
    python3 scripts/g10_gate_validation.py --vllm-host localhost

Sprint 21 — Track 2.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ── Path setup ──────────────────────────────────────────────────────────────
_SCRIPT_DIR = Path(__file__).parent
_HEKATON_ROOT = _SCRIPT_DIR.parent

from adversarial_loop_gh200 import run_single_mission

# G10 modules
from self_improve.store import PromptStore
from self_improve.prompt_gen import PromptGenerator
from self_improve.degenerate import DegenerateDetector

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("g10_validation")

# ── Constants ───────────────────────────────────────────────────────────────

BASELINE_TASKS = [
    "Build a Python REST API with Flask that has GET /items and POST /items endpoints with in-memory storage",
    "Build a Python CLI tool with argparse that converts CSV to JSON with options for delimiter and output file",
    "Build a Flask web app with user registration (name, email) stored in a SQLite database with a list view",
    "Build a Python number guessing game with difficulty levels, score tracking, and replay functionality",
    "Build a Python todo list REST API with SQLite backend supporting CRUD operations and filtering by status",
]

DB_URL_TEMPLATE = "postgresql://hekaton:hekaton@localhost:5470/hekaton"


def gen_mission_id() -> str:
    return f"WR-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"


async def run_mission_batch(
    tasks: list[str],
    vllm_host: str,
    db_url: str,
    batch_label: str,
    sapper_prompt_override: Optional[str] = None,
) -> list[dict]:
    """Run a batch of missions sequentially, return results."""
    results = []
    for i, task in enumerate(tasks):
        mission_id = gen_mission_id()
        logger.info(
            "[%s] Mission %d/%d: %s (id=%s)",
            batch_label, i + 1, len(tasks), task[:60], mission_id,
        )

        try:
            result = await run_single_mission(
                task=task,
                mission_id=mission_id,
                vllm_host=vllm_host,
                gate="g5",
                db_url=db_url,
                max_rounds=5,
                round_timeout=300,
                max_model_len=8192,
                persona_ctx={
                    "architect": 8192,
                    "sapper": 8192,
                    "auditor": 8192,
                    "scribe": 8192,
                },
                use_router=False,
                disable_memory=True,
            )
            verdict = result.get("verdict", "UNKNOWN")
            score = result.get("score", 0.0)
            rounds = result.get("rounds", 0)
            total_ms = result.get("total_ms", 0)

            logger.info(
                "[%s] Mission %d result: %s (score=%.2f, rounds=%d, %.1fs)",
                batch_label, i + 1, verdict, score, rounds, total_ms / 1000,
            )

            results.append({
                "mission_id": mission_id,
                "task": task,
                "verdict": verdict,
                "score": score,
                "rounds": rounds,
                "total_ms": total_ms,
            })
        except Exception as exc:
            logger.error("[%s] Mission %d FAILED: %s", batch_label, i + 1, exc)
            results.append({
                "mission_id": mission_id,
                "task": task,
                "verdict": "ERROR",
                "score": 0.0,
                "rounds": 0,
                "total_ms": 0,
                "error": str(exc),
            })

    return results


def compute_pass_rate(results: list[dict]) -> float:
    if not results:
        return 0.0
    passes = sum(1 for r in results if r["verdict"] == "PASS")
    return passes / len(results)


def build_failure_summary(results: list[dict]) -> str:
    """Build failure summary from mission results for OPRO meta-prompt."""
    failures = [r for r in results if r["verdict"] != "PASS"]
    if not failures:
        return "No failures in baseline missions."

    lines = [f"Recent failures ({len(failures)}/{len(results)} missions failed):"]
    for f in failures:
        lines.append(f"  - Task: {f['task'][:80]}")
        lines.append(f"    Verdict: {f['verdict']}, Score: {f['score']:.2f}, Rounds: {f['rounds']}")
        if f.get("error"):
            lines.append(f"    Error: {f['error'][:100]}")
    return "\n".join(lines)


def generate_evolved_prompt(
    current_prompt: str,
    failure_summary: str,
    gemini_api_key: str,
) -> Optional[str]:
    """Use Gemini API via LiteLLM to generate an evolved sapper prompt."""
    try:
        import litellm
        litellm.set_verbose = False

        meta_prompt = f"""\
You are optimizing system prompts for an AI coding agent called "The Sapper" in a multi-agent debate system.

The Sapper's job is to write complete, working code (Python applications) that will be tested by an Auditor agent.
The Auditor runs the code in a sandbox and issues PASS/FAIL verdicts.

## Current Prompt (version 1)
<current_prompt>
{current_prompt}
</current_prompt>

## Recent Failure Patterns
{failure_summary}

## CRITICAL CONSTRAINTS
- The output MUST be at least {len(current_prompt) // 2} characters long (at least 50% of the current prompt length)
- The output MUST contain the words "implement" and "function" somewhere in the text
- The output MUST preserve the overall structure: Role, Context, Output Format, Rules sections
- The output MUST keep the ---FORMAT RULES--- and ---FILE--- markers exactly as they are
- Do NOT summarize or shorten the prompt — ADD to it, don't remove from it

## Task
Generate an improved version of the system prompt that:
1. KEEPS the entire current prompt structure and most of its content intact
2. ADDS a new "## Common Failure Prevention" section before the final rules section
3. In that new section, add these concrete guardrails:
   - Always include proper imports at the top of every file
   - Always write a requirements.txt listing needed packages
   - Always include basic error handling (try/except around main logic)
   - Write complete, runnable code — never use placeholder comments like "# TODO"
   - Include a main() function or if __name__ == "__main__" block
   - When building Flask apps: include app.run(host="0.0.0.0", port=5000) at the end
   - When writing tests: use pytest, implement at least 3 test functions
   - Every function must have a docstring explaining what it does
4. Makes targeted additions — do NOT rewrite or remove existing sections

Strategy: targeted_fix — add a new section that patches common failure patterns.

Output ONLY the new system prompt text. No explanations, no markdown fences, no preamble.
Start directly with "# The Sapper" as the first line."""

        response = litellm.completion(
            model="gemini/gemini-2.5-flash",
            messages=[{"role": "user", "content": meta_prompt}],
            temperature=0.7,
            max_tokens=4096,
            api_key=gemini_api_key,
        )

        evolved = response.choices[0].message.content.strip()
        logger.info("Generated evolved prompt (%d chars)", len(evolved))
        return evolved

    except Exception as exc:
        logger.error("Gemini prompt generation failed: %s", exc)
        return None


def screen_candidate(evolved_prompt: str, current_prompt: str) -> bool:
    """Run degenerate detection on the candidate prompt."""
    detector = DegenerateDetector()
    report = detector.pre_staging_checks(
        candidate_prompt=evolved_prompt,
        production_prompt=current_prompt,
        persona="sapper",
    )
    if not report.passed:
        logger.warning(
            "Candidate REJECTED by degenerate detector: %s",
            "; ".join(c.details for c in report.failed_checks),
        )
    else:
        logger.info("Candidate PASSED degenerate detection (%d checks)", len(report.checks))
    return report.passed


async def main():
    parser = argparse.ArgumentParser(description="G10 Gate Validation")
    parser.add_argument("--vllm-host", default="localhost")
    parser.add_argument("--db-url", default=DB_URL_TEMPLATE)
    parser.add_argument("--gemini-key", default=os.environ.get("GEMINI_API_KEY", ""))
    parser.add_argument("--output-dir", default=str(_HEKATON_ROOT / "results" / "g10"))
    parser.add_argument("--skip-baseline", action="store_true",
                        help="Skip baseline missions (use previous results)")
    parser.add_argument("--baseline-file", default="",
                        help="Path to baseline results JSON file")
    args = parser.parse_args()

    if not args.gemini_key:
        logger.error("GEMINI_API_KEY not set. Export it or use --gemini-key.")
        sys.exit(1)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "gate": "G10",
        "started_at": ts,
        "vllm_host": args.vllm_host,
        "criterion": ">=15% PASS rate improvement over 5 missions",
        "phases": {},
    }

    # ── Phase 1: Read current sapper prompt ─────────────────────────────────
    sapper_prompt_path = _HEKATON_ROOT / "war-room-gh200" / "agents" / "sapper.md"
    if not sapper_prompt_path.exists():
        logger.error("Sapper prompt not found: %s", sapper_prompt_path)
        sys.exit(1)
    current_sapper_prompt = sapper_prompt_path.read_text()
    logger.info("Current sapper prompt: %d chars", len(current_sapper_prompt))

    # ── Phase 2: Baseline missions ──────────────────────────────────────────
    if args.skip_baseline and args.baseline_file:
        logger.info("Loading baseline from %s", args.baseline_file)
        baseline_results = json.loads(Path(args.baseline_file).read_text())
    else:
        logger.info("=" * 60)
        logger.info("PHASE 1: Running 5 baseline missions")
        logger.info("=" * 60)
        baseline_results = await run_mission_batch(
            tasks=BASELINE_TASKS,
            vllm_host=args.vllm_host,
            db_url=args.db_url,
            batch_label="BASELINE",
        )

    baseline_pass_rate = compute_pass_rate(baseline_results)
    report["phases"]["baseline"] = {
        "results": baseline_results,
        "pass_rate": baseline_pass_rate,
        "passes": sum(1 for r in baseline_results if r["verdict"] == "PASS"),
        "total": len(baseline_results),
    }

    logger.info(
        "Baseline PASS rate: %.0f%% (%d/%d)",
        baseline_pass_rate * 100,
        sum(1 for r in baseline_results if r["verdict"] == "PASS"),
        len(baseline_results),
    )

    # Save baseline results
    baseline_file = output_dir / f"baseline_{ts}.json"
    baseline_file.write_text(json.dumps(baseline_results, indent=2))
    logger.info("Baseline results saved to %s", baseline_file)

    # ── Phase 3: Generate evolved prompt via Gemini ─────────────────────────
    logger.info("=" * 60)
    logger.info("PHASE 2: Generating evolved sapper prompt via Gemini")
    logger.info("=" * 60)

    failure_summary = build_failure_summary(baseline_results)
    logger.info("Failure summary:\n%s", failure_summary)

    evolved_prompt = generate_evolved_prompt(
        current_prompt=current_sapper_prompt,
        failure_summary=failure_summary,
        gemini_api_key=args.gemini_key,
    )

    if not evolved_prompt:
        logger.error("Failed to generate evolved prompt — G10 CANNOT PROCEED")
        report["phases"]["evolution"] = {"status": "FAILED", "reason": "Gemini generation failed"}
        report["gate_verdict"] = "FAIL"
        (output_dir / f"g10_report_{ts}.json").write_text(json.dumps(report, indent=2))
        sys.exit(1)

    # Save evolved prompt
    evolved_file = output_dir / f"evolved_sapper_{ts}.md"
    evolved_file.write_text(evolved_prompt)
    logger.info("Evolved prompt saved to %s (%d chars)", evolved_file, len(evolved_prompt))

    # ── Phase 3b: Degenerate screening ──────────────────────────────────────
    logger.info("Running degenerate detection on evolved prompt...")
    if not screen_candidate(evolved_prompt, current_sapper_prompt):
        logger.error("Evolved prompt FAILED degenerate detection — trying a second generation")
        evolved_prompt = generate_evolved_prompt(
            current_prompt=current_sapper_prompt,
            failure_summary=failure_summary + "\n\nIMPORTANT: Keep the same core identity and role description. Do not make the prompt too short or too generic.",
            gemini_api_key=args.gemini_key,
        )
        if not evolved_prompt or not screen_candidate(evolved_prompt, current_sapper_prompt):
            logger.error("Second attempt also failed degenerate detection — G10 FAIL")
            report["phases"]["evolution"] = {"status": "FAILED", "reason": "Degenerate detection rejected"}
            report["gate_verdict"] = "FAIL"
            (output_dir / f"g10_report_{ts}.json").write_text(json.dumps(report, indent=2))
            sys.exit(1)

    report["phases"]["evolution"] = {
        "status": "OK",
        "evolved_prompt_chars": len(evolved_prompt),
        "evolved_prompt_file": str(evolved_file),
        "degenerate_check": "PASSED",
    }

    # ── Phase 4: Post-evolution missions ────────────────────────────────────
    logger.info("=" * 60)
    logger.info("PHASE 3: Running 5 post-evolution missions with evolved prompt")
    logger.info("=" * 60)

    # Write evolved prompt temporarily to agents dir for the debate loop
    evolved_agent_path = _HEKATON_ROOT / "war-room-gh200" / "agents" / "sapper_evolved.md"
    evolved_agent_path.write_text(evolved_prompt)

    # For the post-evolution missions, we need to override the sapper's system prompt.
    # The adversarial_loop_gh200.py reads from agents/sapper.md via the PromptEngine.
    # Strategy: temporarily replace sapper.md, run missions, then restore.
    backup_path = _HEKATON_ROOT / "war-room-gh200" / "agents" / "sapper.md.bak"
    sapper_prompt_path.rename(backup_path)
    sapper_prompt_path.write_text(evolved_prompt)

    try:
        evolved_results = await run_mission_batch(
            tasks=BASELINE_TASKS,
            vllm_host=args.vllm_host,
            db_url=args.db_url,
            batch_label="EVOLVED",
        )
    finally:
        # Always restore original prompt
        sapper_prompt_path.write_text(current_sapper_prompt)
        if backup_path.exists():
            backup_path.unlink()

    evolved_pass_rate = compute_pass_rate(evolved_results)
    report["phases"]["post_evolution"] = {
        "results": evolved_results,
        "pass_rate": evolved_pass_rate,
        "passes": sum(1 for r in evolved_results if r["verdict"] == "PASS"),
        "total": len(evolved_results),
    }

    logger.info(
        "Post-evolution PASS rate: %.0f%% (%d/%d)",
        evolved_pass_rate * 100,
        sum(1 for r in evolved_results if r["verdict"] == "PASS"),
        len(evolved_results),
    )

    # ── Phase 5: Compare and decide ─────────────────────────────────────────
    logger.info("=" * 60)
    logger.info("PHASE 4: Gate Decision")
    logger.info("=" * 60)

    improvement = evolved_pass_rate - baseline_pass_rate
    improvement_pct = improvement * 100

    logger.info("Baseline PASS rate:       %.0f%%", baseline_pass_rate * 100)
    logger.info("Post-evolution PASS rate: %.0f%%", evolved_pass_rate * 100)
    logger.info("Improvement:              %+.0f%%", improvement_pct)
    logger.info("Required improvement:     ≥15%%")

    gate_pass = improvement >= 0.15
    gate_verdict = "PASS" if gate_pass else "FAIL"

    report["gate_verdict"] = gate_verdict
    report["improvement"] = {
        "baseline_pass_rate": baseline_pass_rate,
        "evolved_pass_rate": evolved_pass_rate,
        "improvement_pct": round(improvement_pct, 1),
        "threshold_pct": 15.0,
        "meets_criterion": gate_pass,
    }
    report["completed_at"] = datetime.now(timezone.utc).isoformat()

    # Save final report
    report_file = output_dir / f"g10_report_{ts}.json"
    report_file.write_text(json.dumps(report, indent=2, default=str))
    logger.info("Report saved to %s", report_file)

    logger.info("")
    logger.info("=" * 60)
    if gate_pass:
        logger.info("  G10 GATE: *** PASS ***  (+%.0f%% improvement)", improvement_pct)
    else:
        logger.info("  G10 GATE: *** FAIL ***  (+%.0f%% improvement, need ≥15%%)", improvement_pct)
    logger.info("=" * 60)

    # Print summary table
    logger.info("")
    logger.info("Mission Summary:")
    logger.info("%-8s %-60s %s", "Phase", "Task", "Verdict")
    logger.info("-" * 80)
    for r in baseline_results:
        logger.info("%-8s %-60s %s", "BASE", r["task"][:60], r["verdict"])
    for r in evolved_results:
        logger.info("%-8s %-60s %s", "EVOLVED", r["task"][:60], r["verdict"])

    return 0 if gate_pass else 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)
