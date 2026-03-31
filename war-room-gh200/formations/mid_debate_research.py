"""Mid-debate research — Gemini Flash primary + WebSearch fallback.

Triggered on every FAIL round (unless score is improving). Constructs a
targeted research query from the error context, gets an answer from Gemini,
and injects a RESEARCH ADVISORY into the Sapper's next-round context.

Budget limits are enforced per-mission via ResearchBudget. The caller
is responsible for passing the same ResearchBudget instance across all
rounds of a single mission.

Track 3 — Formation D (precision-swarm) mid-debate research hook.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Budget limits
# ---------------------------------------------------------------------------

MAX_GEMINI_CALLS = 5
MAX_WEB_CALLS = 3


# ---------------------------------------------------------------------------
# ResearchBudget
# ---------------------------------------------------------------------------


@dataclass
class ResearchBudget:
    """Tracks research calls per mission to enforce budget.

    One instance is created at mission start and passed through every
    round.  The budget is intentionally generous (~$0.01/mission worst
    case) to ensure Sapper always has the best available context.
    """

    gemini_calls: int = 0
    web_calls: int = 0
    previous_queries: list[str] = field(default_factory=list)
    previous_error_patterns: list[str] = field(default_factory=list)

    @property
    def gemini_exhausted(self) -> bool:
        """True when Gemini call budget is spent."""
        return self.gemini_calls >= MAX_GEMINI_CALLS

    @property
    def web_exhausted(self) -> bool:
        """True when web call budget is spent."""
        return self.web_calls >= MAX_WEB_CALLS

    def same_error_as_before(self, error_pattern: str) -> bool:
        """Return True if this error pattern was already researched via Gemini.

        When the same error recurs after a Gemini answer failed to fix it,
        we escalate to web-grounded research rather than asking Gemini the
        same question again.
        """
        return error_pattern in self.previous_error_patterns


# ---------------------------------------------------------------------------
# Decision gate
# ---------------------------------------------------------------------------


def should_research(
    score: float,
    prev_score: Optional[float],
    exit_code: int,
    budget: ResearchBudget,
) -> bool:
    """Decide whether to trigger research for this round.

    Research is skipped when:
    - The submission already passed (exit_code==0 and score>=0.75)
    - Score is improving by more than 0.1 — progress is being made
    - All research budgets (Gemini + web) are fully exhausted

    Args:
        score: Current round score from Auditor (0.0 – 1.0).
        prev_score: Score from the immediately preceding round, or None
            if this is the first round.
        exit_code: Exit code from the code sandbox (0 = success).
        budget: ResearchBudget instance for the current mission.

    Returns:
        True if mid-debate research should be triggered.
    """
    # Clear pass — no research needed
    if exit_code == 0 and score >= 0.75:
        return False

    # Score is improving — let Sapper iterate naturally
    if prev_score is not None and score > prev_score + 0.1:
        logger.debug(
            "Score improving (%.2f → %.2f), skipping mid-debate research",
            prev_score,
            score,
        )
        return False

    # Both budgets exhausted
    if budget.gemini_exhausted and budget.web_exhausted:
        logger.debug(
            "Research budget exhausted (%d gemini, %d web) — skipping",
            budget.gemini_calls,
            budget.web_calls,
        )
        return False

    return True


# ---------------------------------------------------------------------------
# Error-pattern extraction
# ---------------------------------------------------------------------------


# Ordered list of patterns — first match wins.
_ERROR_PATTERNS: list[str] = [
    r"(ModuleNotFoundError: No module named \S+)",
    r"(ImportError: cannot import name \S+[^\n]{0,60})",
    r"(AttributeError: [^\n]{0,60})",
    r"(TypeError: [^\n]{0,60})",
    r"(SyntaxError: [^\n]{0,60})",
    r"(NameError: [^\n]{0,60})",
    r"(ValueError: [^\n]{0,60})",
    r"(Cannot find module [^\n]{0,40})",
    r"(FAIL tests/\S+)",
    r"(AssertionError[^\n]{0,60})",
    r"(RuntimeError: [^\n]{0,60})",
]


def extract_error_pattern(test_output: str) -> str:
    """Extract a normalized error pattern from test output for dedup.

    Scans the output for common Python/Node error signatures in priority
    order.  Returns the first match, or the first 100 chars as a fallback.

    Args:
        test_output: Raw stdout/stderr from the code sandbox.

    Returns:
        Short, normalised string identifying the error class.
    """
    for pat in _ERROR_PATTERNS:
        m = re.search(pat, test_output)
        if m:
            return m.group(1)
    return test_output[:100]


# ---------------------------------------------------------------------------
# Query builder
# ---------------------------------------------------------------------------


def build_research_query(
    task: str,
    error_pattern: str,
    test_output: str,
    auditor_feedback: str,
    language: str,
    existing_files: list[str],
) -> str:
    """Construct a targeted research query from the failure context.

    The query is designed to extract a precise, copy-pasteable code fix
    from Gemini rather than a general explanation.

    Args:
        task: Mission task description.
        error_pattern: Normalised error string from extract_error_pattern().
        test_output: Raw test/sandbox output (truncated to last 1500 chars).
        auditor_feedback: Auditor's FAIL trace for this round.
        language: Programming language (e.g., "python", "nodejs").
        existing_files: File names already created by Sapper.

    Returns:
        Prompt string to send to Gemini.
    """
    files_str = ", ".join(existing_files[:10]) if existing_files else "none"

    # Use the tail of the output — errors are almost always at the end
    relevant_output = (
        test_output[-1500:] if len(test_output) > 1500 else test_output
    )

    return (
        f"I'm building a {language} project. The task is: {task[:200]}\n\n"
        f"The code failed with this error:\n{relevant_output[:800]}\n\n"
        f"Auditor feedback: {auditor_feedback[:300]}\n\n"
        f"Existing project files: {files_str}\n\n"
        f"What is the correct pattern to fix this? Give me ONLY the corrected "
        f"code snippet with the exact import statements and function calls "
        f"needed. No explanation."
    )


# ---------------------------------------------------------------------------
# Gemini Flash call
# ---------------------------------------------------------------------------


async def research_via_gemini(
    query: str,
    api_key: Optional[str] = None,
) -> str:
    """Call Gemini Flash for targeted research.

    Uses litellm so the call is compatible with the existing G8 router
    infrastructure.  Returns empty string on any failure so callers can
    safely fallback to web research.

    Args:
        query: Prompt built by build_research_query().
        api_key: Gemini API key.  Defaults to GEMINI_API_KEY env var.

    Returns:
        Advisory text string, or "" on failure / missing key.
    """
    key = api_key or os.environ.get("GEMINI_API_KEY", "")
    if not key:
        logger.warning("GEMINI_API_KEY not set — skipping Gemini mid-debate research")
        return ""

    try:
        import litellm  # type: ignore[import]

        # Retry with backoff for 429 rate limits (up to 3 attempts)
        _max_retries = 3
        for _attempt in range(_max_retries):
            try:
                response = await litellm.acompletion(
                    model="gemini/gemini-2.5-flash",
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are a coding expert. Provide exact, working code snippets. "
                                "No explanations unless asked."
                            ),
                        },
                        {"role": "user", "content": query},
                    ],
                    max_tokens=1024,
                    temperature=0.2,
                    api_key=key,
                )
                return response.choices[0].message.content.strip()
            except Exception as inner_exc:
                if "429" in str(inner_exc) and _attempt < _max_retries - 1:
                    _wait = 2 ** _attempt  # 1s, 2s backoff
                    logger.debug("Gemini 429 — retry %d after %ds", _attempt + 1, _wait)
                    await asyncio.sleep(_wait)
                else:
                    raise

    except Exception as exc:  # noqa: BLE001
        logger.warning("Gemini mid-debate research failed: %s", exc)
        return ""


# ---------------------------------------------------------------------------
# Web research fallback
# ---------------------------------------------------------------------------


async def research_via_web(query: str, error_pattern: str) -> str:
    """Fallback: web-grounded research for novel or recurring problems.

    In production this would invoke the MCP WebSearch + WebFetch tools.
    For now, we send Gemini an augmented prompt that explicitly asks it
    to draw on current documentation rather than just training data.
    This costs the same as a regular Gemini call but produces fresher
    results for edge-case library errors.

    Args:
        query: Full research query string.
        error_pattern: Normalised error for search query construction.

    Returns:
        Advisory text string, or "" on failure.
    """
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return ""

    try:
        import litellm  # type: ignore[import]

        response = await litellm.acompletion(
            model="gemini/gemini-2.5-flash",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a coding expert with access to current documentation. "
                        "Search your knowledge for the most up-to-date solution."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Search for a solution to this error and provide the exact fix:\n\n"
                        f"{error_pattern}\n\nContext: {query[:500]}"
                    ),
                },
            ],
            max_tokens=1024,
            temperature=0.3,
            api_key=key,
        )
        return response.choices[0].message.content.strip()

    except Exception as exc:  # noqa: BLE001
        logger.warning("Web research fallback failed: %s", exc)
        return ""


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def mid_debate_research(
    task: str,
    test_output: str,
    auditor_feedback: str,
    score: float,
    prev_score: Optional[float],
    exit_code: int,
    language: str,
    existing_files: list[str],
    budget: ResearchBudget,
) -> Optional[str]:
    """Run mid-debate research and return an advisory to inject into Sapper context.

    Called by FormationRunner._run_loop_producer() after each FAIL verdict.
    Manages the Gemini/web budget internally; callers only need to pass the
    per-mission ResearchBudget instance.

    Decision flow:
        1. should_research() gate — returns None immediately if skipped
        2. Extract normalised error pattern
        3. If same error as before → escalate to web immediately
        4. Otherwise: Gemini primary → web fallback if empty
        5. Return formatted RESEARCH ADVISORY string

    Args:
        task: Mission task description.
        test_output: Raw sandbox output from this round.
        auditor_feedback: Auditor FAIL trace for this round.
        score: Auditor score for this round (0.0 – 1.0).
        prev_score: Auditor score for the previous round, or None.
        exit_code: Sandbox exit code (0 = success, non-zero = failure).
        language: Programming language ("python", "nodejs", etc.).
        existing_files: Sapper-created files so far in this mission.
        budget: Per-mission ResearchBudget instance (mutated in place).

    Returns:
        "RESEARCH ADVISORY (from Gemini|web):\\n<advice>" string, or None
        if research was skipped or produced no result.
    """
    if not should_research(score, prev_score, exit_code, budget):
        return None

    error_pattern = extract_error_pattern(test_output)
    query = build_research_query(
        task=task,
        error_pattern=error_pattern,
        test_output=test_output,
        auditor_feedback=auditor_feedback,
        language=language,
        existing_files=existing_files,
    )

    advisory = ""
    source_label = "Gemini"

    if not budget.gemini_exhausted:
        # Same error already tried with Gemini → escalate to web
        if budget.same_error_as_before(error_pattern) and not budget.web_exhausted:
            logger.info(
                "Mid-debate research: same error pattern '%s' — escalating to web",
                error_pattern[:60],
            )
            advisory = await research_via_web(query, error_pattern)
            budget.web_calls += 1
            source_label = "web"
        else:
            advisory = await research_via_gemini(query)
            budget.gemini_calls += 1
            budget.previous_error_patterns.append(error_pattern)
            source_label = "Gemini"

    # Fallback: web if Gemini gave nothing or Gemini budget already spent
    if not advisory and not budget.web_exhausted:
        advisory = await research_via_web(query, error_pattern)
        budget.web_calls += 1
        source_label = "web"

    if advisory:
        budget.previous_queries.append(query[:200])
        logger.info(
            "Mid-debate research advisory from %s (%d chars). "
            "Budget: gemini=%d/%d web=%d/%d",
            source_label,
            len(advisory),
            budget.gemini_calls,
            MAX_GEMINI_CALLS,
            budget.web_calls,
            MAX_WEB_CALLS,
        )
        return f"RESEARCH ADVISORY (from {source_label}):\n{advisory}"

    logger.debug("Mid-debate research returned no advisory")
    return None
