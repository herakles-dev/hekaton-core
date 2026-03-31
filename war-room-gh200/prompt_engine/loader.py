"""
Prompt template loader — parses .prompt.md files with YAML frontmatter + ## @section markers.

Format:
    ---
    name: sapper
    version: "2.0.0"
    model: Qwen2.5-Coder-32B-Instruct-AWQ
    role: builder
    max_tokens: 8192
    sections:
      role: { priority: 100, required: true }
      coding_rules: { priority: 90, required: true }
    ---

    ## @role
    You are **The Sapper**...

    ## @coding_rules
    ...
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class SectionDef:
    """Section definition from frontmatter."""
    name: str
    priority: int = 50
    required: bool = False
    condition: str = ""  # e.g. "has_target", "round > 1"


@dataclass
class Section:
    """Parsed section with content."""
    name: str
    priority: int
    required: bool
    condition: str
    content: str
    token_count: int = 0  # Filled by budget module


@dataclass
class PromptTemplate:
    """Fully parsed .prompt.md file."""
    name: str
    version: str
    model: str
    role: str
    max_tokens: int
    section_defs: dict[str, SectionDef]
    sections: dict[str, Section]
    raw_frontmatter: dict[str, Any] = field(default_factory=dict)


_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_SECTION_RE = re.compile(r"^## @(\w+)\s*$", re.MULTILINE)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter and return (metadata, remaining_text)."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError("No YAML frontmatter found (expected --- ... --- at start)")
    raw_yaml = m.group(1)
    remaining = text[m.end():]
    meta = yaml.safe_load(raw_yaml)
    if not isinstance(meta, dict):
        raise ValueError(f"Frontmatter must be a YAML mapping, got {type(meta).__name__}")
    return meta, remaining


def parse_sections(text: str, section_defs: dict[str, SectionDef]) -> dict[str, Section]:
    """Split body text on ## @name markers into Section objects."""
    sections: dict[str, Section] = {}
    matches = list(_SECTION_RE.finditer(text))

    for i, m in enumerate(matches):
        name = m.group(1)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        content = text[start:end].strip()

        sdef = section_defs.get(name, SectionDef(name=name))
        sections[name] = Section(
            name=name,
            priority=sdef.priority,
            required=sdef.required,
            condition=sdef.condition,
            content=content,
        )

    return sections


def load_prompt_template(path: Path) -> PromptTemplate:
    """Load and parse a single .prompt.md file."""
    if not path.exists():
        raise FileNotFoundError(f"Prompt template not found: {path}")

    text = path.read_text()
    meta, body = parse_frontmatter(text)

    # Parse section definitions from frontmatter
    raw_sections = meta.get("sections", {})
    section_defs: dict[str, SectionDef] = {}
    for sname, sconf in raw_sections.items():
        if isinstance(sconf, dict):
            section_defs[sname] = SectionDef(
                name=sname,
                priority=sconf.get("priority", 50),
                required=sconf.get("required", False),
                condition=sconf.get("condition", ""),
            )
        else:
            section_defs[sname] = SectionDef(name=sname)

    sections = parse_sections(body, section_defs)

    return PromptTemplate(
        name=meta.get("name", path.stem),
        version=meta.get("version", "1.0.0"),
        model=meta.get("model", ""),
        role=meta.get("role", ""),
        max_tokens=meta.get("max_tokens", 8192),
        section_defs=section_defs,
        sections=sections,
        raw_frontmatter=meta,
    )


def load_all_templates(directory: Path) -> dict[str, PromptTemplate]:
    """Load all .prompt.md files from a directory, keyed by template name."""
    templates: dict[str, PromptTemplate] = {}
    v2_dir = directory / "v2"
    search_dir = v2_dir if v2_dir.is_dir() else directory

    for path in sorted(search_dir.glob("*.prompt.md")):
        tmpl = load_prompt_template(path)
        templates[tmpl.name] = tmpl

    return templates
