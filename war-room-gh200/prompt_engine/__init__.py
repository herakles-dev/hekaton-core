"""
Hekaton Prompt Engine — composable, round-aware, budget-enforced prompt assembly.

Usage:
    from prompt_engine import PromptEngine, AssemblyContext, PromptResult
    engine = PromptEngine(agents_dir=Path("war-room-gh200/agents"))
    result = engine.assemble(AssemblyContext(persona="sapper", round_number=2))
"""
from .engine import PromptEngine, PromptResult
from .registry import AssemblyContext
from .differ import section_diff, text_diff, PromptDiff, SectionDiff

__all__ = [
    "PromptEngine",
    "PromptResult",
    "AssemblyContext",
    "section_diff",
    "text_diff",
    "PromptDiff",
    "SectionDiff",
]
