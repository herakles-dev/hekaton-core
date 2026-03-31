"""Planning Swarm — multi-phase research-driven project planning.

Replaces the single-shot Architect decomposition with a 3-phase process:

  Phase 0   DISCOVER  — 10 parallel Gemini calls, each from a different role's
                         perspective, building a project-specific KNOWLEDGE BASE.
  Phase 0.5 DEBATE    — Multi-round architecture refinement.  Architect proposes,
                         Auditor critiques, Reasoner challenges, iterate to consensus.
  Phase 0.75 SCAFFOLD — Sapper writes file stubs with signatures + exports,
                         all models review in parallel, one revision pass if needed.

The planning swarm runs BEFORE the task loop in project_runner.py.  Its output is
a Format B Architect decomposition (same text format as the current single-shot
Architect) plus an optional skeleton dict and knowledge base for injection into
each task's context.

All Gemini calls reuse ``research_via_gemini`` from mid_debate_research.py.
All local model calls use ``backend.generate()`` (HTTP to vLLM), NOT ZMQ.
Graceful degradation at every layer — if the entire swarm fails, the caller
falls back to the current single-Architect path.

Sprint 29 — Phase 0 of the 10-agent orchestra.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# Lazy-resolved reference to research_via_gemini from mid_debate_research.
# Resolved on first use in _discover_query to avoid circular import at
# import time.  The module-level name is set so tests can patch it easily.
_research_via_gemini: Optional[Callable] = None


def _get_research_fn():
    """Lazy-load research_via_gemini on first use."""
    global _research_via_gemini
    if _research_via_gemini is not None:
        return _research_via_gemini
    try:
        from .mid_debate_research import research_via_gemini
    except ImportError:
        from mid_debate_research import research_via_gemini  # type: ignore[no-redef]
    _research_via_gemini = research_via_gemini
    return _research_via_gemini


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Per-role focus areas for the DISCOVER phase.  Each role asks Gemini a
# question tailored to its expertise.  The key is the role name; all 10
# queries fire regardless of which local models are loaded.
_DISCOVER_FOCUS: dict[str, str] = {
    "architect":  "best architecture pattern and module structure for this type of application",
    "sapper":     "exact code patterns, algorithms, and math needed to implement this",
    "auditor":    "common failure modes, edge cases, and testing pitfalls for this type of project",
    "command":    "how to decompose this into independent modules with clear interfaces",
    "worker":     "required packages, APIs, dependency versions, and import patterns",
    "reasoner":   "tricky algorithms or non-obvious logic this project needs",
    "executor":   "how to unit-test and integration-test this type of application",
    "researcher": "domain knowledge, business rules, and real-world constraints",
    "sapper_2":   "HTML/CSS/frontend layout patterns if applicable, or data serialization patterns",
    "auditor_2":  "integration points, cross-module dependencies, and API contracts",
}

# Gemini call timeout per query (seconds).
_DISCOVER_TIMEOUT = 15.0

# Max concurrent Gemini API calls (avoid 429 rate limits).
# Gemini Flash free tier allows ~10 req/min; 3 concurrent is safe.
# Module-level semaphore shared across concurrent run_discover() calls
# to enforce a single global rate limit.  Recreated per event loop to
# avoid "bound to a different event loop" errors in tests.
_GEMINI_MAX_CONCURRENT = 3
_gemini_semaphore: Optional[asyncio.Semaphore] = None
_gemini_semaphore_loop_id: Optional[int] = None


def _get_gemini_semaphore() -> asyncio.Semaphore:
    """Lazily create Gemini semaphore, recreating if the event loop changed."""
    global _gemini_semaphore, _gemini_semaphore_loop_id
    try:
        loop = asyncio.get_running_loop()
        loop_id = id(loop)
    except RuntimeError:
        loop_id = None
    if _gemini_semaphore is None or _gemini_semaphore_loop_id != loop_id:
        _gemini_semaphore = asyncio.Semaphore(_GEMINI_MAX_CONCURRENT)
        _gemini_semaphore_loop_id = loop_id
    return _gemini_semaphore

# Local model call timeout (seconds).
_LOCAL_TIMEOUT = 30.0

# Maximum debate rounds in the DEBATE phase.
_MAX_DEBATE_ROUNDS = 3

# Character limit for the merged knowledge base injected into prompts.
_KB_CHAR_LIMIT = 6000

# Character limit for skeleton review context.
_SKELETON_CHAR_LIMIT = 8000

# Patterns that indicate an Auditor review has no substantive critique.
_APPROVE_PATTERNS = re.compile(
    r"\b(APPROVED?|NO ISSUES|LOOKS GOOD|WELL[\-_\s]STRUCTURED|SOLID)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class PlanningBudget:
    """Tracks resource usage during the planning swarm."""

    gemini_calls: int = 0
    local_calls: int = 0
    total_latency_ms: float = 0.0


@dataclass
class PlanningResult:
    """Output of the planning swarm, consumed by project_runner.py."""

    arch_output: str                          # Format B text for parse_architect_project()
    skeleton: dict[str, str] = field(default_factory=dict)  # {filename: stub_content}
    knowledge_base: dict[str, str] = field(default_factory=dict)
    debate_rounds: int = 0
    discover_roles: int = 0                   # how many of 10 Gemini queries succeeded
    total_ms: float = 0.0
    command_routing: str = ""                 # Command's SIMPLE/COMPLEX classification


# ---------------------------------------------------------------------------
# Phase 0: DISCOVER — 10 parallel Gemini research calls
# ---------------------------------------------------------------------------


async def _discover_query(
    role: str,
    goal: str,
    language: str,
    api_key: str,
) -> tuple[str, str]:
    """Ask Gemini a role-specific question about the project goal.

    Returns (role_name, research_text).  Empty string on failure.
    """
    focus = _DISCOVER_FOCUS.get(role, "general advice for this type of project")
    query = (
        f"I need to build: {goal[:500]}\n"
        f"Language: {language}\n\n"
        f"Focus specifically on: {focus}\n\n"
        "Be concise — list only facts, patterns, specific library/API names, "
        "and code snippets.  No preamble."
    )

    try:
        fn = _get_research_fn()

        result = await asyncio.wait_for(
            fn(query, api_key=api_key),
            timeout=_DISCOVER_TIMEOUT,
        )
        return (role, result or "")
    except Exception as exc:
        logger.debug("DISCOVER: %s query failed: %s", role, exc)
        return (role, "")


async def run_discover(
    goal: str,
    language: str,
    budget: PlanningBudget,
) -> dict[str, str]:
    """Run 10 parallel Gemini research calls and return a knowledge base.

    Returns a dict mapping role name to research text.  Failed queries
    produce empty strings — the caller should filter before injecting.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        logger.info("DISCOVER: no GEMINI_API_KEY, skipping research phase")
        return {}

    # Rate-limit concurrent Gemini calls to avoid 429 errors.
    _sem = _get_gemini_semaphore()

    async def _rate_limited_query(role: str) -> tuple[str, str]:
        async with _sem:
            return await _discover_query(role, goal, language, api_key)

    coros = [_rate_limited_query(role) for role in _DISCOVER_FOCUS]

    raw = await asyncio.gather(*coros, return_exceptions=True)

    kb: dict[str, str] = {}
    for item in raw:
        if isinstance(item, BaseException):
            # Defensive: _discover_query catches Exception internally, but
            # CancelledError (BaseException) can still propagate.
            logger.warning("DISCOVER: query raised %s", item)
            budget.gemini_calls += 1
            continue
        role, text = item
        kb[role] = text
        budget.gemini_calls += 1

    successful = sum(1 for v in kb.values() if v.strip())
    logger.info("DISCOVER: %d/%d roles returned research", successful, len(_DISCOVER_FOCUS))
    return kb


