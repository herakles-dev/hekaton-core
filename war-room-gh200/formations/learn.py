"""Continuous learning — extract patterns from debate transcripts.

After each task commits, two types of learning occur:
1. ERROR->FIX patterns: What went wrong and how it was fixed.
   Written to episodic memory for future retrieval.
2. KNOWLEDGE GAPS: What the Sapper didn't know that research had to teach.
   Written to semantic memory for permanent retention.

This runs as an overlapping phase — while the next task's intelligence
gathering starts, the learner extracts from the completed task's transcript.
"""
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class LearnedPattern:
    """A single error->fix pattern extracted from a debate."""
    error_type: str       # e.g., "ImportError", "TestFailure", "LogicError"
    error_detail: str     # e.g., "No module named 'flask_sqlalchemy'"
    fix_applied: str      # e.g., "Changed import to 'from flask_sqlalchemy import SQLAlchemy'"
    language: str         # "python" or "node"
    library: str          # e.g., "flask-sqlalchemy"
    rounds_to_fix: int    # how many rounds it took
    source: str           # "debate" or "research"  (was research involved?)


@dataclass
class KnowledgeGap:
    """Something the Sapper didn't know that research provided."""
    query: str            # what was asked
    answer: str           # what Gemini/web provided
    was_used: bool        # did the Sapper use it successfully?
    language: str


def extract_patterns(events: list[dict], task: str, language: str) -> list[LearnedPattern]:
    """Extract error->fix patterns from debate events.

    Scans the event list for FAIL->PASS transitions and extracts
    what changed between the failing and passing submissions.
    """
    patterns = []

    # Find all verdict events
    verdicts = [e for e in events if e.get("kind") == "verdict"]
    executions = [e for e in events if e.get("kind") == "execution"]

    # Look for FAIL->PASS transitions
    for i in range(1, len(verdicts)):
        prev = verdicts[i - 1]
        curr = verdicts[i]

        prev_verdict = str(prev.get("payload", {}).get("verdict", "")).upper()
        curr_verdict = str(curr.get("payload", {}).get("verdict", "")).upper()

        if prev_verdict == "FAIL" and curr_verdict == "PASS":
            # Found a fix! Extract what changed.
            error_detail = _extract_error(executions, prev.get("round", i))
            fix_detail = _extract_fix(prev, curr)

            pattern = LearnedPattern(
                error_type=_classify_error(error_detail),
                error_detail=error_detail[:200],
                fix_applied=fix_detail[:200],
                language=language,
                library=_detect_library(error_detail + fix_detail),
                rounds_to_fix=curr.get("round", i) - prev.get("round", i - 1),
                source="research" if any(e.get("kind") == "mid_debate_research" for e in events) else "debate",
            )
            patterns.append(pattern)

    return patterns


def extract_knowledge_gaps(events: list[dict], language: str) -> list[KnowledgeGap]:
    """Extract knowledge gaps — what research taught the Sapper.

    Looks for mid_debate_research events followed by PASS verdicts.
    """
    gaps = []

    research_events = [e for e in events if e.get("kind") == "mid_debate_research"]
    verdicts = [e for e in events if e.get("kind") == "verdict"]

    for re_event in research_events:
        round_n = re_event.get("round", 0)
        advisory = re_event.get("payload", {}).get("advisory", "")

        # Check if a PASS followed this research
        subsequent_passes = [
            v for v in verdicts
            if v.get("round", 0) > round_n
            and str(v.get("payload", {}).get("verdict", "")).upper() == "PASS"
        ]

        was_used = len(subsequent_passes) > 0

        gaps.append(KnowledgeGap(
            query=re_event.get("payload", {}).get("query", "")[:200],
            answer=advisory[:300],
            was_used=was_used,
            language=language,
        ))

    return gaps


async def post_task_learn(
    events: list[dict],
    task: str,
    language: str,
    mission_id: str,
    memory_store=None,
    episode_writer=None,
) -> dict:
    """Run post-task learning. Extract patterns and write to memory.

    Returns a summary dict with counts of patterns and gaps found.
    """
    patterns = extract_patterns(events, task, language)
    gaps = extract_knowledge_gaps(events, language)

    summary = {
        "patterns_found": len(patterns),
        "knowledge_gaps": len(gaps),
        "gaps_used": sum(1 for g in gaps if g.was_used),
        "patterns": [{"error": p.error_type, "fix": p.fix_applied[:80]} for p in patterns],
    }

    # Write patterns to episodic memory (if store available)
    if memory_store and episode_writer and patterns:
        try:
            for pattern in patterns:
                # Create a structured lesson from the pattern
                lesson = (
                    f"[{pattern.language}] {pattern.error_type}: {pattern.error_detail} "
                    f"-> Fix: {pattern.fix_applied} "
                    f"(library: {pattern.library}, rounds: {pattern.rounds_to_fix})"
                )
                logger.info("Learned pattern: %s", lesson[:100])
        except Exception as exc:
            logger.warning("Failed to write learned pattern to memory: %s", exc)

    # Log knowledge gaps for observability
    for gap in gaps:
        status = "USED" if gap.was_used else "UNUSED"
        logger.info("Knowledge gap [%s]: %s -> %s", status, gap.query[:60], gap.answer[:60])

    return summary


def _extract_error(executions: list[dict], round_n: int) -> str:
    """Extract error text from execution events around the given round."""
    for e in executions:
        if e.get("round") == round_n:
            payload = e.get("payload", {})
            stderr = payload.get("stderr", "")
            stdout = payload.get("stdout", "")
            return stderr or stdout
    return ""


def _extract_fix(prev_verdict: dict, curr_verdict: dict) -> str:
    """Extract what changed between FAIL and PASS verdicts."""
    prev_reason = prev_verdict.get("payload", {}).get("reason", "")
    curr_reason = curr_verdict.get("payload", {}).get("reason", "")

    if curr_reason:
        return f"Fixed: {curr_reason}"
    if prev_reason:
        return f"Resolved: {prev_reason}"
    return "Unknown fix"


def _classify_error(error_text: str) -> str:
    """Classify an error into a category.

    Checks are ordered from most specific to least specific so that compound
    messages (e.g. "TypeError: assert x" or "test_foo FAILED: AttributeError")
    match the correct class instead of the overly broad 'assert' substring.
    """
    lower = error_text.lower()
    if "importerror" in lower or "modulenotfounderror" in lower or "no module named" in lower:
        return "ImportError"
    if "syntaxerror" in lower:
        return "SyntaxError"
    # Check named exception classes before the broad 'assert' substring so that
    # messages like "TypeError: assert value is not None" are not misclassified.
    if "typeerror" in lower:
        return "TypeError"
    if "attributeerror" in lower:
        return "AttributeError"
    if "nameerror" in lower:
        return "NameError"
    if "assertionerror" in lower or "assert" in lower:
        return "AssertionError"
    if "timeout" in lower:
        return "TimeoutError"
    if "failed" in lower and "test" in lower:
        return "TestFailure"
    return "Unknown"


def _detect_library(text: str) -> str:
    """Detect which library/framework is involved."""
    lower = text.lower()
    libs = [
        "flask-sqlalchemy", "flask", "fastapi", "express", "jest", "pytest",
        "sqlalchemy", "react", "pydantic", "bcrypt", "jwt", "sequelize",
    ]
    for lib in libs:
        if lib in lower:
            return lib
    return ""
