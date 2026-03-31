"""
Unit tests for the Hekaton Prompt Engine (Sprint 10).

Tests: loader, budget, registry, engine assembly, dry_run, v1 fallback, differ.
"""
import os
import textwrap
from pathlib import Path

import pytest

_HEKATON_ROOT = Path(__file__).parents[2]

from prompt_engine.loader import (
    parse_frontmatter,
    parse_sections,
    load_prompt_template,
    SectionDef,
)
from prompt_engine.budget import count_tokens, annotate_token_counts, trim_to_budget
from prompt_engine.registry import (
    AssemblyContext,
    evaluate_condition,
    substitute_variables,
)
from prompt_engine.engine import PromptEngine, PromptResult
from prompt_engine.differ import section_diff, text_diff
from prompt_engine.loader import Section


# ── Fixtures ──────────────────────────────────────────────────────────────────

AGENTS_DIR = _HEKATON_ROOT / "war-room-gh200" / "agents"

SAMPLE_PROMPT_MD = textwrap.dedent("""\
    ---
    name: test_persona
    version: "1.0.0"
    model: test-model
    role: tester
    max_tokens: 4096
    sections:
      role: { priority: 100, required: true }
      rules: { priority: 90, required: true }
      target_payload: { priority: 70, condition: "has_target" }
      memory_context: { priority: 50, condition: "has_memory" }
    ---

    ## @role
    You are a test persona.

    ## @rules
    Follow these rules strictly.

    ## @target_payload
    ${target_payload}

    ## @memory_context
    ${memory_context}
""")


@pytest.fixture
def sample_prompt_file(tmp_path):
    """Write a sample .prompt.md file and return its path."""
    p = tmp_path / "v2" / "test_persona.prompt.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(SAMPLE_PROMPT_MD)
    return p


@pytest.fixture
def engine_with_sample(sample_prompt_file):
    """Create a PromptEngine from the sample prompt file."""
    agents_dir = sample_prompt_file.parent.parent
    return PromptEngine(agents_dir)


# ── Loader Tests ──────────────────────────────────────────────────────────────

