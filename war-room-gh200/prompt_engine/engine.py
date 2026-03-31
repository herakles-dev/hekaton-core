"""
PromptEngine — main entry point for composable, budget-enforced prompt assembly.

Usage:
    engine = PromptEngine(agents_dir=Path("war-room-gh200/agents"))
    ctx = AssemblyContext(persona="sapper", round_number=2, auditor_feedback="Fix X")
    result = engine.assemble(ctx)
    print(result.system_prompt)
    print(result.sections_included, result.sections_dropped)
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .loader import PromptTemplate, Section, load_all_templates, load_prompt_template
from .budget import annotate_token_counts, count_tokens, trim_to_budget
from .registry import AssemblyContext, evaluate_condition, substitute_variables


@dataclass
class PromptResult:
    """Output of prompt assembly — system_prompt + metadata."""
    system_prompt: str
    sections_included: list[str]
    sections_dropped: list[str]
    token_count: int
    budget_remaining: int
    version: str
    persona: str


class PromptEngine:
    """Composable, round-aware, budget-enforced prompt engine for War Room personas."""

    def __init__(
        self,
        agents_dir: Path,
        v2_dir: Optional[Path] = None,
    ):
        """Load all .prompt.md files from v2_dir (or agents_dir/v2/).

        Args:
            agents_dir: Base directory containing persona prompt files.
            v2_dir: Explicit path to v2 prompt directory. If None, uses agents_dir/v2/.
        """
        self._agents_dir = agents_dir
        self._v2_dir = v2_dir or (agents_dir / "v2")
        self._templates: dict[str, PromptTemplate] = {}

        if self._v2_dir.is_dir():
            self._templates = load_all_templates(self._v2_dir.parent)
        # If v2 dir doesn't exist, templates will be empty — assemble() will
        # raise a clear error, and callers should use assemble_v1() as fallback.

    @property
    def personas(self) -> list[str]:
        """List of loaded persona names."""
        return list(self._templates.keys())

    def has_persona(self, persona: str) -> bool:
        """Check if a persona template is loaded."""
        return persona in self._templates

    def assemble(self, context: AssemblyContext) -> PromptResult:
        """Assemble prompt for persona given context. Priority-based budget trimming."""
        persona = context.persona
        if persona not in self._templates:
            raise KeyError(
                f"No v2 template for persona '{persona}'. "
                f"Available: {list(self._templates.keys())}"
            )

        tmpl = self._templates[persona]

        # 1. Filter sections by condition
        active_sections: list[Section] = []
        for name, section in tmpl.sections.items():
            if evaluate_condition(section.condition, context):
                # Deep copy so variable substitution doesn't mutate the template
                s = deepcopy(section)
                # 2. Substitute variables
                s.content = substitute_variables(s.content, context)
                active_sections.append(s)

        # 3. Annotate token counts
        annotate_token_counts(active_sections)

        # 4. Budget-trim
        # Reserve tokens for user_msg + completion (~50% of max_tokens for system prompt)
        system_budget = tmpl.max_tokens // 2
        included, dropped = trim_to_budget(active_sections, system_budget)

        # 5. Assemble final prompt text
        parts = []
        for section in included:
            parts.append(section.content)

        system_prompt = "\n\n".join(parts)
        token_count = count_tokens(system_prompt)

        return PromptResult(
            system_prompt=system_prompt,
            sections_included=[s.name for s in included],
            sections_dropped=dropped,
            token_count=token_count,
            budget_remaining=system_budget - token_count,
            version=tmpl.version,
            persona=persona,
        )

    def assemble_v1(self, persona: str) -> str:
        """Fallback: load old .md file as-is (for regression comparison)."""
        prompt_file = self._agents_dir / f"{persona.lower()}.md"
        if prompt_file.exists():
            return prompt_file.read_text()
        raise FileNotFoundError(f"v1 persona prompt not found: {prompt_file}")

    def dry_run(self, context: AssemblyContext) -> str:
        """Preview: return formatted report of what would be included/dropped."""
        try:
            result = self.assemble(context)
        except KeyError as e:
            return f"DRY RUN FAILED: {e}"

        lines = [
            f"=== Prompt Engine Dry Run: {context.persona} ===",
            f"Version: {result.version}",
            f"Round: {context.round_number}/{context.max_rounds}",
            f"Token count: {result.token_count}",
            f"Budget remaining: {result.budget_remaining}",
            "",
            "INCLUDED SECTIONS:",
        ]
        for name in result.sections_included:
            lines.append(f"  + {name}")
        if result.sections_dropped:
            lines.append("")
            lines.append("DROPPED SECTIONS:")
            for name in result.sections_dropped:
                lines.append(f"  - {name}")
        lines.append("")
        lines.append(f"System prompt ({len(result.system_prompt)} chars):")
        lines.append("-" * 60)
        # Show first 500 chars of the prompt
        preview = result.system_prompt[:500]
        if len(result.system_prompt) > 500:
            preview += f"\n... [{len(result.system_prompt) - 500} more chars]"
        lines.append(preview)
        lines.append("-" * 60)

        return "\n".join(lines)

    def get_template(self, persona: str) -> Optional[PromptTemplate]:
        """Get the raw template for a persona (for inspection/diffing)."""
        return self._templates.get(persona)