def _format_knowledge_base(kb: dict[str, str]) -> str:
    """Format the knowledge base for injection into LLM prompts."""
    sections = []
    for role, text in kb.items():
        if text and text.strip():
            sections.append(f"[{role.upper()}] {text.strip()}")

    if not sections:
        return ""

    merged = "=== PROJECT KNOWLEDGE BASE (from 10-agent research) ===\n"
    merged += "\n\n".join(sections)
    merged += "\n=== END KNOWLEDGE BASE ==="

    if len(merged) > _KB_CHAR_LIMIT:
        merged = merged[:_KB_CHAR_LIMIT] + "\n... [knowledge base truncated]"

    return merged


# ---------------------------------------------------------------------------
# Phase 0.5: DEBATE — multi-round architecture refinement
# ---------------------------------------------------------------------------


def _build_debate_prompt(base_prompt: str, role: str, phase: str) -> str:
    """Augment a role's base prompt with planning-phase instructions."""
    prefixes = {
        ("auditor", "critique"): (
            "ROLE: You are reviewing the Architect's project proposal. "
            "Flag gaps in the task list, missing test coverage, dependency errors, "
            "unrealistic task scope, and integration risks.  Be specific — cite "
            "task numbers and file names.  End with APPROVED if no issues, or "
            "list numbered ISSUES."
        ),
        ("auditor", "validate"): (
            "ROLE: The Architect has revised their proposal based on prior critique. "
            "Check if the issues were addressed.  End with APPROVED if all resolved, "
            "or list remaining ISSUES."
        ),
        ("reasoner", "challenge"): (
            "ROLE: Challenge the algorithm and design choices in this proposal. "
            "Identify complexity risks, non-obvious logic, and alternative approaches. "
            "Be concise — 3-5 bullet points max."
        ),
        ("worker", "deps"): (
            "ROLE: Check that all packages, imports, and dependencies mentioned "
            "in this proposal are real and compatible.  Flag any missing or "
            "conflicting dependencies.  End with APPROVED or list ISSUES."
        ),
        ("command", "route"): (
            "ROLE: Classify each task in this project plan as SIMPLE (7B model "
            "can handle) or COMPLEX (needs 14B model).  Consider: multi-file "
            "output, algorithm complexity, integration difficulty.  Output:\n"
            "TASK 1: SIMPLE|COMPLEX - reason\n"
            "TASK 2: SIMPLE|COMPLEX - reason\n..."
        ),
    }
    prefix = prefixes.get((role, phase), "")
    if prefix:
        return f"{prefix}\n\n{base_prompt}"
    return base_prompt


