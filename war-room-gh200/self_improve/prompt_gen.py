"""Prompt generator for Hekaton self-improvement scaffold.

DSPy-style prompt mutation from trajectory patterns. Uses OPRO meta-prompt
pattern to generate targeted mutations via an external LLM (Gemini API).

Mutation strategies:
- targeted_fix: patch specific failure patterns
- generalize: abstract from successful trajectories
- combine: merge best sections from top-k prompt versions
- simplify: reduce prompt length while preserving PASS rate

Track 2 — Gate G10.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# Maximum prompt length in characters (not tokens — rough proxy).
_MAX_PROMPT_CHARS = 12000  # ~3000 tokens


@dataclass
class CandidatePrompt:
    """A candidate prompt mutation."""

    persona: str
    prompt_text: str
    mutation_strategy: str
    mutation_reason: str
    parent_version: Optional[int] = None


# OPRO-style meta-prompt template.
_META_PROMPT_TEMPLATE = """\
You are optimizing system prompts for an AI coding agent in a multi-agent debate system.

## Current Prompt (version {current_version}, pass_rate: {current_pass_rate:.0%})
{current_prompt}

## Top Performing Versions
{top_versions_section}

## Recent Failure Patterns
{failure_summary}

## Task
Generate an improved version of the system prompt that:
1. Preserves what works in the current prompt
2. Addresses the failure patterns listed above
3. Stays under {max_chars} characters
4. Makes targeted changes — do NOT rewrite the entire prompt

Strategy: {strategy}
{strategy_instructions}

