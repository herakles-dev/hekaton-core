"""
Token counting and priority-based budget trimming.

Uses tiktoken cl100k_base when available (accurate for Qwen/Llama within ~5%).
Falls back to len(text) // 4 if tiktoken is not installed (common on aarch64).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .loader import Section

# Try to load tiktoken at import time
_encoder = None
try:
    import tiktoken
    _encoder = tiktoken.get_encoding("cl100k_base")
except Exception:
    pass


def count_tokens(text: str) -> int:
    """Count tokens in text. Uses tiktoken if available, else len//4."""
    if not text:
        return 0
    if _encoder is not None:
        return len(_encoder.encode(text))
    return len(text) // 4


def _estimate_chars_for_tokens(n_tokens: int) -> int:
    """Estimate character count for a given token budget."""
    if _encoder is not None:
        return n_tokens * 4  # Conservative estimate
    return n_tokens * 4


def annotate_token_counts(sections: list["Section"]) -> None:
    """Set token_count on each section in-place."""
    for s in sections:
        s.token_count = count_tokens(s.content)


def trim_to_budget(sections: list["Section"], max_tokens: int) -> tuple[list["Section"], list[str]]:
    """Greedy inclusion by priority descending. Required sections always included.

    Returns (included_sections, dropped_section_names).
    Sections in the returned list are sorted by priority descending (highest first).
    """
    required = [s for s in sections if s.required]
    optional = sorted([s for s in sections if not s.required], key=lambda s: -s.priority)

    result = list(required)
    used = sum(s.token_count for s in result)
    dropped: list[str] = []

    for section in optional:
        if used + section.token_count <= max_tokens:
            result.append(section)
            used += section.token_count
        elif section.name == "target_payload" and used + 500 < max_tokens:
            # Truncate target_payload rather than dropping entirely
            available_tokens = max_tokens - used - 100  # Reserve 100 for truncation notice
            char_budget = _estimate_chars_for_tokens(available_tokens)
            section.content = section.content[:char_budget]
            section.content += "\n... [truncated for token budget]"
            section.token_count = count_tokens(section.content)
            result.append(section)
            used += section.token_count
        else:
            dropped.append(section.name)

    # Sort result by priority descending for consistent output ordering
    result.sort(key=lambda s: -s.priority)
    return result, dropped