async def run_debate(
    goal: str,
    language: str,
    knowledge_base: dict[str, str],
    backend: Any,
    available_roles: set[str],
    prompts: dict[str, str],
    budget: PlanningBudget,
    max_rounds: int = _MAX_DEBATE_ROUNDS,
) -> tuple[str, str, int]:
    """Run multi-round architecture debate and return refined Architect output.

    Returns (arch_output, command_routing, rounds_completed) where arch_output
    is Format B text, command_routing is Command's SIMPLE/COMPLEX classification,
    and rounds_completed is the number of debate rounds that ran.
    """
    kb_text = _format_knowledge_base(knowledge_base)

    # Base prompts for each role
    arch_prompt = prompts.get("architect", "You are the Architect. Produce project plans.")
    cmd_prompt = prompts.get("command", "You are a Command agent.")
    aud_prompt = prompts.get("auditor", "You are an Auditor agent.")
    reas_prompt = prompts.get("reasoner", "You are a Reasoner agent.")
    worker_prompt = prompts.get("worker", "You are a Worker agent.")

    has_auditor = "auditor" in available_roles
    has_reasoner = "reasoner" in available_roles
    has_command = "command" in available_roles
    has_worker = "worker" in available_roles

    arch_output = ""
    command_routing = ""
    rounds_completed = 0
    _last_critiques = ""

    for round_n in range(1, max_rounds + 1):
        t_round = time.perf_counter()

        # ── Architect proposes / refines ──────────────────────────────────
        if round_n == 1:
            if kb_text:
                arch_user_msg = (
                    f"C2 Directive: {goal}\nLanguage: {language}\n\n"
                    f"{kb_text}\n\n"
                    "Using the knowledge base above, decompose this project using Format B. "
                    "Each distinct module, component, or test suite MUST be a SEPARATE TASK block. "
                    "Use the TASK N: / DESCRIPTION / FILES / DEPENDS_ON / FILES_PRODUCED / TEST_CMD format. "
                    "Include INTEGRATION_TEST and TEST_COMMAND at the end."
                )
            else:
                arch_user_msg = (
                    f"C2 Directive: {goal}\nLanguage: {language}\n\n"
                    "Decompose this project using Format B. "
                    "Each distinct module, component, or test suite MUST be a SEPARATE TASK block. "
                    "Use the TASK N: / DESCRIPTION / FILES / DEPENDS_ON / FILES_PRODUCED / TEST_CMD format. "
                    "Include INTEGRATION_TEST and TEST_COMMAND at the end."
                )
        elif round_n == max_rounds:
            arch_user_msg = (
                f"You have seen all critiques.  Produce your FINAL project decomposition "
                f"in Format B.  Address all remaining issues.\n\n"
                f"PREVIOUS PROPOSAL:\n{arch_output[:3000]}\n\n"
                f"CRITIQUES:\n{_last_critiques}"
            )
        else:
            arch_user_msg = (
                f"Revise your project decomposition based on these critiques:\n\n"
                f"{_last_critiques}\n\n"
                f"PREVIOUS PROPOSAL:\n{arch_output[:3000]}\n\n"
                f"Produce updated Format B output."
            )

        try:
            arch_output = await asyncio.wait_for(
                backend.generate("architect", arch_prompt, arch_user_msg),
                timeout=_LOCAL_TIMEOUT,
            )
            budget.local_calls += 1
        except Exception as exc:
            logger.warning("DEBATE round %d: Architect failed: %s", round_n, exc)
            if round_n == 1:
                # First round failure — no valid output at all
                arch_output = ""
            # Later rounds: keep the previous round's output (best we have)
            break

        # ── Command routing (parallel with critiques) ─────────────────────
        cmd_coro = None
        if has_command:
            cmd_user_msg = (
                f"The Architect produced this project plan:\n\n{arch_output[:3000]}\n\n"
            )
            cmd_coro = asyncio.wait_for(
                backend.generate(
                    "command",
                    _build_debate_prompt(cmd_prompt, "command", "route"),
                    cmd_user_msg,
                ),
                timeout=_LOCAL_TIMEOUT,
            )

        # ── Auditor + Reasoner critiques (parallel) ───────────────────────
        critique_coros = []
        critique_labels = []

        if has_auditor:
            phase = "critique" if round_n == 1 else "validate"
            aud_user_msg = (
                f"ARCHITECT'S PROPOSAL:\n{arch_output[:4000]}\n\n"
                "Review this proposal and provide your assessment."
            )
            critique_coros.append(asyncio.wait_for(
                backend.generate(
                    "auditor",
                    _build_debate_prompt(aud_prompt, "auditor", phase),
                    aud_user_msg,
                ),
                timeout=_LOCAL_TIMEOUT,
            ))
            critique_labels.append("auditor")

        if has_reasoner and round_n <= 2:
            reas_user_msg = (
                f"ARCHITECT'S PROPOSAL:\n{arch_output[:3000]}\n\n"
                "Review the design choices."
            )
            critique_coros.append(asyncio.wait_for(
                backend.generate(
                    "reasoner",
                    _build_debate_prompt(reas_prompt, "reasoner", "challenge"),
                    reas_user_msg,
                ),
                timeout=_LOCAL_TIMEOUT,
            ))
            critique_labels.append("reasoner")

        if has_worker and round_n >= 2:
            worker_user_msg = (
                f"ARCHITECT'S PROPOSAL:\n{arch_output[:3000]}\n\n"
                "Check dependencies and imports."
            )
            critique_coros.append(asyncio.wait_for(
                backend.generate(
                    "worker",
                    _build_debate_prompt(worker_prompt, "worker", "deps"),
                    worker_user_msg,
                ),
                timeout=_LOCAL_TIMEOUT,
            ))
            critique_labels.append("worker")

        # Gather critiques + command in parallel
        all_coros = critique_coros[:]
        if cmd_coro is not None:
            all_coros.append(cmd_coro)

        if all_coros:
            raw_results = await asyncio.gather(*all_coros, return_exceptions=True)
            budget.local_calls += len(all_coros)

            # Parse critique results
            critique_parts = []
            for i, label in enumerate(critique_labels):
                if i < len(raw_results):
                    result = raw_results[i]
                    if isinstance(result, BaseException):
                        logger.warning("DEBATE round %d: %s failed: %s", round_n, label, result)
                    else:
                        critique_parts.append(f"[{label.upper()}] {result}")

            # Parse command result (last in all_coros if present)
            if cmd_coro is not None:
                cmd_result = raw_results[-1]
                if not isinstance(cmd_result, BaseException):
                    command_routing = cmd_result

            _last_critiques = "\n\n".join(critique_parts) if critique_parts else ""
        else:
            _last_critiques = ""

        rounds_completed = round_n

        # Early termination conditions
        has_any_critics = has_auditor or has_reasoner or has_worker
        if not has_any_critics:
            # No critics at all — single-shot, exit after round 1
            logger.info("DEBATE: no critics available, using single-shot Architect output")
            rounds_completed = round_n
            break

        if _last_critiques and _APPROVE_PATTERNS.search(_last_critiques):
            # Auditor/Worker said APPROVED — check for numbered issues (ISSUE 1:, etc.)
            has_numbered_issues = bool(re.search(r"ISSUE\s*\d", _last_critiques, re.IGNORECASE))
            if not has_numbered_issues:
                logger.info("DEBATE: critics approved in round %d, terminating early", round_n)
                rounds_completed = round_n
                break

        if not _last_critiques:
            # All critique coros returned empty — no value in continuing
            logger.info("DEBATE: no critique content in round %d, terminating", round_n)
            rounds_completed = round_n
            break

        round_ms = (time.perf_counter() - t_round) * 1000
        logger.info("DEBATE round %d completed (%.0fms)", round_n, round_ms)

    logger.info("DEBATE: %d rounds completed", rounds_completed)
    return arch_output, command_routing, rounds_completed


