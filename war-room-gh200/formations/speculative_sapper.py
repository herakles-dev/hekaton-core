"""Speculative dual-Sapper execution — parallel code generation on FAIL rounds.

When the Auditor issues a FAIL on round 2+, this module races two Sapper
instances in parallel using asyncio.gather:

  Primary Sapper (14B) — follows Auditor's REQUIRED_FIX literally
  Sapper_2 (7B)        — gets Reasoner's alternative approach emphasised

Zero extra wall-clock time: both LLM calls run concurrently.
The winner is determined by:
  1. First candidate that produces a PASS verdict (or valid files)
  2. Highest structural score when both produce output (more files + has tests)
  3. Fall back to primary raw output when both fail or raise

The module is intentionally side-effect-free: no ZMQ, no database writes.
All I/O is through the InferenceBackend.generate() protocol so it works
with mocks in tests and real vLLM in production.

Track 3 — speculative execution upgrade, Formation D.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from .actor import InferenceBackend

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Re-exported parser so callers import from one place
# ---------------------------------------------------------------------------

try:
    # Production: scripts/war-room-mock is on sys.path via conftest.py
    from parse_verdict import parse_sapper_verdict
except ImportError:
    # Fallback: inline minimal implementation so the module is importable
    # even when parse_verdict is not on sys.path (e.g. isolated import tests).
    import re as _re

    def parse_sapper_verdict(text: str) -> dict:  # type: ignore[misc]
        files: dict = {}
        _fb = _re.findall(
            r"(?:---\s*(?:path|file)\s*:\s*(.+?)\s*---"
            r"|###\s*FILE\s*:\s*(.+?))\s*\n(.*?)"
            r"(?=\n(?:---\s*(?:path|file)\s*:|###\s*FILE\s*:|--- end files ---|$))",
            text,
            _re.IGNORECASE | _re.DOTALL,
        )
        for op, np, content in _fb:
            path = (op or np).strip()
            files[path] = content.strip()
        vm = _re.search(r"VERDICT\s*:\s*(PASS|REVISED|FAIL|UNKNOWN)", text, _re.I)
        verdict = vm.group(1).upper() if vm else "UNKNOWN"
        return {
            "verdict": verdict,
            "artifact": text[:2000],
            "files": files,
            "changes": None,
            "test_cmd": None,
            "setup_cmd": None,
            "parse_failed": verdict == "UNKNOWN" and not files,
        }


# ---------------------------------------------------------------------------
# Scoring heuristic for untested candidates
# ---------------------------------------------------------------------------

def _structural_score(parsed: dict) -> int:
    """Score a parsed Sapper response by structural quality.

    Higher is better.  Used when both candidates produce output but sandbox
    testing is deferred (as per design — only test the best-looking one).

    Points:
      +1 per file delivered
      +2 if any file name contains "test"
      +1 if verdict is PASS or REVISED (not FAIL/UNKNOWN)
    """
    files = parsed.get("files", {})
    score = len(files)
    if any("test" in f.lower() for f in files):
        score += 2
    verdict = parsed.get("verdict", "UNKNOWN").upper()
    if verdict in ("PASS", "REVISED"):
        score += 1
    return score


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def speculative_sapper(
    backend: "InferenceBackend",
    task: str,
    conversation: list[str],
    primary_persona: str,
    primary_system_prompt: str,
    secondary_persona: str,
    secondary_system_prompt: str,
    round_n: int,
    round_timeout: int,
    events: list[dict],
) -> tuple[dict, str]:
    """Race two Sappers in parallel. Return (best_parsed, best_raw_output).

    This function is the single entry point for speculative execution.  It is
    called by ``_run_loop_producer`` on round 2+ when ``sapper_2`` is present
    in ``on_demand_ctx["persona_ports"]``.

    Parameters
    ----------
    backend:
        The InferenceBackend used for both generate() calls.
    task:
        Original task string (used only for logging here; already embedded in
        ``conversation``).
    conversation:
        Current debate conversation list (after FAIL feedback has been appended
        by the caller).  Passed verbatim to primary Sapper.
    primary_persona:
        Persona name of the primary (14B) Sapper.
    primary_system_prompt:
        System prompt for the primary Sapper.
    secondary_persona:
        Persona name of Sapper_2 (7B).
    secondary_system_prompt:
        System prompt for Sapper_2.
    round_n:
        Current debate round number (must be >= 2).
    round_timeout:
        Per-call timeout in seconds, applied to each backend.generate() call
        independently via asyncio.wait_for.
    events:
        Shared event list for the debate run — a ``speculative_sapper`` event
        is appended on completion.

    Returns
    -------
    (parsed_dict, raw_str)
        parsed_dict: output of parse_sapper_verdict on the winning candidate.
        raw_str:     the raw LLM string for the winning candidate.
    """
    if round_n < 2:
        raise ValueError(
            f"speculative_sapper() called on round {round_n} — "
            "only meaningful on round 2+ (FAIL context exists)"
        )

    user_msg_primary = "\n\n".join(conversation)
    user_msg_primary += "\n\nProduce your revised submission now."

    # Secondary Sapper gets the same context with a nudge to try an alternative
    secondary_conv = list(conversation)
    has_reasoning_advisory = any(
        "REASONING ADVISORY" in str(m) for m in secondary_conv
    )
    if has_reasoning_advisory:
        secondary_conv.append(
            "HINT: The previous attempt used the same approach and failed. "
            "Try a fundamentally different implementation strategy."
        )
    user_msg_secondary = "\n\n".join(secondary_conv)
    user_msg_secondary += "\n\nProduce your revised submission now."

    # Launch both concurrently
    async def _call_primary() -> str:
        return await asyncio.wait_for(
            backend.generate(primary_persona, primary_system_prompt, user_msg_primary),
            timeout=round_timeout,
        )

    async def _call_secondary() -> str:
        return await asyncio.wait_for(
            backend.generate(secondary_persona, secondary_system_prompt, user_msg_secondary),
            timeout=round_timeout,
        )

    t_start = time.perf_counter()
    results = await asyncio.gather(_call_primary(), _call_secondary(), return_exceptions=True)
    elapsed_ms = (time.perf_counter() - t_start) * 1000

    primary_result, secondary_result = results

    # Parse candidates — skip exceptions or empty outputs.
    # Use BaseException (not just Exception) so that CancelledError (which inherits
    # from BaseException directly in Python 3.8+) is also treated as a failure and
    # not accidentally stringified into a candidate payload.
    candidates: list[tuple[dict, str, str]] = []  # (parsed, raw, source_name)
    for result, source in (
        (primary_result, primary_persona),
        (secondary_result, secondary_persona),
    ):
        if isinstance(result, BaseException):
            logger.warning(
                "[speculative_sapper] %s raised %s: %s",
                source,
                type(result).__name__,
                result,
            )
            continue
        raw = str(result)
        parsed = parse_sapper_verdict(raw)
        # Accept any candidate that produced files or a non-empty artifact
        if parsed.get("files") or parsed.get("artifact"):
            candidates.append((parsed, raw, source))

    winner: str
    best_parsed: dict
    best_raw: str

    if not candidates:
        # Both failed entirely — return empty parsed dict and primary raw (even if exception).
        # Use BaseException so CancelledError is treated as a failure here too.
        winner = "none"
        primary_raw = "" if isinstance(primary_result, BaseException) else str(primary_result)
        best_parsed = parse_sapper_verdict(primary_raw) if primary_raw else {
            "verdict": "UNKNOWN",
            "artifact": "",
            "files": {},
            "changes": None,
            "test_cmd": None,
            "setup_cmd": None,
            "parse_failed": True,
        }
        best_raw = primary_raw

    elif len(candidates) == 1:
        best_parsed, best_raw, winner = candidates[0]

    else:
        # Both produced output — pick by structural score (best-looking wins)
        candidates.sort(key=lambda c: _structural_score(c[0]), reverse=True)
        best_parsed, best_raw, winner = candidates[0]

    events.append({
        "ts": time.perf_counter(),
        "kind": "speculative_sapper",
        "round": round_n,
        "candidates": len(candidates),
        "winner": winner,
        "elapsed_ms": round(elapsed_ms, 1),
        "primary_ok": not isinstance(primary_result, Exception),
        "secondary_ok": not isinstance(secondary_result, Exception),
    })

    logger.info(
        "[speculative_sapper] round=%d candidates=%d winner=%s elapsed=%.0fms",
        round_n, len(candidates), winner, elapsed_ms,
    )

    return best_parsed, best_raw


# ---------------------------------------------------------------------------
# Availability check
# ---------------------------------------------------------------------------

def sapper_2_available(on_demand_ctx: Optional[dict]) -> bool:
    """Return True when Sapper_2 port is present in on_demand_ctx.

    Checks both ``persona_ports`` (production — real vLLM endpoint) and
    ``prompts`` (test/mock — allows unit tests to activate the path without
    real ports).

    Parameters
    ----------
    on_demand_ctx:
        The on-demand context dict passed through _run_loop_producer, or None
        when no on-demand agents are configured.
    """
    if not on_demand_ctx:
        return False
    ports = on_demand_ctx.get("persona_ports", {})
    prompts = on_demand_ctx.get("prompts", {})
    return "sapper_2" in ports or "sapper_2" in prompts
