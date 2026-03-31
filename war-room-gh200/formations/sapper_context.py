"""Sapper context builder — structured summary of old debate rounds.

Replaces flat truncation (dropping all but the last 2 feedbacks) with a
per-round structured summary that preserves error context while keeping the
token budget under control.

Format produced
---------------
  conversation[0]  : original directive (goal) — always verbatim
  conversation[1]  : structured summary block for rounds 1..N-2
  conversation[-2] : verbatim feedback for round N-1
  conversation[-1] : verbatim feedback for round N

When there are 0-2 feedback entries the conversation is returned unchanged
(backwards-compatible identity behaviour).

Usage
-----
    from war_room_gh200.formations.sapper_context import build_sapper_context

    conversation = build_sapper_context(
        goal=directive.task,
        conversation=conversation,
        round_n=round_n,
        max_verbatim_rounds=2,
        max_summary_tokens=500,
    )
"""

from __future__ import annotations

import re
from typing import List

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_FILE_PATTERN = re.compile(r"(?:created?|wrote?|modified?|updated?)\s+([\w/.\-]+\.\w+)", re.I)
_ERROR_PATTERN = re.compile(
    r"(Error|Exception|Traceback|FAILED|assert|ImportError|SyntaxError|TypeError"
    r"|AttributeError|NameError|KeyError|ValueError|RuntimeError|ModuleNotFoundError"
    r"|test.*fail|fail.*test)[^\n]{0,120}",
    re.I,
)
_FIX_PATTERN = re.compile(
    r"(?:fix(?:ed)?|resolv(?:ed)?|address(?:ed)?|patch(?:ed)?|corrected?)[^\n]{0,80}",
    re.I,
)


def _summarise_feedback(feedback_text: str, round_num: int) -> str:
    """Produce a one-to-three line summary of a single round's feedback string.

    Extracts:
    - File names the Sapper worked on
    - Error patterns reported by the Auditor
    - Fix attempts

    Falls back to a truncated excerpt when no patterns match.
    """
    # File names mentioned (limit to 3)
    files = _FILE_PATTERN.findall(feedback_text)
    files_str = ", ".join(files[:3]) if files else ""

    # Error patterns (limit to 2, up to 80 chars each)
    errors = _ERROR_PATTERN.findall(feedback_text)
    error_str = "; ".join(e[:80].strip() for e in errors[:2]) if errors else ""

    # Fix attempts (limit to 1)
    fixes = _FIX_PATTERN.findall(feedback_text)
    fix_str = fixes[0][:80].strip() if fixes else ""

    parts: list[str] = [f"Round {round_num}:"]
    if files_str:
        parts.append(f"files={files_str}")
    if error_str:
        parts.append(f"errors=[{error_str}]")
    if fix_str:
        parts.append(f"fix=[{fix_str}]")

    # Fallback: use first 120 chars of the feedback if nothing matched
    if len(parts) == 1:
        excerpt = feedback_text.replace("\n", " ")[:120].strip()
        parts.append(excerpt)

    return " | ".join(parts)


def _approx_tokens(text: str) -> int:
    """Approximate token count as character count / 4."""
    return len(text) // 4


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_sapper_context(
    goal: str,
    conversation: List[str],
    round_n: int,
    max_verbatim_rounds: int = 2,
    max_summary_tokens: int = 500,
) -> List[str]:
    """Build Sapper context with structured summary of old rounds + verbatim recent rounds.

    Parameters
    ----------
    goal:
        The original project directive.  Must equal ``conversation[0]`` — kept
        for clarity but the function always preserves ``conversation[0]`` as-is.
    conversation:
        Current flat conversation list: [directive, feedback1, feedback2, …].
        Index 0 is always the directive; indices 1+ are per-round feedback strings.
    round_n:
        The *current* (upcoming) round number.  Used only for labelling.
    max_verbatim_rounds:
        How many of the most-recent feedback entries to keep verbatim.
        Default 2.  Must be >= 1.
    max_summary_tokens:
        Approximate token budget for the summary block.  Summaries are trimmed
        to fit when over budget.

    Returns
    -------
    list[str]
        Reconstructed conversation.  Has the form:
          [directive, <summary-block>, *verbatim_feedbacks]
        or just [directive, *feedbacks] when len(conversation) <= max_verbatim_rounds + 1.
    """
    if not conversation:
        return []

    if max_verbatim_rounds < 1:
        max_verbatim_rounds = 1

    # Separate directive from feedbacks
    directive = conversation[0]
    feedbacks = conversation[1:]  # may be empty

    # Identity path — not enough history to summarise
    if len(feedbacks) <= max_verbatim_rounds:
        return list(conversation)

    # Split feedbacks into "to summarise" and "keep verbatim"
    verbatim_feedbacks = feedbacks[-max_verbatim_rounds:]
    old_feedbacks = feedbacks[:-max_verbatim_rounds]

    # Build per-round summary lines
    # round numbers: feedback[0] is the failure from round 1, etc.
    first_old_round = 1
    last_old_round = first_old_round + len(old_feedbacks) - 1

    summary_lines: list[str] = []
    token_budget = max_summary_tokens

    for idx, fb in enumerate(old_feedbacks):
        r = first_old_round + idx
        line = _summarise_feedback(fb, r)
        line_tokens = _approx_tokens(line)
        if token_budget - line_tokens < 0:
            # Budget exhausted — add a truncation notice and stop
            remaining = len(old_feedbacks) - idx
            summary_lines.append(
                f"  ... [{remaining} earlier round(s) omitted — token budget reached]"
            )
            break
        summary_lines.append(f"  {line}")
        token_budget -= line_tokens

    header = (
        f"[Conversation summary — rounds {first_old_round}–{last_old_round} "
        f"({len(old_feedbacks)} revision(s))]\n"
    )
    summary_block = header + "\n".join(summary_lines)

    return [directive, summary_block] + list(verbatim_feedbacks)