class TestLoader:
    def test_parse_frontmatter_basic(self):
        meta, body = parse_frontmatter(SAMPLE_PROMPT_MD)
        assert meta["name"] == "test_persona"
        assert meta["version"] == "1.0.0"
        assert meta["max_tokens"] == 4096
        assert "role" in meta["sections"]
        assert "## @role" in body

    def test_parse_frontmatter_missing(self):
        with pytest.raises(ValueError, match="No YAML frontmatter"):
            parse_frontmatter("No frontmatter here")

    def test_parse_frontmatter_invalid_yaml(self):
        with pytest.raises(ValueError):
            parse_frontmatter("---\n- just a list\n---\nbody")

    def test_parse_sections(self):
        _, body = parse_frontmatter(SAMPLE_PROMPT_MD)
        defs = {
            "role": SectionDef(name="role", priority=100, required=True),
            "rules": SectionDef(name="rules", priority=90, required=True),
            "target_payload": SectionDef(name="target_payload", priority=70, condition="has_target"),
            "memory_context": SectionDef(name="memory_context", priority=50, condition="has_memory"),
        }
        sections = parse_sections(body, defs)
        assert "role" in sections
        assert "rules" in sections
        assert "target_payload" in sections
        assert sections["role"].required is True
        assert sections["role"].priority == 100
        assert "test persona" in sections["role"].content

    def test_load_prompt_template(self, sample_prompt_file):
        tmpl = load_prompt_template(sample_prompt_file)
        assert tmpl.name == "test_persona"
        assert tmpl.version == "1.0.0"
        assert len(tmpl.sections) == 4
        assert tmpl.max_tokens == 4096

    def test_load_prompt_template_missing(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_prompt_template(tmp_path / "nonexistent.prompt.md")

    def test_load_real_v2_templates(self):
        """Verify all 4 real v2 persona files parse correctly."""
        v2_dir = AGENTS_DIR / "v2"
        if not v2_dir.is_dir():
            pytest.skip("v2 directory not found")
        for persona in ["architect", "sapper", "auditor", "scribe"]:
            path = v2_dir / f"{persona}.prompt.md"
            tmpl = load_prompt_template(path)
            assert tmpl.name == persona
            assert tmpl.version == "2.0.0"
            assert len(tmpl.sections) >= 3


# ── Budget Tests ──────────────────────────────────────────────────────────────

class TestBudget:
    def test_count_tokens_empty(self):
        assert count_tokens("") == 0

    def test_count_tokens_nonempty(self):
        tokens = count_tokens("Hello, world!")
        assert tokens > 0

    def test_annotate_token_counts(self):
        sections = [
            Section(name="a", priority=100, required=True, condition="",
                    content="Short text"),
            Section(name="b", priority=50, required=False, condition="",
                    content="Another piece of text that is longer"),
        ]
        annotate_token_counts(sections)
        assert sections[0].token_count > 0
        assert sections[1].token_count > sections[0].token_count

    def test_trim_required_always_included(self):
        sections = [
            Section(name="required", priority=100, required=True, condition="",
                    content="x" * 1000, token_count=250),
            Section(name="optional", priority=50, required=False, condition="",
                    content="y" * 100, token_count=25),
        ]
        included, dropped = trim_to_budget(sections, max_tokens=300)
        names = [s.name for s in included]
        assert "required" in names
        assert "optional" in names
        assert len(dropped) == 0

    def test_trim_drops_low_priority(self):
        sections = [
            Section(name="high", priority=100, required=True, condition="",
                    content="x" * 400, token_count=100),
            Section(name="low", priority=10, required=False, condition="",
                    content="y" * 4000, token_count=1000),
        ]
        included, dropped = trim_to_budget(sections, max_tokens=200)
        names = [s.name for s in included]
        assert "high" in names
        assert "low" not in names
        assert "low" in dropped

    def test_trim_target_payload_truncated(self):
        sections = [
            Section(name="role", priority=100, required=True, condition="",
                    content="Role text", token_count=10),
            Section(name="target_payload", priority=70, required=False, condition="",
                    content="x" * 10000, token_count=2500),
        ]
        included, dropped = trim_to_budget(sections, max_tokens=600)
        names = [s.name for s in included]
        assert "target_payload" in names
        tp = [s for s in included if s.name == "target_payload"][0]
        assert "truncated for token budget" in tp.content
        assert len(dropped) == 0

    def test_trim_sorted_by_priority(self):
        sections = [
            Section(name="low", priority=10, required=False, condition="",
                    content="low", token_count=1),
            Section(name="high", priority=100, required=True, condition="",
                    content="high", token_count=1),
            Section(name="mid", priority=50, required=False, condition="",
                    content="mid", token_count=1),
        ]
        included, _ = trim_to_budget(sections, max_tokens=100)
        assert included[0].name == "high"
        assert included[1].name == "mid"
        assert included[2].name == "low"


# ── Registry Tests ────────────────────────────────────────────────────────────

class TestRegistry:
    def test_condition_empty(self):
        ctx = AssemblyContext(persona="test")
        assert evaluate_condition("", ctx) is True

    def test_condition_has_target_true(self):
        ctx = AssemblyContext(persona="test", target_payload="some data")
        assert evaluate_condition("has_target", ctx) is True

    def test_condition_has_target_false(self):
        ctx = AssemblyContext(persona="test", target_payload="")
        assert evaluate_condition("has_target", ctx) is False

    def test_condition_has_memory(self):
        ctx = AssemblyContext(persona="test", memory_context="prior knowledge")
        assert evaluate_condition("has_memory", ctx) is True

    def test_condition_has_language(self):
        ctx = AssemblyContext(persona="test", language="python")
        assert evaluate_condition("has_language", ctx) is True

    def test_condition_round_gt_1_true(self):
        ctx = AssemblyContext(persona="test", round_number=3)
        assert evaluate_condition("round > 1", ctx) is True

    def test_condition_round_gt_1_false(self):
        ctx = AssemblyContext(persona="test", round_number=1)
        assert evaluate_condition("round > 1", ctx) is False

    def test_condition_comparison_eq(self):
        ctx = AssemblyContext(persona="test", round_number=5)
        assert evaluate_condition("round == 5", ctx) is True
        assert evaluate_condition("round == 4", ctx) is False

    def test_condition_unknown(self):
        ctx = AssemblyContext(persona="test")
        assert evaluate_condition("unknown_condition", ctx) is False

    def test_substitute_variables(self):
        ctx = AssemblyContext(persona="sapper", language="python", round_number=3)
        text = "Language: ${language}, round ${round_number}"
        result = substitute_variables(text, ctx)
        assert result == "Language: python, round 3"

    def test_substitute_unresolved_left_as_is(self):
        ctx = AssemblyContext(persona="test")
        text = "Hello ${unknown_var}"
        result = substitute_variables(text, ctx)
        assert result == "Hello ${unknown_var}"

    def test_substitute_custom_vars(self):
        ctx = AssemblyContext(persona="test", custom_vars={"my_key": "my_value"})
        text = "Value: ${my_key}"
        result = substitute_variables(text, ctx)
        assert result == "Value: my_value"

    def test_context_to_var_dict(self):
        ctx = AssemblyContext(
            persona="sapper", language="node", round_number=2,
            target_payload="payload data",
        )
        d = ctx.to_var_dict()
        assert d["persona"] == "sapper"
        assert d["language"] == "node"
        assert d["round_number"] == "2"
        assert d["target_payload"] == "payload data"


# ── Engine Tests ──────────────────────────────────────────────────────────────

class TestEngine:
    def test_assemble_basic(self, engine_with_sample):
        ctx = AssemblyContext(persona="test_persona")
        result = engine_with_sample.assemble(ctx)
        assert isinstance(result, PromptResult)
        assert "test persona" in result.system_prompt
        assert "role" in result.sections_included
        assert "rules" in result.sections_included
        assert result.token_count > 0
        assert result.version == "1.0.0"

    def test_assemble_with_target(self, engine_with_sample):
        ctx = AssemblyContext(
            persona="test_persona",
            target_payload="important target data",
        )
        result = engine_with_sample.assemble(ctx)
        assert "target_payload" in result.sections_included
        assert "important target data" in result.system_prompt

    def test_assemble_without_target(self, engine_with_sample):
        ctx = AssemblyContext(persona="test_persona", target_payload="")
        result = engine_with_sample.assemble(ctx)
        assert "target_payload" not in result.sections_included

    def test_assemble_with_memory(self, engine_with_sample):
        ctx = AssemblyContext(
            persona="test_persona",
            memory_context="past mission knowledge",
        )
        result = engine_with_sample.assemble(ctx)
        assert "memory_context" in result.sections_included
        assert "past mission knowledge" in result.system_prompt

    def test_assemble_unknown_persona(self, engine_with_sample):
        ctx = AssemblyContext(persona="nonexistent")
        with pytest.raises(KeyError, match="nonexistent"):
            engine_with_sample.assemble(ctx)

    def test_dry_run(self, engine_with_sample):
        ctx = AssemblyContext(persona="test_persona")
        output = engine_with_sample.dry_run(ctx)
        assert "Dry Run" in output
        assert "test_persona" in output
        assert "INCLUDED SECTIONS" in output

    def test_dry_run_unknown_persona(self, engine_with_sample):
        ctx = AssemblyContext(persona="missing")
        output = engine_with_sample.dry_run(ctx)
        assert "FAILED" in output

    def test_v1_fallback(self):
        """Test that assemble_v1 loads old .md files."""
        if not (AGENTS_DIR / "sapper.md").exists():
            pytest.skip("sapper.md not found")
        engine = PromptEngine(AGENTS_DIR)
        v1 = engine.assemble_v1("sapper")
        assert "The Sapper" in v1

    def test_v1_fallback_missing(self, tmp_path):
        engine = PromptEngine(tmp_path)
        with pytest.raises(FileNotFoundError):
            engine.assemble_v1("nonexistent")

    def test_has_persona(self, engine_with_sample):
        assert engine_with_sample.has_persona("test_persona")
        assert not engine_with_sample.has_persona("missing")

    def test_real_personas_assemble(self):
        """Verify all 4 real v2 personas assemble without error."""
        v2_dir = AGENTS_DIR / "v2"
        if not v2_dir.is_dir():
            pytest.skip("v2 directory not found")
        engine = PromptEngine(AGENTS_DIR)
        for persona in ["architect", "sapper", "auditor", "scribe"]:
            ctx = AssemblyContext(persona=persona)
            result = engine.assemble(ctx)
            assert result.persona == persona
            assert result.token_count > 0
            assert len(result.sections_included) >= 3

    def test_sapper_round_revision(self):
        """Sapper round_revision section only included when round > 1."""
        v2_dir = AGENTS_DIR / "v2"
        if not v2_dir.is_dir():
            pytest.skip("v2 directory not found")
        engine = PromptEngine(AGENTS_DIR)

        # Round 1 — no revision section
        ctx1 = AssemblyContext(persona="sapper", round_number=1)
        r1 = engine.assemble(ctx1)
        assert "round_revision" not in r1.sections_included

        # Round 2 — revision section included
        ctx2 = AssemblyContext(
            persona="sapper", round_number=2,
            auditor_feedback="Fix the test assertion",
        )
        r2 = engine.assemble(ctx2)
        assert "round_revision" in r2.sections_included
        assert "Fix the test assertion" in r2.system_prompt


# ── Differ Tests ──────────────────────────────────────────────────────────────

class TestDiffer:
    def test_section_diff_identical(self, engine_with_sample):
        ctx = AssemblyContext(persona="test_persona")
        r1 = engine_with_sample.assemble(ctx)
        r2 = engine_with_sample.assemble(ctx)
        diff = section_diff(r1, r2)
        assert diff.total_token_delta == 0
        assert all(s.status == "unchanged" for s in diff.sections)

    def test_section_diff_added(self, engine_with_sample):
        ctx_no_target = AssemblyContext(persona="test_persona")
        ctx_with_target = AssemblyContext(
            persona="test_persona", target_payload="data"
        )
        r1 = engine_with_sample.assemble(ctx_no_target)
        r2 = engine_with_sample.assemble(ctx_with_target)
        diff = section_diff(r1, r2)
        added = [s for s in diff.sections if s.status == "added"]
        assert len(added) >= 1
        assert any(s.name == "target_payload" for s in added)

    def test_section_diff_summary(self, engine_with_sample):
        ctx = AssemblyContext(persona="test_persona")
        r1 = engine_with_sample.assemble(ctx)
        r2 = engine_with_sample.assemble(ctx)
        diff = section_diff(r1, r2)
        assert "test_persona" in diff.summary

    def test_text_diff(self):
        a = "line 1\nline 2\nline 3\n"
        b = "line 1\nline 2 modified\nline 3\n"
        result = text_diff(a, b)
        assert len(result) > 0
        diff_text = "".join(result)
        assert "modified" in diff_text

    def test_text_diff_identical(self):
        a = "same text\n"
        result = text_diff(a, a)
        assert len(result) == 0
