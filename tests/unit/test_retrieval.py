"""Unit tests for war-room-gh200/memory/retrieval.py.

Tests MemoryRetriever using mocked MemoryStore and EmbeddingEngine.
No live PostgreSQL or ONNX model required.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

# Mock psycopg2 before any memory module import (store.py imports it at module level).
_mock_psycopg2 = MagicMock()
_mock_psycopg2.extras.Json = lambda x: json.dumps(x)

with patch.dict(
    "sys.modules",
    {"psycopg2": _mock_psycopg2, "psycopg2.extras": _mock_psycopg2.extras},
):
    from memory.retrieval import MemoryRetriever, _sanitize, _truncate


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_embedding(dim: int = 384, seed: float = 0.1) -> list[float]:
    return [seed + i * 0.001 for i in range(dim)]


def _make_episode(
    mission_id: str = "m-001",
    target_type: str = "python-app",
    mission_pass: bool = True,
    final_score: float = 0.95,
    transcript_summary: str = "Built a Flask REST API with pytest coverage.",
    lessons_learned: str = "Use fixtures to avoid DB coupling.",
) -> dict:
    return {
        "id": 1,
        "mission_id": mission_id,
        "target_name": "flask-api",
        "target_type": target_type,
        "mission_pass": mission_pass,
        "final_score": final_score,
        "debate_round_count": 2,
        "transcript_summary": transcript_summary,
        "key_findings": ["tests pass"],
        "lessons_learned": lessons_learned,
        "similarity": 0.92,
    }


def _make_pattern(
    pattern_id: int = 7,
    label: str = "Python Flask: standard REST pattern",
    description: str = "Most Flask missions pass when using pytest fixtures and proper error handling.",
) -> dict:
    return {
        "id": pattern_id,
        "label": label,
        "description": description,
        "applicable_target_types": ["python-app"],
        "source_episode_count": 5,
        "usage_count": 3,
        "effectiveness_score": 0.85,
        "similarity": 0.91,
    }


def _make_fact(
    fact_key: str = "python-flask-pass-rate",
    fact_body: dict | None = None,
) -> dict:
    return {
        "id": 20,
        "target_type": "python-app",
        "source_mission_id": None,
        "category": "calibration-prior",
        "fact_key": fact_key,
        "fact_body": fact_body or {"pass_rate": 1.0, "avg_rounds": 1.5},
        "confidence": 0.95,
        "observation_count": 3,
        "last_observed_at": None,
    }


def _make_playbook(
    category: str = "sapper-prompt",
    template_body: str = "Build a Flask app with {target_name} using TDD.",
    pass_rate: float = 0.80,
) -> dict:
    return {
        "id": 10,
        "name": "sapper-python-flask",
        "category": category,
        "applicable_target_types": ["python-app"],
        "template_body": template_body,
        "required_params": {"target_name": "string"},
        "version": "1.0.0",
        "missions_used": 5,
        "pass_rate": pass_rate,
        "avg_rounds_to_pass": 1.5,
        "source": "initial-seed",
    }


def _make_retriever(
    episodes: list = (),
    patterns: list = (),
    facts: list = (),
    playbooks: list = (),
) -> MemoryRetriever:
    """Build a MemoryRetriever with fully mocked store and engine."""
    store = MagicMock()
    store.search_episodes.return_value = list(episodes)
    store.search_semantic.return_value = list(patterns)
    store.get_knowledge_facts.return_value = list(facts)
    store.get_playbooks.return_value = list(playbooks)

    engine = MagicMock()
    engine.embed_text.return_value = _fake_embedding()

    return MemoryRetriever(store, engine)


# ---------------------------------------------------------------------------
# Helpers unit tests
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_sanitize_removes_control_chars(self):
        dirty = "hello\x00world\x07done\x1f"
        assert _sanitize(dirty) == "helloworlddone"

    def test_sanitize_preserves_newline_and_tab(self):
        text = "line1\nline2\ttabbed"
        assert _sanitize(text) == text

    def test_sanitize_non_string(self):
        assert _sanitize(42) == "42"  # type: ignore[arg-type]

    def test_truncate_no_op_when_short(self):
        assert _truncate("hello", 10) == "hello"

    def test_truncate_appends_ellipsis(self):
        result = _truncate("hello world", 8)
        assert result == "hello..."
        assert len(result) == 8

    def test_truncate_exact_boundary(self):
        result = _truncate("abcde", 5)
        assert result == "abcde"


# ---------------------------------------------------------------------------
# Core retrieve_context tests
# ---------------------------------------------------------------------------

class TestRetrieveWithEpisodes:
    """test_retrieve_with_episodes: 2 episodes → formatted output."""

    def test_two_episodes_appear_in_output(self):
        ep1 = _make_episode(mission_id="m-001", mission_pass=True, final_score=0.95)
        ep2 = _make_episode(mission_id="m-002", mission_pass=False, final_score=0.40,
                             transcript_summary="Sapper exceeded token budget.",
                             lessons_learned="Use rolling window.")
        retriever = _make_retriever(episodes=[ep1, ep2])

        ctx = retriever.retrieve_context(
            task="Build a Flask REST API",
            target_type="python-app",
        )

        assert "## Prior Mission Memory" in ctx
        assert "### Similar Past Missions" in ctx
        assert "m-001" in ctx
        assert "PASS" in ctx
        assert "m-002" in ctx
        assert "FAIL" in ctx

    def test_episode_score_formatted(self):
        ep = _make_episode(final_score=0.876)
        retriever = _make_retriever(episodes=[ep])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "0.88" in ctx  # formatted as :.2f

    def test_episode_lessons_appear(self):
        ep = _make_episode(lessons_learned="Use fixtures to avoid DB coupling.")
        retriever = _make_retriever(episodes=[ep])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "Lessons:" in ctx
        assert "Use fixtures" in ctx

    def test_episode_none_score_shown_as_na(self):
        ep = _make_episode()
        ep["final_score"] = None
        retriever = _make_retriever(episodes=[ep])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "n/a" in ctx

    def test_embed_called_with_task_text(self):
        retriever = _make_retriever(episodes=[_make_episode()])
        retriever.retrieve_context("Build Flask API with auth", "python-app")
        retriever._engine.embed_text.assert_called_once_with("Build Flask API with auth")

    def test_search_episodes_called_with_correct_params(self):
        retriever = _make_retriever(episodes=[_make_episode()])
        retriever.retrieve_context("Build Flask API", "python-app", max_tokens=500)
        retriever._store.search_episodes.assert_called_once_with(
            _fake_embedding(),
            target_type="python-app",
            limit=3,
            min_similarity=0.5,
            pass_only=True,
        )


class TestRetrieveWithPatterns:
    """test_retrieve_with_patterns: 1 pattern → 'Known Patterns' section."""

    def test_pattern_section_present(self):
        pat = _make_pattern()
        retriever = _make_retriever(patterns=[pat])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "### Known Patterns" in ctx
        assert "Python Flask: standard REST pattern" in ctx

    def test_pattern_description_truncated_at_200(self):
        long_desc = "X" * 300
        pat = _make_pattern(description=long_desc)
        retriever = _make_retriever(patterns=[pat])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        # Description is sliced to 200 chars before being embedded in a line,
        # so the line cannot contain 300 X's.
        assert "X" * 201 not in ctx

    def test_search_semantic_called_correctly(self):
        pat = _make_pattern()
        retriever = _make_retriever(patterns=[pat])
        retriever.retrieve_context("Build Flask API", "python-app")
        retriever._store.search_semantic.assert_called_once_with(
            _fake_embedding(),
            target_type="python-app",
            limit=2,
        )


class TestRetrieveEmpty:
    """test_retrieve_empty: all tiers return empty → returns ''."""

    def test_returns_empty_string_when_nothing_retrieved(self):
        retriever = _make_retriever()
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert ctx == ""

    def test_no_header_when_empty(self):
        retriever = _make_retriever()
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "Prior Mission Memory" not in ctx


class TestTokenBudgetRespected:
    """test_token_budget_respected: output stays within max_tokens * 4 chars."""

    def test_output_within_budget_tight(self):
        # Very tight budget: 50 tokens = 200 chars
        episodes = [
            _make_episode(
                transcript_summary="A" * 300,
                lessons_learned="B" * 200,
            )
        ]
        patterns = [_make_pattern(description="C" * 300)]
        facts = [_make_fact(fact_body={"key": "D" * 200})]
        playbooks = [_make_playbook(template_body="E" * 300)]

        retriever = _make_retriever(
            episodes=episodes,
            patterns=patterns,
            facts=facts,
            playbooks=playbooks,
        )
        max_tokens = 50
        ctx = retriever.retrieve_context(
            "Build Flask API",
            "python-app",
            max_tokens=max_tokens,
        )
        # Allow a small slack for section headers which are counted inside budget
        # but header line "## Prior Mission Memory\n" (~28 chars) sits outside sections.
        # Total should not wildly exceed max_chars.
        assert len(ctx) <= max_tokens * 4 + 50  # 50-char header slack

    def test_large_budget_includes_all_sections(self):
        retriever = _make_retriever(
            episodes=[_make_episode()],
            patterns=[_make_pattern()],
            facts=[_make_fact()],
            playbooks=[_make_playbook()],
        )
        ctx = retriever.retrieve_context(
            "Build Flask API", "python-app", max_tokens=2000
        )
        assert "### Similar Past Missions" in ctx
        assert "### Known Patterns" in ctx
        assert "### Calibration Data" in ctx
        assert "### Recommended Approach" in ctx


class TestPatternIdsTracked:
    """test_pattern_ids_tracked: get_retrieved_pattern_ids returns correct IDs."""

    def test_ids_returned_from_patterns(self):
        pat1 = _make_pattern(pattern_id=7)
        pat2 = _make_pattern(pattern_id=13, label="Another pattern",
                              description="Secondary pattern description.")
        retriever = _make_retriever(patterns=[pat1, pat2])
        retriever.retrieve_context("Build Flask API", "python-app")
        ids = retriever.get_retrieved_pattern_ids()
        assert set(ids) == {7, 13}

    def test_ids_empty_when_no_patterns(self):
        retriever = _make_retriever(episodes=[_make_episode()])
        retriever.retrieve_context("Build Flask API", "python-app")
        assert retriever.get_retrieved_pattern_ids() == []

    def test_ids_reset_between_calls(self):
        pat = _make_pattern(pattern_id=7)
        retriever = _make_retriever(patterns=[pat])
        retriever.retrieve_context("Build Flask API", "python-app")
        assert 7 in retriever.get_retrieved_pattern_ids()

        # Second call — no patterns returned.
        retriever._store.search_semantic.return_value = []
        retriever.retrieve_context("Another task", "python-app")
        assert retriever.get_retrieved_pattern_ids() == []

    def test_ids_are_a_copy(self):
        """Mutating returned list must not affect internal state."""
        pat = _make_pattern(pattern_id=99)
        retriever = _make_retriever(patterns=[pat])
        retriever.retrieve_context("Build Flask API", "python-app")
        ids = retriever.get_retrieved_pattern_ids()
        ids.append(999)
        assert 999 not in retriever.get_retrieved_pattern_ids()


class TestSapperVsAuditor:
    """test_sapper_vs_auditor: different playbook categories queried per persona."""

    def test_sapper_queries_sapper_prompt(self):
        retriever = _make_retriever()
        retriever.retrieve_context("Build Flask API", "python-app", persona="sapper")
        retriever._store.get_playbooks.assert_called_once_with(
            category="sapper-prompt",
            target_type="python-app",
        )

    def test_auditor_queries_auditor_prompt(self):
        retriever = _make_retriever()
        retriever.retrieve_context("Build Flask API", "python-app", persona="auditor")
        retriever._store.get_playbooks.assert_called_once_with(
            category="auditor-prompt",
            target_type="python-app",
        )

    def test_default_persona_is_sapper(self):
        retriever = _make_retriever()
        retriever.retrieve_context("Build Flask API", "python-app")
        call_kwargs = retriever._store.get_playbooks.call_args[1]
        assert call_kwargs["category"] == "sapper-prompt"

    def test_sapper_playbook_appears_in_output(self):
        pb = _make_playbook(category="sapper-prompt",
                            template_body="Implement using TDD with pytest.")
        retriever = _make_retriever(playbooks=[pb])
        ctx = retriever.retrieve_context("Build Flask API", "python-app", persona="sapper")
        assert "### Recommended Approach" in ctx
        assert "Implement using TDD with pytest." in ctx

    def test_pass_rate_formatted_as_percentage(self):
        pb = _make_playbook(pass_rate=0.80)
        retriever = _make_retriever(playbooks=[pb])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "80%" in ctx


class TestKnowledgeFactsIncluded:
    """test_knowledge_facts_included: calibration priors appear in output."""

    def test_fact_key_appears_in_output(self):
        fact = _make_fact(fact_key="python-flask-pass-rate",
                          fact_body={"pass_rate": 1.0, "avg_rounds": 1.5})
        retriever = _make_retriever(facts=[fact])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "### Calibration Data" in ctx
        assert "python-flask-pass-rate" in ctx

    def test_fact_body_json_summary(self):
        fact = _make_fact(fact_body={"pass_rate": 0.75, "sample_size": 20})
        retriever = _make_retriever(facts=[fact])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "pass_rate" in ctx
        assert "0.75" in ctx

    def test_get_knowledge_facts_called_with_calibration_prior(self):
        retriever = _make_retriever(facts=[_make_fact()])
        retriever.retrieve_context("Build Flask API", "python-app")
        retriever._store.get_knowledge_facts.assert_called_once_with(
            target_type="python-app",
            category="calibration-prior",
        )

    def test_fact_body_as_json_string(self):
        """fact_body may arrive as a JSON string from psycopg2 row."""
        fact = _make_fact()
        fact["fact_body"] = '{"pass_rate": 0.9}'
        retriever = _make_retriever(facts=[fact])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "pass_rate" in ctx

    def test_no_calibration_section_when_no_facts(self):
        retriever = _make_retriever()
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "Calibration Data" not in ctx


# ---------------------------------------------------------------------------
# Graceful degradation tests
# ---------------------------------------------------------------------------

class TestGracefulDegradation:
    """Individual tier failures should not abort the whole retrieval."""

    def test_embedding_failure_returns_empty(self):
        store = MagicMock()
        engine = MagicMock()
        engine.embed_text.side_effect = RuntimeError("ONNX session error")
        retriever = MemoryRetriever(store, engine)
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert ctx == ""

    def test_episode_search_failure_continues(self):
        store = MagicMock()
        store.search_episodes.side_effect = Exception("DB error")
        store.search_semantic.return_value = [_make_pattern()]
        store.get_knowledge_facts.return_value = []
        store.get_playbooks.return_value = []

        engine = MagicMock()
        engine.embed_text.return_value = _fake_embedding()

        retriever = MemoryRetriever(store, engine)
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        # Patterns are still returned even though episodes failed.
        assert "Known Patterns" in ctx

    def test_semantic_search_failure_continues(self):
        store = MagicMock()
        store.search_episodes.return_value = [_make_episode()]
        store.search_semantic.side_effect = Exception("pgvector error")
        store.get_knowledge_facts.return_value = []
        store.get_playbooks.return_value = []

        engine = MagicMock()
        engine.embed_text.return_value = _fake_embedding()

        retriever = MemoryRetriever(store, engine)
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "Similar Past Missions" in ctx
        # Pattern IDs should be empty since semantic failed.
        assert retriever.get_retrieved_pattern_ids() == []

    def test_knowledge_failure_continues(self):
        store = MagicMock()
        store.search_episodes.return_value = [_make_episode()]
        store.search_semantic.return_value = []
        store.get_knowledge_facts.side_effect = Exception("fact error")
        store.get_playbooks.return_value = []

        engine = MagicMock()
        engine.embed_text.return_value = _fake_embedding()

        retriever = MemoryRetriever(store, engine)
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "Similar Past Missions" in ctx
        assert "Calibration Data" not in ctx

    def test_playbook_failure_continues(self):
        store = MagicMock()
        store.search_episodes.return_value = []
        store.search_semantic.return_value = [_make_pattern()]
        store.get_knowledge_facts.return_value = []
        store.get_playbooks.side_effect = Exception("playbook error")

        engine = MagicMock()
        engine.embed_text.return_value = _fake_embedding()

        retriever = MemoryRetriever(store, engine)
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "Known Patterns" in ctx
        assert "Recommended Approach" not in ctx


# ---------------------------------------------------------------------------
# Content-sanitization tests
# ---------------------------------------------------------------------------

class TestContentSanitization:
    def test_control_chars_stripped_from_episode(self):
        ep = _make_episode(transcript_summary="Clean\x07output\x00here")
        retriever = _make_retriever(episodes=[ep])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "\x07" not in ctx
        assert "\x00" not in ctx
        assert "Cleanoutputhere" in ctx

    def test_control_chars_stripped_from_pattern_description(self):
        pat = _make_pattern(description="Pattern\x1bdescription")
        retriever = _make_retriever(patterns=[pat])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "\x1b" not in ctx

    def test_control_chars_stripped_from_playbook(self):
        pb = _make_playbook(template_body="Build\x08carefully")
        retriever = _make_retriever(playbooks=[pb])
        ctx = retriever.retrieve_context("Build Flask API", "python-app")
        assert "\x08" not in ctx
