"""Unit tests for the SITREP pipeline LLM compilation path.

Covers:
    - compile_sitrep_llm() with mocked litellm
    - compile_sitrep() LLM-first → template fallback
    - scribe_mode property under various env/import conditions
    - HEKATON_SCRIBE_MODE env var override
    - Markdown fence stripping from LLM output
    - Missing required keys in LLM JSON response
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_SAMPLE_TRANSCRIPT = [
    {"role": "architect", "round": 1, "content": "Plan: create hello world Flask app."},
    {"role": "sapper", "round": 1, "content": "def hello(): return 'Hello World'"},
    {"role": "auditor", "round": 1, "content": "PASS — code is correct and minimal."},
]

_VALID_LLM_RESPONSE = {
    "mission_id": "test-mission-001",
    "verdict": "PASS",
    "findings": [
        {"source": "sapper", "content": "Hello world app built", "severity": "info"}
    ],
    "executive_summary": "Simple Flask app built successfully.",
}


def _make_pipeline(**kwargs):
    """Create a SitrepPipeline without database connection."""
    from sitrep_pipeline import SitrepPipeline

    # Provide a dummy master key so encryption_enabled works
    return SitrepPipeline(
        database_url="postgresql://fake@localhost:5470/fake",
        master_key=kwargs.get("master_key", os.urandom(32)),
    )


def _mock_litellm_response(content: str) -> MagicMock:
    """Create a mock litellm.completion() response."""
    choice = MagicMock()
    choice.message.content = content
    response = MagicMock()
    response.choices = [choice]
    return response


# ---------------------------------------------------------------------------
# scribe_mode property
# ---------------------------------------------------------------------------

class TestScribeMode:
    """Verify scribe_mode returns correct mode based on environment."""

    def test_template_when_no_litellm(self):
        with patch("sitrep_pipeline.HAS_LITELLM", False):
            pipeline = _make_pipeline()
            assert pipeline.scribe_mode == "template"

    def test_template_when_no_gemini_key(self):
        env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        with patch.dict(os.environ, env, clear=True):
            pipeline = _make_pipeline()
            assert pipeline.scribe_mode == "template"

    def test_template_when_env_forces_template(self):
        with patch.dict(os.environ, {"HEKATON_SCRIBE_MODE": "template", "GEMINI_API_KEY": "fake"}):
            pipeline = _make_pipeline()
            assert pipeline.scribe_mode == "template"

    def test_api_when_all_conditions_met(self):
        with patch("sitrep_pipeline.HAS_LITELLM", True), \
             patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key", "HEKATON_SCRIBE_MODE": "api"}):
            pipeline = _make_pipeline()
            # scribe_mode also requires _scribe_prompt to be loaded
            if pipeline._scribe_prompt:
                assert pipeline.scribe_mode == "api"
            else:
                assert pipeline.scribe_mode == "template"


# ---------------------------------------------------------------------------
# compile_sitrep_llm()
# ---------------------------------------------------------------------------

class TestCompileSitrepLlm:
    """Test the LLM compilation path with mocked litellm."""

    @patch("sitrep_pipeline.litellm")
    def test_successful_llm_compilation(self, mock_litellm):
        mock_litellm.completion.return_value = _mock_litellm_response(
            json.dumps(_VALID_LLM_RESPONSE)
        )

        pipeline = _make_pipeline()
        pipeline._scribe_prompt = "You are the Scribe."

        result = pipeline.compile_sitrep_llm(
            mission_id="test-mission-001",
            debate_transcript=_SAMPLE_TRANSCRIPT,
            final_verdict="PASS",
            final_score=0.95,
            target="curl",
        )

        assert result is not None
        assert result["mission_id"] == "test-mission-001"
        assert result["verdict"] == "PASS"
        assert len(result["findings"]) == 1
        assert result["scribe_mode"] == "api"
        # Pipeline adds defaults
        assert "version" in result
        assert "timestamp" in result
        assert result["target"] == "curl"
        assert result["score"] == 0.95
        assert result["rounds_count"] == 3

        mock_litellm.completion.assert_called_once()
        call_kwargs = mock_litellm.completion.call_args
        assert call_kwargs.kwargs["model"] == "gemini/gemini-2.5-flash"

    @patch("sitrep_pipeline.litellm")
    def test_strips_markdown_fences(self, mock_litellm):
        """LLM output wrapped in ```json ... ``` should be parsed correctly."""
        fenced = "```json\n" + json.dumps(_VALID_LLM_RESPONSE) + "\n```"
        mock_litellm.completion.return_value = _mock_litellm_response(fenced)

        pipeline = _make_pipeline()
        pipeline._scribe_prompt = "You are the Scribe."

        result = pipeline.compile_sitrep_llm(
            mission_id="m1", debate_transcript=_SAMPLE_TRANSCRIPT,
            final_verdict="PASS", final_score=0.90, target="test",
        )

        assert result is not None
        assert result["verdict"] == "PASS"

    @patch("sitrep_pipeline.litellm")
    def test_returns_none_on_invalid_json(self, mock_litellm):
        mock_litellm.completion.return_value = _mock_litellm_response(
            "This is not valid JSON at all."
        )

        pipeline = _make_pipeline()
        pipeline._scribe_prompt = "You are the Scribe."

        result = pipeline.compile_sitrep_llm(
            mission_id="m1", debate_transcript=_SAMPLE_TRANSCRIPT,
            final_verdict="PASS", final_score=0.90, target="test",
        )

        assert result is None

    @patch("sitrep_pipeline.litellm")
    def test_returns_none_on_missing_required_keys(self, mock_litellm):
        incomplete = {"mission_id": "m1"}  # missing verdict and findings
        mock_litellm.completion.return_value = _mock_litellm_response(
            json.dumps(incomplete)
        )

        pipeline = _make_pipeline()
        pipeline._scribe_prompt = "You are the Scribe."

        result = pipeline.compile_sitrep_llm(
            mission_id="m1", debate_transcript=_SAMPLE_TRANSCRIPT,
            final_verdict="PASS", final_score=0.90, target="test",
        )

        assert result is None

    @patch("sitrep_pipeline.litellm")
    def test_returns_none_on_api_exception(self, mock_litellm):
        mock_litellm.completion.side_effect = Exception("API timeout")

        pipeline = _make_pipeline()
        pipeline._scribe_prompt = "You are the Scribe."

        result = pipeline.compile_sitrep_llm(
            mission_id="m1", debate_transcript=_SAMPLE_TRANSCRIPT,
            final_verdict="FAIL", final_score=0.30, target="test",
        )

        assert result is None


# ---------------------------------------------------------------------------
# compile_sitrep() — LLM-first with template fallback
# ---------------------------------------------------------------------------

class TestCompileSitrepFallback:
    """Test compile_sitrep() tries LLM first and falls back to template."""

    @patch("sitrep_pipeline.litellm")
    def test_uses_llm_when_available(self, mock_litellm):
        mock_litellm.completion.return_value = _mock_litellm_response(
            json.dumps(_VALID_LLM_RESPONSE)
        )

        with patch("sitrep_pipeline.HAS_LITELLM", True), \
             patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            pipeline = _make_pipeline()
            pipeline._scribe_prompt = "You are the Scribe."

            result = pipeline.compile_sitrep(
                mission_id="test-001", debate_transcript=_SAMPLE_TRANSCRIPT,
                final_verdict="PASS", final_score=0.95, target="curl",
            )

        assert result["scribe_mode"] == "api"
        mock_litellm.completion.assert_called_once()

    @patch("sitrep_pipeline.litellm")
    def test_falls_back_to_template_on_llm_failure(self, mock_litellm):
        mock_litellm.completion.side_effect = Exception("API down")

        with patch("sitrep_pipeline.HAS_LITELLM", True), \
             patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}):
            pipeline = _make_pipeline()
            pipeline._scribe_prompt = "You are the Scribe."

            result = pipeline.compile_sitrep(
                mission_id="test-001", debate_transcript=_SAMPLE_TRANSCRIPT,
                final_verdict="FAIL", final_score=0.30, target="curl",
            )

        assert result["scribe_mode"] == "template"
        assert result["verdict"] == "FAIL"
        assert result["mission_id"] == "test-001"

    def test_template_mode_when_env_forced(self):
        with patch.dict(os.environ, {"HEKATON_SCRIBE_MODE": "template"}):
            pipeline = _make_pipeline()

            result = pipeline.compile_sitrep(
                mission_id="test-002", debate_transcript=_SAMPLE_TRANSCRIPT,
                final_verdict="PASS", final_score=0.85, target="node",
            )

        assert result["scribe_mode"] == "template"
        assert result["verdict"] == "PASS"
        assert result["target"] == "node"
        assert result["rounds_count"] == 3

    def test_template_mode_when_no_litellm(self):
        with patch("sitrep_pipeline.HAS_LITELLM", False):
            pipeline = _make_pipeline()

            result = pipeline.compile_sitrep(
                mission_id="test-003", debate_transcript=_SAMPLE_TRANSCRIPT,
                final_verdict="PASS", final_score=0.90, target="gitlab",
            )

        assert result["scribe_mode"] == "template"
        assert "findings" in result
        assert "executive_summary" in result


# ---------------------------------------------------------------------------
# Template path output validation
# ---------------------------------------------------------------------------

class TestTemplateSitrep:
    """Verify template-compiled SITREP has all required fields."""

    def test_template_sitrep_structure(self):
        pipeline = _make_pipeline()

        result = pipeline.compile_sitrep(
            mission_id="struct-test",
            debate_transcript=_SAMPLE_TRANSCRIPT,
            final_verdict="PASS",
            final_score=0.92,
            target="curl",
            metadata={"model": "test-model"},
        )

        required_keys = {
            "version", "mission_id", "timestamp", "target", "verdict",
            "score", "rounds_count", "executive_summary", "findings",
            "auditor_assessment", "transcript_rounds", "metadata", "scribe_mode",
        }
        missing = required_keys - set(result.keys())
        assert not missing, f"Template SITREP missing keys: {missing}"

        assert result["mission_id"] == "struct-test"
        assert result["verdict"] == "PASS"
        assert result["score"] == 0.92
        assert result["target"] == "curl"
        assert result["rounds_count"] == 3
        assert result["metadata"]["model"] == "test-model"
        assert result["scribe_mode"] == "template"

    def test_template_extracts_last_sapper_finding(self):
        transcript = [
            {"role": "sapper", "round": 1, "content": "First attempt"},
            {"role": "auditor", "round": 1, "content": "FAIL"},
            {"role": "sapper", "round": 2, "content": "Revised solution"},
            {"role": "auditor", "round": 2, "content": "PASS"},
        ]

        pipeline = _make_pipeline()
        result = pipeline.compile_sitrep(
            mission_id="extract-test", debate_transcript=transcript,
            final_verdict="PASS", final_score=0.88, target="test",
        )

        # Should extract the LAST sapper entry
        assert len(result["findings"]) == 1
        assert result["findings"][0]["content"] == "Revised solution"
        assert result["findings"][0]["round"] == 2

    def test_template_extracts_last_auditor_assessment(self):
        transcript = [
            {"role": "sapper", "round": 1, "content": "Code here"},
            {"role": "auditor", "round": 1, "content": "Needs work"},
            {"role": "sapper", "round": 2, "content": "Fixed code"},
            {"role": "auditor", "round": 2, "content": "Looks good, PASS"},
        ]

        pipeline = _make_pipeline()
        result = pipeline.compile_sitrep(
            mission_id="audit-test", debate_transcript=transcript,
            final_verdict="PASS", final_score=0.91, target="test",
        )

        assert result["auditor_assessment"] is not None
        assert result["auditor_assessment"]["content"] == "Looks good, PASS"
        assert result["auditor_assessment"]["round"] == 2
        assert result["auditor_assessment"]["verdict"] == "PASS"

    def test_empty_transcript(self):
        pipeline = _make_pipeline()
        result = pipeline.compile_sitrep(
            mission_id="empty-test", debate_transcript=[],
            final_verdict="FAIL", final_score=0.0, target="test",
        )

        assert result["rounds_count"] == 0
        assert result["findings"] == []
        assert result["auditor_assessment"] is None