# ---------------------------------------------------------------------------
# Phase 0.75: SCAFFOLD — Sapper writes stubs, all models review
# ---------------------------------------------------------------------------

_SCAFFOLD_PROMPT = (
    "You are writing a PROJECT SKELETON — function stubs with signatures, "
    "type hints, docstrings, and exports.  Do NOT implement any logic.  "
    "Use `pass` or `raise NotImplementedError()` for all function bodies.\n\n"
    "Output format: one or more file blocks like:\n"
    "--- FILE: path/to/file.py ---\n"
    "```\n"
    "# file contents here\n"
    "```\n\n"
    "Include ALL files from the project plan.  Every function that will be "
    "called by another module MUST have a correct signature and be exported."
)

_FILE_BLOCK_RE = re.compile(
    r"---\s*FILE:\s*(.+?)\s*---\s*\n"
    r"(?:```\w*\n)?"
    r"(.*?)"
    r"(?:```\n?|(?=---\s*FILE:)|$)",
    re.DOTALL,
)


def _parse_skeleton(text: str) -> dict[str, str]:
    """Parse Sapper skeleton output into {filename: content} dict.

    Rejects absolute paths and path-traversal sequences for safety.
    """
    files: dict[str, str] = {}
    for m in _FILE_BLOCK_RE.finditer(text):
        fname = m.group(1).strip()
        content = m.group(2).strip()
        if not fname or not content:
            continue
        # Reject absolute paths and path traversal (normalize backslashes)
        normalized = fname.replace("\\", "/")
        if normalized.startswith("/") or ".." in normalized.split("/"):
            logger.warning("SCAFFOLD: rejected suspicious path: %r", fname)
            continue
        files[fname] = content
    return files


