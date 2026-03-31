"""Pre-build intelligence swarm — 5 models brief the Sapper before round 1.

Dispatches to Researcher, Worker, Reasoner, Executor, and Command in parallel.
Each produces a specialized brief. Results merged into a single INTELLIGENCE BRIEF
injected into the Sapper's round 1 context.

Total latency: ~3 seconds (all parallel). Total cost: ~$0.003 (Gemini for Researcher).

Design:
- Each agent call is SHORT (~200-token prompt, ~100-200-token response).
- All 5 calls are dispatched with asyncio.gather() — parallel, not sequential.
- Graceful degradation: each call is wrapped in try/except; missing ports or
  timeouts omit that section without failing the brief.
- Output is capped at ~800 tokens (~3200 chars) to leave room for Sapper context.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Cap intelligence brief at this many characters (~600 tokens).
# Reduced from 3200 to preserve Sapper response budget (3545→3745 tokens).
_BRIEF_CHAR_LIMIT = 2400

# Per-agent timeout in seconds. Intel gathering is best-effort.
_AGENT_TIMEOUT = 30.0


# ---------------------------------------------------------------------------
# Individual agent briefing coroutines
# ---------------------------------------------------------------------------


async def _brief_researcher(
    backend: Any,
    task: str,
    language: str,
    prompts: dict,
) -> tuple[str, str]:
    """Ask Researcher for key patterns, imports, and gotchas.

    Primary source: Gemini Flash via mid_debate_research.research_via_gemini.
    Falls back to local Researcher persona if Gemini is unavailable.

    Returns:
        ("researcher", advisory_text) — advisory is empty string on failure.
    """
    query = (
        f"I am about to implement this {language} task:\n{task[:300]}\n\n"
        "List ONLY: (1) the exact import statements needed, "
        "(2) any well-known gotchas or common mistakes for this pattern, "
        "(3) the correct API call signatures. Be concise."
    )

    # Prefer Gemini for research — it has broader knowledge of current libraries.
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    if gemini_key:
        try:
            from .mid_debate_research import research_via_gemini

            result = await asyncio.wait_for(
                research_via_gemini(query, api_key=gemini_key),
                timeout=_AGENT_TIMEOUT,
            )
            if result:
                return ("researcher", result)
        except Exception as exc:
            logger.debug("Intel swarm: Gemini researcher failed (%s), trying local", exc)

    # Fall back to local researcher persona.
    system_prompt = prompts.get("researcher", "You are a research agent. Be concise and exact.")
    try:
        result = await asyncio.wait_for(
            backend.generate("researcher", system_prompt, query),
            timeout=_AGENT_TIMEOUT,
        )
        return ("researcher", result)
    except Exception as exc:
        logger.debug("Intel swarm: local researcher failed (%s)", exc)
        return ("researcher", "")


async def _brief_worker(
    backend: Any,
    task: str,
    existing_files: list[str],
    code_map: dict,
    prompts: dict,
) -> tuple[str, str]:
    """Ask Worker to analyse existing project files for dependency info.

    Returns:
        ("worker", advisory_text) — advisory is empty string on failure.
    """
    files_str = ", ".join(existing_files[:15]) if existing_files else "none"

    # Build a concise snippet of what's in the code map (function/class names only).
    code_summary_parts: list[str] = []
    for filename, content in list((code_map or {}).items())[:5]:
        # Extract first 3 lines that look like def/class declarations.
        lines = [
            ln.strip()
            for ln in str(content).splitlines()
            if ln.strip().startswith(("def ", "class ", "export ", "function "))
        ][:3]
        if lines:
            code_summary_parts.append(f"{filename}: {'; '.join(lines)}")
    code_summary = "\n".join(code_summary_parts) if code_summary_parts else "no code yet"

    user_msg = (
        f"TASK: {task[:200]}\n\n"
        f"EXISTING FILES: {files_str}\n\n"
        f"EXISTING CODE SYMBOLS:\n{code_summary}\n\n"
        "Produce a DEPENDENCY CHECKLIST: which existing files to import from, "
        "what integration points exist, any naming conflicts to avoid."
    )

    system_prompt = prompts.get("worker", "You are a Worker agent. Be concise.")
    try:
        result = await asyncio.wait_for(
            backend.generate("worker", system_prompt, user_msg),
            timeout=_AGENT_TIMEOUT,
        )
        return ("worker", result)
    except Exception as exc:
        logger.debug("Intel swarm: worker failed (%s)", exc)
        return ("worker", "")


async def _brief_reasoner(
    backend: Any,
    task: str,
    language: str,
    code_map: dict,
    prompts: dict,
) -> tuple[str, str]:
    """Ask Reasoner for the best approach given existing code patterns.

    Returns:
        ("reasoner", advisory_text) — advisory is empty string on failure.
    """
    # Show Reasoner a brief sample of the existing code style.
    code_sample = ""
    for filename, content in list((code_map or {}).items())[:2]:
        snippet = str(content)[:400]
        code_sample += f"\n# {filename}\n{snippet}\n"

    user_msg = (
        f"TASK ({language}): {task[:200]}\n\n"
        f"EXISTING CODE PATTERNS:{code_sample[:600] if code_sample else ' none yet'}\n\n"
        "In 2-3 sentences: what is the best architectural approach for this task "
        "given the existing patterns? Identify the key design choice."
    )

    system_prompt = prompts.get("reasoner", "You are a Reasoner agent. Be concise.")
    try:
        result = await asyncio.wait_for(
            backend.generate("reasoner", system_prompt, user_msg),
            timeout=_AGENT_TIMEOUT,
        )
        return ("reasoner", result)
    except Exception as exc:
        logger.debug("Intel swarm: reasoner failed (%s)", exc)
        return ("reasoner", "")


async def _brief_executor(
    backend: Any,
    task: str,
    language: str,
    existing_files: list[str],
    prompts: dict,
) -> tuple[str, str]:
    """Ask Executor what test command and runtime setup will work.

    Returns:
        ("executor", advisory_text) — advisory is empty string on failure.
    """
    # Identify existing test files so Executor can recommend a test command.
    test_files = [f for f in existing_files if "test" in f.lower() or "spec" in f.lower()]
    test_files_str = ", ".join(test_files[:5]) if test_files else "none yet"

    user_msg = (
        f"TASK ({language}): {task[:200]}\n\n"
        f"EXISTING TEST FILES: {test_files_str}\n\n"
        "Provide a RUNTIME ADVISORY: (1) what test command to run, "
        "(2) any common runtime issues for this type of task, "
        "(3) setup steps needed before tests (env vars, fixtures, etc.). "
        "Be specific to the language and task."
    )

    system_prompt = prompts.get("executor", "You are an Executor agent. Be concise.")
    try:
        result = await asyncio.wait_for(
            backend.generate("executor", system_prompt, user_msg),
            timeout=_AGENT_TIMEOUT,
        )
        return ("executor", result)
    except Exception as exc:
        logger.debug("Intel swarm: executor failed (%s)", exc)
        return ("executor", "")


async def _brief_command(
    backend: Any,
    task: str,
    task_plan: str,
    code_map: dict,
    prompts: dict,
) -> tuple[str, str]:
    """Ask Command to cross-reference with the project plan.

    Returns:
        ("command", advisory_text) — advisory is empty string on failure.
    """
    plan_snippet = task_plan[:400] if task_plan else "no project plan available"

    # Summarise the project's existing file count as integration context.
    file_count = len(code_map or {})
    integration_hint = (
        f"{file_count} files already created"
        if file_count > 0
        else "no files created yet"
    )

    user_msg = (
        f"CURRENT TASK: {task[:200]}\n\n"
        f"PROJECT PLAN:\n{plan_snippet}\n\n"
        f"PROJECT STATE: {integration_hint}\n\n"
        "Provide INTEGRATION NOTES: what constraints from the project plan apply "
        "to this task, what interfaces must be preserved, any ordering dependencies."
    )

    system_prompt = prompts.get("command", "You are a Command agent. Be concise.")
    try:
        result = await asyncio.wait_for(
            backend.generate("command", system_prompt, user_msg),
            timeout=_AGENT_TIMEOUT,
        )
        return ("command", result)
    except Exception as exc:
        logger.debug("Intel swarm: command failed (%s)", exc)
        return ("command", "")


# ---------------------------------------------------------------------------
# Merge function
# ---------------------------------------------------------------------------


def merge_intelligence(results: list[tuple[str, str]]) -> str:
    """Merge 5 agent outputs into a single INTELLIGENCE BRIEF.

    Empty agent outputs are filtered out. The combined brief is capped at
    _BRIEF_CHAR_LIMIT characters (~800 tokens) to leave room for the
    Sapper's own context window.

    Args:
        results: List of (agent_name, output_text) tuples from gather_intelligence.

    Returns:
        A formatted INTELLIGENCE BRIEF string, or "" if all outputs were empty.
    """
    sections: list[str] = []
    for agent_name, output in results:
        if output and output.strip():
            sections.append(f"[{agent_name.upper()}] {output.strip()}")

    if not sections:
        return ""

    brief = "=== INTELLIGENCE BRIEF (from 5 support agents) ===\n"
    brief += "\n\n".join(sections)
    brief += "\n=== END BRIEF ==="

    # Cap at ~800 tokens (~3200 chars) to leave room for Sapper's own context.
    if len(brief) > _BRIEF_CHAR_LIMIT:
        brief = brief[:_BRIEF_CHAR_LIMIT] + "\n... [brief truncated]"

    return brief


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def gather_intelligence(
    backend: Any,
    task: str,
    language: str,
    existing_files: list[str],
    code_map: Optional[dict],
    task_plan: str,
    persona_ports: dict,
    prompts: dict,
) -> str:
    """Dispatch 5 parallel support agents and return a merged INTELLIGENCE BRIEF.

    All 5 agents run concurrently via asyncio.gather(). Each is wrapped in
    try/except so failures are silently omitted — the brief is still useful
    with 2-3 agents responding.

    Called by FormationRunner._run_loop_producer() on round 1 only, after the
    Worker pre-analysis but before the Sapper's first LLM call.

    Args:
        backend: InferenceBackend with a generate(persona, system_prompt, user_msg) method.
        task: The mission task description.
        language: Programming language ("python", "nodejs", etc.).
        existing_files: List of file names already in the project workspace.
        code_map: Dict of {filename: content} for existing project files.
        task_plan: The Architect's project plan (may be empty string).
        persona_ports: Dict of {role: port} for support persona vLLM ports.
        prompts: Dict of {role: system_prompt} for all personas.

    Returns:
        Formatted INTELLIGENCE BRIEF string, or "" if no agents produced output.
    """
    _code_map = code_map or {}

    # Dispatch all 5 agents in parallel.
    researcher_coro = _brief_researcher(backend, task, language, prompts)
    worker_coro = _brief_worker(backend, task, existing_files, _code_map, prompts)
    reasoner_coro = _brief_reasoner(backend, task, language, _code_map, prompts)
    executor_coro = _brief_executor(backend, task, language, existing_files, prompts)
    command_coro = _brief_command(backend, task, task_plan, _code_map, prompts)

    # return_exceptions=True prevents an asyncio.CancelledError (BaseException, not
    # Exception) inside any coro from propagating and aborting the whole gather.
    # Each _brief_* coro already catches Exception and returns ("agent", "") — the
    # only uncaught case is CancelledError which inherits from BaseException (Py 3.8+).
    raw: list = await asyncio.gather(
        researcher_coro,
        worker_coro,
        reasoner_coro,
        executor_coro,
        command_coro,
        return_exceptions=True,
    )

    # Normalise: replace any exception results with ("agent", "") tuples.
    results: list[tuple[str, str]] = []
    _names = ["researcher", "worker", "reasoner", "executor", "command"]
    for name, item in zip(_names, raw):
        if isinstance(item, BaseException):
            logger.warning("Intel swarm: %s raised %s — treating as empty", name, item)
            results.append((name, ""))
        else:
            results.append(item)

    brief = merge_intelligence(list(results))

    if brief:
        agent_count = sum(1 for _, out in results if out and out.strip())
        logger.info(
            "Intel swarm: %d/5 agents responded, brief=%d chars",
            agent_count,
            len(brief),
        )
    else:
        logger.debug("Intel swarm: no agents produced output — skipping brief injection")

    return brief