Output ONLY the new system prompt text. No explanations, no markdown fences."""

_STRATEGY_INSTRUCTIONS = {
    "targeted_fix": (
        "Add explicit instructions that directly address the most common failure "
        "pattern. For example, if imports fail, add a 'Required packages' section. "
        "If test infrastructure breaks, add a 'Test setup' checklist."
    ),
    "generalize": (
        "Extract common patterns from successful missions and reinforce them. "
        "Add templates or checklists that successful outputs share."
    ),
    "combine": (
        "Take the strongest sections from the top-performing versions and "
        "combine them into a single prompt. Resolve any contradictions by "
        "keeping the version with the higher pass rate."
    ),
    "simplify": (
        "Reduce prompt length by removing redundant instructions, merging "
        "overlapping sections, and eliminating vague guidance. Every remaining "
        "instruction must be concrete and testable."
    ),
}


def _format_top_versions(versions: list[dict]) -> str:
    """Format top versions for the meta-prompt.

    Args:
        versions: List of dicts with keys: version, pass_rate, prompt_text.

    Returns:
        Formatted string section.
    """
    if not versions:
        return "(No previous versions with staging data)"

    parts = []
    for v in versions[:3]:
        rate = v.get("pass_rate", 0)
        ver = v.get("version", "?")
        text = v.get("prompt_text", "")
        # Show first 500 chars of each version.
        preview = text[:500] + "..." if len(text) > 500 else text
        parts.append(f"### Version {ver} (pass_rate: {rate:.0%})\n{preview}")

    return "\n\n".join(parts)


class PromptGenerator:
    """Generate candidate prompt mutations from trajectory analysis.

    Uses an external LLM (via OpenAI-compatible API) to generate mutations.
    Default: Gemini Flash via the hybrid router.

    Usage::

        generator = PromptGenerator(api_base="http://localhost:4000/v1", api_key="sk-...")
        candidates = generator.generate(
            persona="sapper",
            current_prompt="You are the Sapper...",
            current_version=3,
            current_pass_rate=0.50,
            failure_summary="Recent failures: 3/5 IMPORT errors...",
            top_versions=[...],
            strategies=["targeted_fix", "combine"],
        )
    """

    def __init__(
        self,
        api_base: str = "http://localhost:4000/v1",
        api_key: str = "sk-hekaton",
        model: str = "gemini-2.5-flash",
        max_prompt_chars: int = _MAX_PROMPT_CHARS,
    ):
        """Initialize the prompt generator.

        Args:
            api_base: OpenAI-compatible API base URL (LiteLLM proxy or direct).
            api_key: API key for the mutation LLM.
            model: Model to use for generating mutations.
            max_prompt_chars: Maximum characters for generated prompts.
        """
        self.api_base = api_base
        self.api_key = api_key
        self.model = model
        self.max_prompt_chars = max_prompt_chars

    def generate(
        self,
        persona: str,
        current_prompt: str,
        current_version: int,
        current_pass_rate: float,
        failure_summary: str,
        top_versions: Optional[list[dict]] = None,
        strategies: Optional[list[str]] = None,
    ) -> list[CandidatePrompt]:
        """Generate candidate prompt mutations.

        Args:
            persona: Target persona (architect/sapper/auditor).
            current_prompt: Current active system prompt text.
            current_version: Current version number.
            current_pass_rate: Current production PASS rate.
            failure_summary: Output from TrajectoryAnalyser.get_failure_summary().
            top_versions: Top-performing versions from PromptStore.get_top_versions().
                Each dict: {version, pass_rate, prompt_text}.
            strategies: Mutation strategies to use. Default: ["targeted_fix"].

        Returns:
            List of CandidatePrompt, one per strategy.
        """
        if strategies is None:
            strategies = ["targeted_fix"]

        candidates = []
        for strategy in strategies:
            try:
                candidate = self._generate_single(
                    persona=persona,
                    current_prompt=current_prompt,
                    current_version=current_version,
                    current_pass_rate=current_pass_rate,
                    failure_summary=failure_summary,
                    top_versions=top_versions or [],
                    strategy=strategy,
                )
                if candidate:
                    candidates.append(candidate)
            except Exception as exc:
                logger.warning(
                    "Failed to generate %s mutation for %s: %s",
                    strategy,
                    persona,
                    exc,
                )

        return candidates

    def _generate_single(
        self,
        persona: str,
        current_prompt: str,
        current_version: int,
        current_pass_rate: float,
        failure_summary: str,
        top_versions: list[dict],
        strategy: str,
    ) -> Optional[CandidatePrompt]:
        """Generate a single candidate using one strategy.

        Returns:
            CandidatePrompt or None if generation fails.
        """
        strategy_instructions = _STRATEGY_INSTRUCTIONS.get(
            strategy,
            _STRATEGY_INSTRUCTIONS["targeted_fix"],
        )

        meta_prompt = _META_PROMPT_TEMPLATE.format(
            current_version=current_version,
            current_pass_rate=current_pass_rate,
            current_prompt=current_prompt[:3000],  # Truncate for context window
            top_versions_section=_format_top_versions(top_versions),
            failure_summary=failure_summary,
            max_chars=self.max_prompt_chars,
            strategy=strategy,
            strategy_instructions=strategy_instructions,
        )

        generated_text = self._call_llm(meta_prompt)
        if not generated_text:
            return None

        # Truncate if too long.
        if len(generated_text) > self.max_prompt_chars:
            logger.warning(
                "Generated prompt too long (%d chars > %d) — truncating.",
                len(generated_text),
                self.max_prompt_chars,
            )
            generated_text = generated_text[: self.max_prompt_chars]

        return CandidatePrompt(
            persona=persona,
            prompt_text=generated_text,
            mutation_strategy=strategy,
            mutation_reason=f"Auto-generated via {strategy} from failure analysis",
            parent_version=current_version,
        )

    def _call_llm(self, prompt: str) -> Optional[str]:
        """Call the mutation LLM via OpenAI-compatible API.

        Returns:
            Generated text or None on failure.
        """
        try:
            import httpx
        except ImportError:
            # Fallback to requests.
            import requests as httpx_fallback

            return self._call_llm_requests(prompt, httpx_fallback)

        try:
            response = httpx.post(
                f"{self.api_base}/chat/completions",
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.7,
                    "max_tokens": 4096,
                },
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=120.0,
            )
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            logger.error("LLM API call failed: %s", exc)
            return None

    def _call_llm_requests(self, prompt: str, requests_mod) -> Optional[str]:
        """Fallback LLM call using requests library."""
        try:
            response = requests_mod.post(
                f"{self.api_base}/chat/completions",
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.7,
                    "max_tokens": 4096,
                },
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=120,
            )
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            logger.error("LLM API call failed (requests): %s", exc)
            return None

    def generate_from_template(
        self,
        persona: str,
        current_prompt: str,
        current_version: int,
        patch_section: str,
        patch_content: str,
    ) -> CandidatePrompt:
        """Generate a candidate by patching a specific section.

        Simpler than full LLM-based generation — directly injects content
        into the prompt. Useful for known fixes (e.g., adding package lists).

        Args:
            persona: Target persona.
            current_prompt: Current prompt text.
            current_version: Current version number.
            patch_section: Section header to insert after (e.g., "## Output Format").
            patch_content: Content to add after the section header.

        Returns:
            CandidatePrompt with the patched text.
        """
        # Find the section and insert after it.
        if patch_section in current_prompt:
            idx = current_prompt.index(patch_section) + len(patch_section)
            # Find the end of the line.
            newline_idx = current_prompt.index("\n", idx) if "\n" in current_prompt[idx:] else len(current_prompt)
            patched = (
                current_prompt[: newline_idx + 1]
                + "\n"
                + patch_content
                + "\n"
                + current_prompt[newline_idx + 1:]
            )
        else:
            # Append to end.
            patched = current_prompt + "\n\n" + patch_section + "\n" + patch_content

        return CandidatePrompt(
            persona=persona,
            prompt_text=patched,
            mutation_strategy="targeted_fix",
            mutation_reason=f"Manual patch: added content after '{patch_section}'",
            parent_version=current_version,
        )