async def run_scaffold(
    arch_output: str,
    language: str,
    backend: Any,
    available_roles: set[str],
    prompts: dict[str, str],
    budget: PlanningBudget,
) -> dict[str, str]:
    """Sapper writes file stubs, all available models review in parallel.

    Returns {filename: stub_content} dict.  Empty dict on failure.
    """
    if "sapper" not in available_roles:
        logger.info("SCAFFOLD: no sapper available, skipping")
        return {}

    sapper_prompt = prompts.get("sapper", "You are a Sapper (code generator).")
    scaffold_prompt = f"{_SCAFFOLD_PROMPT}\n\n{sapper_prompt}"

    user_msg = (
        f"Create the project skeleton for this plan:\n\n"
        f"{arch_output[:4000]}\n\n"
        f"Language: {language}\n"
        "Write ALL files as stubs with correct signatures.  No implementations."
    )

    # Step 1: Sapper generates skeleton
    try:
        raw_skeleton = await asyncio.wait_for(
            backend.generate("sapper", scaffold_prompt, user_msg),
            timeout=_LOCAL_TIMEOUT,
        )
        budget.local_calls += 1
    except Exception as exc:
        logger.warning("SCAFFOLD: Sapper generation failed: %s", exc)
        return {}

    skeleton = _parse_skeleton(raw_skeleton)
    if not skeleton:
        logger.warning("SCAFFOLD: failed to parse skeleton from Sapper output")
        return {}

    logger.info("SCAFFOLD: Sapper produced %d stub files", len(skeleton))

    # Step 2: All other models review in parallel
    skeleton_preview = "\n\n".join(
        f"--- {fname} ---\n{content[:500]}"
        for fname, content in list(skeleton.items())[:10]
    )
    if len(skeleton_preview) > _SKELETON_CHAR_LIMIT:
        skeleton_preview = skeleton_preview[:_SKELETON_CHAR_LIMIT] + "\n... [truncated]"

    review_roles = {"auditor", "reasoner", "worker", "command"} & available_roles
    review_coros = []
    review_labels = []

    for role in review_roles:
        role_prompt = prompts.get(role, f"You are a {role} agent.")
        review_user_msg = (
            f"REVIEW THIS PROJECT SKELETON for issues:\n\n"
            f"{skeleton_preview}\n\n"
            f"PROJECT PLAN:\n{arch_output[:2000]}\n\n"
            "Flag: missing function signatures, wrong imports, circular deps, "
            "or inconsistent interfaces.  Respond APPROVED or FLAG: <issue>"
        )
        review_coros.append(asyncio.wait_for(
            backend.generate(role, role_prompt, review_user_msg),
            timeout=_LOCAL_TIMEOUT,
        ))
        review_labels.append(role)

    flags = []
    if review_coros:
        raw_reviews = await asyncio.gather(*review_coros, return_exceptions=True)
        budget.local_calls += len(review_coros)

        for label, result in zip(review_labels, raw_reviews):
            if isinstance(result, BaseException):
                logger.debug("SCAFFOLD review: %s failed: %s", label, result)
            elif "FLAG" in str(result).upper():
                flags.append(f"[{label.upper()}] {result}")
                logger.info("SCAFFOLD review: %s flagged issues", label)

    # Step 3: One revision pass if a small number of flags were raised
    if flags and len(flags) > 3:
        logger.warning(
            "SCAFFOLD: %d flags raised, skipping revision (too many conflicts)",
            len(flags),
        )
    elif flags:
        flag_text = "\n".join(flags)
        revision_msg = (
            f"REVISION NEEDED — fix these skeleton issues:\n{flag_text}\n\n"
            f"ORIGINAL SKELETON:\n{raw_skeleton[:4000]}\n\n"
            "Produce the complete revised skeleton with ALL files."
        )
        try:
            revised = await asyncio.wait_for(
                backend.generate("sapper", scaffold_prompt, revision_msg),
                timeout=_LOCAL_TIMEOUT,
            )
            budget.local_calls += 1
            revised_skeleton = _parse_skeleton(revised)
            if revised_skeleton:
                skeleton = revised_skeleton
                logger.info("SCAFFOLD: Sapper revised skeleton (%d files)", len(skeleton))
        except Exception as exc:
            logger.warning("SCAFFOLD: revision failed, using original: %s", exc)

    return skeleton


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def run_planning_swarm(
    goal: str,
    language: str,
    backend: Any,
    available_roles: set[str],
    prompts: dict[str, str],
) -> PlanningResult:
    """Orchestrate DISCOVER -> DEBATE -> SCAFFOLD and return a PlanningResult.

    Called by project_runner.py before the task loop.  Each phase is
    independently failable — the minimum viable output is a single-shot
    Architect proposal with no research or skeleton.

    Args:
        goal: High-level project description.
        language: Primary language (python, nodejs, etc.).
        backend: InferenceBackend with ``generate(persona, system, user)`` method.
        available_roles: Set of role names available in the current formation.
        prompts: Dict of {role: system_prompt} for all roles.

    Returns:
        PlanningResult with arch_output (Format B), optional skeleton, and KB.
    """
    t0 = time.perf_counter()
    budget = PlanningBudget()

    # Phase 0: DISCOVER
    logger.info("Planning swarm: starting DISCOVER phase")
    try:
        knowledge_base = await run_discover(goal, language, budget)
    except Exception as exc:
        logger.warning("Planning swarm: DISCOVER failed (%s), continuing without KB", exc)
        knowledge_base = {}

    discover_count = sum(1 for v in knowledge_base.values() if v and v.strip())

    # Phase 0.5: DEBATE
    logger.info("Planning swarm: starting DEBATE phase")
    try:
        arch_output, command_routing, debate_rounds = await run_debate(
            goal=goal,
            language=language,
            knowledge_base=knowledge_base,
            backend=backend,
            available_roles=available_roles,
            prompts=prompts,
            budget=budget,
        )
    except Exception as exc:
        logger.error("Planning swarm: DEBATE failed (%s)", exc)
        raise  # Architect failure returns empty arch_output; this catches unexpected errors

    # Phase 0.75: SCAFFOLD
    logger.info("Planning swarm: starting SCAFFOLD phase")
    try:
        skeleton = await run_scaffold(
            arch_output=arch_output,
            language=language,
            backend=backend,
            available_roles=available_roles,
            prompts=prompts,
            budget=budget,
        )
    except Exception as exc:
        logger.warning("Planning swarm: SCAFFOLD failed (%s), continuing without skeleton", exc)
        skeleton = {}

    total_ms = (time.perf_counter() - t0) * 1000
    budget.total_latency_ms = total_ms

    logger.info(
        "Planning swarm complete: discover=%d/%d, debate=%d calls, "
        "scaffold=%d files, total=%.0fms",
        discover_count, len(_DISCOVER_FOCUS),
        budget.local_calls, len(skeleton), total_ms,
    )

    return PlanningResult(
        arch_output=arch_output,
        skeleton=skeleton,
        knowledge_base=knowledge_base,
        debate_rounds=debate_rounds,
        discover_roles=discover_count,
        total_ms=total_ms,
        command_routing=command_routing,
    )
