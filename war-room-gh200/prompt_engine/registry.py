"""
SectionRegistry — condition evaluation and variable substitution for prompt sections.

Conditions are simple expressions evaluated against an AssemblyContext:
  - "has_target"     → context.target_payload is non-empty
  - "has_language"   → context.language is non-empty
  - "has_memory"     → context.memory_context is non-empty
  - "has_grounding"  → context.grounding_rules is non-empty
  - "round > 1"      → context.round_number > 1
  - ""               → always true (unconditional)

Variables use ${name} syntax, resolved from AssemblyContext fields + custom_vars.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_VAR_RE = re.compile(r"\$\{(\w+)\}")
_COMPARISON_RE = re.compile(r"^(\w+)\s*(>|<|>=|<=|==|!=)\s*(\d+)$")


@dataclass
class AssemblyContext:
    """Everything needed to assemble a prompt at a specific moment."""
    persona: str
    round_number: int = 1
    max_rounds: int = 5
    target_payload: str = ""
    language: str = "python"
    language_hints: str = ""
    memory_context: str = ""
    auditor_feedback: str = ""
    execution_results: str = ""
    grounding_rules: str = ""
    custom_vars: dict[str, str] = field(default_factory=dict)

    def to_var_dict(self) -> dict[str, str]:
        """Flatten context into variable substitution dict."""
        d = {
            "persona": self.persona,
            "round_number": str(self.round_number),
            "max_rounds": str(self.max_rounds),
            "target_payload": self.target_payload,
            "language": self.language,
            "language_hints": self.language_hints,
            "memory_context": self.memory_context,
            "auditor_feedback": self.auditor_feedback,
            "execution_results": self.execution_results,
            "grounding_rules": self.grounding_rules,
        }
        d.update(self.custom_vars)
        return d


def evaluate_condition(condition: str, context: AssemblyContext) -> bool:
    """Evaluate a section condition against the assembly context.

    Returns True if the section should be included.
    """
    if not condition:
        return True

    cond = condition.strip()

    # has_* checks
    if cond == "has_target":
        return bool(context.target_payload)
    if cond == "has_language":
        return bool(context.language)
    if cond == "has_memory":
        return bool(context.memory_context)
    if cond == "has_grounding":
        return bool(context.grounding_rules)
    if cond == "has_feedback":
        return bool(context.auditor_feedback)
    if cond == "has_execution":
        return bool(context.execution_results)

    # Comparison checks: "round > 1", "round_number >= 2", etc.
    m = _COMPARISON_RE.match(cond)
    if m:
        var_name, op, val_str = m.group(1), m.group(2), m.group(3)
        val = int(val_str)
        # Map common aliases
        ctx_val = _get_numeric_var(var_name, context)
        if ctx_val is None:
            return False
        ops = {
            ">": ctx_val > val,
            "<": ctx_val < val,
            ">=": ctx_val >= val,
            "<=": ctx_val <= val,
            "==": ctx_val == val,
            "!=": ctx_val != val,
        }
        return ops.get(op, False)

    # Unknown condition — default to False (don't include)
    return False


def _get_numeric_var(name: str, context: AssemblyContext) -> int | None:
    """Get a numeric variable from context by name."""
    aliases = {
        "round": "round_number",
        "round_number": "round_number",
        "max_rounds": "max_rounds",
    }
    attr = aliases.get(name, name)
    val = getattr(context, attr, None)
    if isinstance(val, int):
        return val
    return None


def substitute_variables(text: str, context: AssemblyContext) -> str:
    """Replace ${var_name} patterns with values from context.

    Unresolved variables are left as-is (no error).
    """
    var_dict = context.to_var_dict()

    def _replace(m: re.Match) -> str:
        key = m.group(1)
        return var_dict.get(key, m.group(0))

    return _VAR_RE.sub(_replace, text)
