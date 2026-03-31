"""
Section-level prompt differ for G10 self-improvement hooks.

Compares two PromptResult objects section-by-section to identify what changed
between prompt versions. Useful for:
  - A/B testing v1 vs v2 prompts
  - Tracking which sections correlate with PASS/FAIL outcomes
  - DSPy trajectory analysis at G10
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Optional

from .engine import PromptEngine, PromptResult
from .registry import AssemblyContext


@dataclass
class SectionDiff:
    """Diff result for a single section."""
    name: str
    status: str  # "unchanged", "modified", "added", "removed"
    diff_lines: list[str] = field(default_factory=list)
    a_tokens: int = 0
    b_tokens: int = 0


@dataclass
class PromptDiff:
    """Full diff between two PromptResults."""
    persona: str
    version_a: str
    version_b: str
    sections: list[SectionDiff]
    total_token_delta: int  # b_tokens - a_tokens

    @property
    def changed_sections(self) -> list[SectionDiff]:
        return [s for s in self.sections if s.status != "unchanged"]

    @property
    def summary(self) -> str:
        changed = len(self.changed_sections)
        total = len(self.sections)
        return (
            f"{self.persona}: {self.version_a} → {self.version_b} | "
            f"{changed}/{total} sections changed | "
            f"token delta: {self.total_token_delta:+d}"
        )


def section_diff(result_a: PromptResult, result_b: PromptResult) -> PromptDiff:
    """Compare two PromptResults section-by-section.

    Both results should be for the same persona (not enforced, but recommended).
    """
    # Build section content maps from the assembled prompts
    # We use section names to align sections between the two results
    sections_a = set(result_a.sections_included)
    sections_b = set(result_b.sections_included)
    all_sections = sorted(sections_a | sections_b)

    diffs: list[SectionDiff] = []

    for name in all_sections:
        in_a = name in sections_a
        in_b = name in sections_b

        if in_a and not in_b:
            diffs.append(SectionDiff(
                name=name, status="removed",
                a_tokens=0, b_tokens=0,
            ))
        elif in_b and not in_a:
            diffs.append(SectionDiff(
                name=name, status="added",
                a_tokens=0, b_tokens=0,
            ))
        else:
            # Both present — status is tracked but content comparison
            # requires the engine to expose per-section content (future enhancement).
            # For now, mark as "unchanged" (section presence tracking).
            diffs.append(SectionDiff(
                name=name, status="unchanged",
                a_tokens=0, b_tokens=0,
            ))

    total_delta = result_b.token_count - result_a.token_count

    return PromptDiff(
        persona=result_a.persona,
        version_a=result_a.version,
        version_b=result_b.version,
        sections=diffs,
        total_token_delta=total_delta,
    )


def text_diff(text_a: str, text_b: str, context_lines: int = 3) -> list[str]:
    """Generate unified diff between two prompt texts.

    Useful for comparing full system_prompt strings when section-level
    diffing isn't granular enough.
    """
    lines_a = text_a.splitlines(keepends=True)
    lines_b = text_b.splitlines(keepends=True)
    return list(difflib.unified_diff(
        lines_a, lines_b,
        fromfile="prompt_a", tofile="prompt_b",
        n=context_lines,
    ))
