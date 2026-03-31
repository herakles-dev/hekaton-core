"""Unit tests for war-room-gh200/self_improve/prompt_gen.py."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from self_improve.prompt_gen import (
    CandidatePrompt,
    PromptGenerator,
    _format_top_versions,
    _META_PROMPT_TEMPLATE,
    _STRATEGY_INSTRUCTIONS,
)


# ---------------------------------------------------------------------------
# CandidatePrompt dataclass
# ---------------------------------------------------------------------------


class TestCandidatePrompt:
    def test_construction(self):
        c = CandidatePrompt(
            persona="sapper",
            prompt_text="You are the Sapper.",
            mutation_strategy="targeted_fix",
            mutation_reason="fix import errors",
            parent_version=3,
        )
        assert c.persona == "sapper"
        assert c.parent_version == 3

    def test_default_parent_version(self):
        c = CandidatePrompt(
            persona="architect",
            prompt_text="x",
            mutation_strategy="simplify",
            mutation_reason="reduce length",
        )
        assert c.parent_version is None


# ---------------------------------------------------------------------------
# _format_top_versions
# ---------------------------------------------------------------------------


class TestFormatTopVersions:
    def test_empty_list(self):
        result = _format_top_versions([])
        assert "No previous versions" in result

    def test_single_version(self):
        versions = [
            {"version": 2, "pass_rate": 0.75, "prompt_text": "Short prompt"}
        ]
        result = _format_top_versions(versions)
        assert "Version 2" in result
        assert "75%" in result
        assert "Short prompt" in result

    def test_truncates_long_prompts(self):
        versions = [
            {"version": 1, "pass_rate": 0.5, "prompt_text": "x" * 600}
        ]
        result = _format_top_versions(versions)
        assert "..." in result
        assert len(result) < 700

    def test_limits_to_three(self):
        versions = [
            {"version": i, "pass_rate": 0.5, "prompt_text": f"v{i}"}
            for i in range(5)
        ]
        result = _format_top_versions(versions)
        assert "Version 0" in result
        assert "Version 2" in result
        # Version 3 and 4 should not appear
        assert "Version 3" not in result

    def test_missing_keys(self):
        versions = [{"pass_rate": 0.8}]
        result = _format_top_versions(versions)
        assert "Version ?" in result


# ---------------------------------------------------------------------------
# Strategy instructions
# ---------------------------------------------------------------------------


class TestStrategyInstructions:
    def test_all_strategies_present(self):
        expected = {"targeted_fix", "generalize", "combine", "simplify"}
        assert set(_STRATEGY_INSTRUCTIONS.keys()) == expected

    def test_meta_prompt_has_placeholders(self):
        assert "{current_version}" in _META_PROMPT_TEMPLATE
        assert "{strategy}" in _META_PROMPT_TEMPLATE
        assert "{failure_summary}" in _META_PROMPT_TEMPLATE


# ---------------------------------------------------------------------------
# PromptGenerator._generate_single (mock LLM)
# ---------------------------------------------------------------------------


class TestGenerateSingle:
    @pytest.fixture
    def generator(self):
        gen = PromptGenerator(
            api_base="http://localhost:4000/v1",
            api_key="test-key",
            model="test-model",
        )
        return gen

    def test_returns_candidate_on_success(self, generator):
        with patch.object(
            generator, "_call_llm", return_value="Generated prompt text"
        ):
            result = generator._generate_single(
                persona="sapper",
                current_prompt="Current prompt",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="Import errors",
                top_versions=[],
                strategy="targeted_fix",
            )
        assert result is not None
        assert result.persona == "sapper"
        assert result.prompt_text == "Generated prompt text"
        assert result.mutation_strategy == "targeted_fix"
        assert result.parent_version == 1

    def test_returns_none_on_empty_response(self, generator):
        with patch.object(generator, "_call_llm", return_value=None):
            result = generator._generate_single(
                persona="sapper",
                current_prompt="x",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="",
                top_versions=[],
                strategy="targeted_fix",
            )
        assert result is None

    def test_truncates_long_output(self, generator):
        long_text = "x" * 15000
        with patch.object(generator, "_call_llm", return_value=long_text):
            result = generator._generate_single(
                persona="sapper",
                current_prompt="x",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="",
                top_versions=[],
                strategy="simplify",
            )
        assert result is not None
        assert len(result.prompt_text) <= 12000

    def test_unknown_strategy_falls_back(self, generator):
        with patch.object(
            generator, "_call_llm", return_value="result"
        ) as mock_llm:
            generator._generate_single(
                persona="sapper",
                current_prompt="x",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="",
                top_versions=[],
                strategy="nonexistent_strategy",
            )
            # Should still call LLM (falls back to targeted_fix instructions)
            mock_llm.assert_called_once()


# ---------------------------------------------------------------------------
# PromptGenerator.generate (multi-strategy)
# ---------------------------------------------------------------------------


class TestGenerate:
    @pytest.fixture
    def generator(self):
        return PromptGenerator()

    def test_single_strategy(self, generator):
        with patch.object(
            generator, "_call_llm", return_value="New prompt"
        ):
            results = generator.generate(
                persona="sapper",
                current_prompt="Old prompt",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="errors",
                strategies=["targeted_fix"],
            )
        assert len(results) == 1
        assert results[0].mutation_strategy == "targeted_fix"

    def test_multiple_strategies(self, generator):
        with patch.object(
            generator, "_call_llm", return_value="New prompt"
        ):
            results = generator.generate(
                persona="sapper",
                current_prompt="Old prompt",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="errors",
                strategies=["targeted_fix", "simplify"],
            )
        assert len(results) == 2
        strategies = {r.mutation_strategy for r in results}
        assert strategies == {"targeted_fix", "simplify"}

    def test_default_strategy(self, generator):
        with patch.object(
            generator, "_call_llm", return_value="New prompt"
        ):
            results = generator.generate(
                persona="sapper",
                current_prompt="Old prompt",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="errors",
            )
        assert len(results) == 1
        assert results[0].mutation_strategy == "targeted_fix"

    def test_handles_llm_failure_gracefully(self, generator):
        with patch.object(
            generator, "_call_llm", side_effect=Exception("API down")
        ):
            results = generator.generate(
                persona="sapper",
                current_prompt="Old prompt",
                current_version=1,
                current_pass_rate=0.5,
                failure_summary="errors",
                strategies=["targeted_fix"],
            )
        assert len(results) == 0  # Graceful failure


# ---------------------------------------------------------------------------
# PromptGenerator.generate_from_template
# ---------------------------------------------------------------------------


class TestGenerateFromTemplate:
    @pytest.fixture
    def generator(self):
        return PromptGenerator()

    def test_patch_existing_section(self, generator):
        current = "## Intro\nYou are the Sapper.\n## Output Format\nWrite code.\n## End"
        result = generator.generate_from_template(
            persona="sapper",
            current_prompt=current,
            current_version=3,
            patch_section="## Output Format",
            patch_content="Always include imports.",
        )
        assert "Always include imports." in result.prompt_text
        assert "## Output Format" in result.prompt_text
        assert result.mutation_strategy == "targeted_fix"
        assert result.parent_version == 3

    def test_patch_missing_section_appends(self, generator):
        current = "You are the Sapper."
        result = generator.generate_from_template(
            persona="sapper",
            current_prompt=current,
            current_version=1,
            patch_section="## New Section",
            patch_content="New content here.",
        )
        assert "## New Section" in result.prompt_text
        assert "New content here." in result.prompt_text
        assert result.prompt_text.startswith("You are the Sapper.")


# ---------------------------------------------------------------------------
# PromptGenerator._call_llm (integration-like with mock HTTP)
# ---------------------------------------------------------------------------


class TestCallLLM:
    def test_httpx_success(self):
        generator = PromptGenerator()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "choices": [{"message": {"content": "  Generated text  "}}]
        }
        mock_response.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=mock_response):
            result = generator._call_llm("test prompt")

        assert result == "Generated text"  # Stripped

    def test_httpx_failure_returns_none(self):
        generator = PromptGenerator()
        with patch("httpx.post", side_effect=Exception("Connection refused")):
            result = generator._call_llm("test prompt")
        assert result is None

    def test_httpx_import_fallback(self):
        generator = PromptGenerator()

        # Simulate httpx not available
        mock_requests = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "choices": [{"message": {"content": "Fallback text"}}]
        }
        mock_response.raise_for_status = MagicMock()
        mock_requests.post.return_value = mock_response

        with patch.dict("sys.modules", {"httpx": None}):
            with patch("builtins.__import__", side_effect=ImportError):
                # Use the fallback method directly
                result = generator._call_llm_requests("test", mock_requests)

        assert result == "Fallback text"
