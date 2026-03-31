"""Unit tests for continuous learning (learn.py).

Tests use synthetic event lists — no LLM calls, no database I/O.
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock

from formations.learn import (
    LearnedPattern,
    KnowledgeGap,
    extract_patterns,
    extract_knowledge_gaps,
    post_task_learn,
    _classify_error,
    _detect_library,
    _extract_error,
    _extract_fix,
)


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _verdict_event(verdict: str, round_n: int, reason: str = "") -> dict:
    return {
        "kind": "verdict",
        "round": round_n,
        "payload": {"verdict": verdict, "score": 1.0 if verdict == "PASS" else 0.5, "reason": reason},
    }


def _execution_event(round_n: int, stderr: str = "", stdout: str = "") -> dict:
    return {
        "kind": "execution",
        "round": round_n,
        "payload": {"stderr": stderr, "stdout": stdout, "exit_code": 1 if stderr else 0},
    }


def _research_event(round_n: int, query: str, advisory: str) -> dict:
    return {
        "kind": "mid_debate_research",
        "round": round_n,
        "payload": {"query": query, "advisory": advisory},
    }


# ---------------------------------------------------------------------------
# extract_patterns
# ---------------------------------------------------------------------------


class TestExtractPatterns:
    def test_fail_to_pass_transition_returns_pattern(self):
        events = [
            _execution_event(1, stderr="ImportError: No module named 'flask_sqlalchemy'"),
            _verdict_event("FAIL", 1),
            _execution_event(2, stderr=""),
            _verdict_event("PASS", 2, reason="All tests pass"),
        ]
        patterns = extract_patterns(events, "Build Flask API", "python")
        assert len(patterns) == 1
        p = patterns[0]
        assert p.error_type == "ImportError"
        assert "flask_sqlalchemy" in p.error_detail
        assert p.language == "python"
        assert p.rounds_to_fix == 1

    def test_no_transitions_returns_empty(self):
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("FAIL", 2),
        ]
        patterns = extract_patterns(events, "Build Flask API", "python")
        assert patterns == []

    def test_all_pass_returns_empty(self):
        events = [
            _verdict_event("PASS", 1),
        ]
        patterns = extract_patterns(events, "task", "python")
        assert patterns == []

    def test_multiple_transitions_returns_multiple_patterns(self):
        events = [
            _execution_event(1, stderr="SyntaxError: invalid syntax"),
            _verdict_event("FAIL", 1),
            _execution_event(2, stderr="TypeError: unsupported operand"),
            _verdict_event("FAIL", 2),
            _verdict_event("PASS", 3),
            _execution_event(4, stderr="ImportError: No module named 'pytest'"),
            _verdict_event("FAIL", 4),
            _verdict_event("PASS", 5),
        ]
        patterns = extract_patterns(events, "task", "node")
        assert len(patterns) == 2
        error_types = {p.error_type for p in patterns}
        # First transition: FAIL(1)->FAIL(2) is not a transition; FAIL(2)->PASS(3) is
        # Second transition: FAIL(4)->PASS(5)
        assert "ImportError" in error_types

    def test_source_research_when_research_event_present(self):
        events = [
            _research_event(1, "how to use flask", "Use Flask(app) pattern"),
            _execution_event(1, stderr="ImportError: No module named 'flask'"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        patterns = extract_patterns(events, "task", "python")
        assert len(patterns) == 1
        assert patterns[0].source == "research"

    def test_source_debate_when_no_research(self):
        events = [
            _execution_event(1, stderr="SyntaxError: unexpected indent"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        patterns = extract_patterns(events, "task", "python")
        assert len(patterns) == 1
        assert patterns[0].source == "debate"

    def test_library_detected_from_error(self):
        events = [
            _execution_event(1, stderr="No module named 'flask'"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2, reason="flask import fixed"),
        ]
        patterns = extract_patterns(events, "task", "python")
        assert len(patterns) == 1
        assert patterns[0].library == "flask"

    def test_error_detail_truncated_to_200(self):
        long_error = "ImportError: " + "x" * 300
        events = [
            _execution_event(1, stderr=long_error),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        patterns = extract_patterns(events, "task", "python")
        assert len(patterns[0].error_detail) <= 200

    def test_fix_applied_truncated_to_200(self):
        long_reason = "Fixed: " + "y" * 300
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2, reason=long_reason),
        ]
        patterns = extract_patterns(events, "task", "python")
        assert len(patterns[0].fix_applied) <= 200

    def test_empty_events_returns_empty(self):
        assert extract_patterns([], "task", "python") == []

    def test_language_preserved_on_pattern(self):
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        patterns = extract_patterns(events, "task", "node")
        assert patterns[0].language == "node"


# ---------------------------------------------------------------------------
# extract_knowledge_gaps
# ---------------------------------------------------------------------------


class TestExtractKnowledgeGaps:
    def test_research_followed_by_pass_marks_used(self):
        events = [
            _research_event(1, "how to use sequelize", "Use Model.findAll()"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        gaps = extract_knowledge_gaps(events, "node")
        assert len(gaps) == 1
        assert gaps[0].was_used is True
        assert "sequelize" in gaps[0].query

    def test_research_not_followed_by_pass_marks_unused(self):
        events = [
            _research_event(1, "how to use sequelize", "Use Model.findAll()"),
            _verdict_event("FAIL", 1),
            _verdict_event("FAIL", 2),
        ]
        gaps = extract_knowledge_gaps(events, "node")
        assert len(gaps) == 1
        assert gaps[0].was_used is False

    def test_multiple_research_events(self):
        events = [
            _research_event(1, "flask patterns", "Use Flask factory pattern"),
            _verdict_event("FAIL", 1),
            _research_event(2, "sqlalchemy session", "Use db.session.commit()"),
            _verdict_event("PASS", 3),
        ]
        gaps = extract_knowledge_gaps(events, "python")
        assert len(gaps) == 2
        # Both research events at round 1 and 2; PASS is at round 3
        # Both should be was_used=True (PASS round 3 > both research rounds)
        assert all(g.was_used for g in gaps)

    def test_no_research_events_returns_empty(self):
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        gaps = extract_knowledge_gaps(events, "python")
        assert gaps == []

    def test_query_truncated_to_200(self):
        long_query = "q" * 300
        events = [
            _research_event(1, long_query, "short answer"),
            _verdict_event("PASS", 2),
        ]
        gaps = extract_knowledge_gaps(events, "python")
        assert len(gaps[0].query) <= 200

    def test_answer_truncated_to_300(self):
        long_answer = "a" * 400
        events = [
            _research_event(1, "short query", long_answer),
            _verdict_event("PASS", 2),
        ]
        gaps = extract_knowledge_gaps(events, "python")
        assert len(gaps[0].answer) <= 300

    def test_language_preserved(self):
        events = [
            _research_event(1, "query", "answer"),
            _verdict_event("PASS", 2),
        ]
        gaps = extract_knowledge_gaps(events, "node")
        assert gaps[0].language == "node"

    def test_empty_events_returns_empty(self):
        assert extract_knowledge_gaps([], "python") == []


# ---------------------------------------------------------------------------
# _classify_error
# ---------------------------------------------------------------------------


class TestClassifyError:
    @pytest.mark.parametrize("text,expected", [
        ("ImportError: No module named 'flask'", "ImportError"),
        ("ModuleNotFoundError: No module named 'flask'", "ImportError"),
        ("No module named 'requests'", "ImportError"),
        ("SyntaxError: invalid syntax at line 5", "SyntaxError"),
        ("AssertionError: expected 200 got 404", "AssertionError"),
        ("assert result == 42", "AssertionError"),
        ("TypeError: unsupported operand type", "TypeError"),
        ("AttributeError: 'NoneType' object has no attribute 'x'", "AttributeError"),
        ("NameError: name 'foo' is not defined", "NameError"),
        ("timeout: operation timed out after 30s", "TimeoutError"),
        ("1 test failed: test_api", "TestFailure"),
        ("something completely different", "Unknown"),
        ("", "Unknown"),
    ])
    def test_classification(self, text, expected):
        assert _classify_error(text) == expected


# ---------------------------------------------------------------------------
# _detect_library
# ---------------------------------------------------------------------------


class TestDetectLibrary:
    @pytest.mark.parametrize("text,expected", [
        ("No module named 'flask'", "flask"),
        ("using flask-sqlalchemy for ORM", "flask-sqlalchemy"),
        ("fastapi app creation", "fastapi"),
        ("express router setup", "express"),
        ("jest test suite", "jest"),
        ("pytest fixtures", "pytest"),
        ("sqlalchemy model definition", "sqlalchemy"),
        ("pydantic BaseModel", "pydantic"),
        ("bcrypt password hashing", "bcrypt"),
        ("jwt token generation", "jwt"),
        ("sequelize findAll", "sequelize"),
        ("react component", "react"),
        ("no known library here", ""),
    ])
    def test_detection(self, text, expected):
        assert _detect_library(text) == expected

    def test_flask_sqlalchemy_takes_priority_over_flask(self):
        # flask-sqlalchemy appears before flask in the libs list
        result = _detect_library("using flask-sqlalchemy extension")
        assert result == "flask-sqlalchemy"


# ---------------------------------------------------------------------------
# post_task_learn
# ---------------------------------------------------------------------------


class TestPostTaskLearn:
    @pytest.mark.asyncio
    async def test_returns_summary_with_counts(self):
        events = [
            _execution_event(1, stderr="ImportError: No module named 'flask'"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        summary = await post_task_learn(
            events=events,
            task="Build Flask API",
            language="python",
            mission_id="test-mission-001",
        )
        assert summary["patterns_found"] == 1
        assert "knowledge_gaps" in summary
        assert "gaps_used" in summary
        assert "patterns" in summary

    @pytest.mark.asyncio
    async def test_patterns_list_contains_error_and_fix(self):
        events = [
            _execution_event(1, stderr="TypeError: bad argument"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2, reason="Argument type corrected"),
        ]
        summary = await post_task_learn(
            events=events,
            task="task",
            language="python",
            mission_id="test-mission-002",
        )
        assert len(summary["patterns"]) == 1
        p = summary["patterns"][0]
        assert "error" in p
        assert "fix" in p

    @pytest.mark.asyncio
    async def test_no_transitions_returns_zero_patterns(self):
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("FAIL", 2),
        ]
        summary = await post_task_learn(
            events=events,
            task="task",
            language="python",
            mission_id="test-mission-003",
        )
        assert summary["patterns_found"] == 0
        assert summary["patterns"] == []

    @pytest.mark.asyncio
    async def test_with_memory_store_logs_pattern(self, caplog):
        import logging
        events = [
            _execution_event(1, stderr="ImportError: No module named 'flask'"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        mock_store = MagicMock()
        mock_writer = MagicMock()

        with caplog.at_level(logging.INFO, logger="formations.learn"):
            summary = await post_task_learn(
                events=events,
                task="task",
                language="python",
                mission_id="test-mission-004",
                memory_store=mock_store,
                episode_writer=mock_writer,
            )

        assert summary["patterns_found"] == 1
        # Verify the pattern was logged (memory write path executed)
        assert any("Learned pattern" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_without_store_graceful_degradation(self):
        # Should not raise even when memory_store/episode_writer are None
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        summary = await post_task_learn(
            events=events,
            task="task",
            language="python",
            mission_id="test-mission-005",
            memory_store=None,
            episode_writer=None,
        )
        assert isinstance(summary, dict)
        assert summary["patterns_found"] == 1

    @pytest.mark.asyncio
    async def test_knowledge_gaps_counted(self):
        events = [
            _research_event(1, "how to use pydantic", "Use BaseModel subclass"),
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        summary = await post_task_learn(
            events=events,
            task="task",
            language="python",
            mission_id="test-mission-006",
        )
        assert summary["knowledge_gaps"] == 1
        assert summary["gaps_used"] == 1

    @pytest.mark.asyncio
    async def test_gaps_used_count_correctly(self):
        events = [
            _research_event(1, "query1", "answer1"),  # round 1 — PASS at round 2, so used
            _research_event(3, "query2", "answer2"),  # round 3 — no PASS after, not used
            _verdict_event("PASS", 2),
            _verdict_event("FAIL", 4),
        ]
        summary = await post_task_learn(
            events=events,
            task="task",
            language="python",
            mission_id="test-mission-007",
        )
        assert summary["knowledge_gaps"] == 2
        assert summary["gaps_used"] == 1

    @pytest.mark.asyncio
    async def test_empty_events_returns_zeros(self):
        summary = await post_task_learn(
            events=[],
            task="task",
            language="python",
            mission_id="test-mission-008",
        )
        assert summary["patterns_found"] == 0
        assert summary["knowledge_gaps"] == 0
        assert summary["gaps_used"] == 0

    @pytest.mark.asyncio
    async def test_memory_store_exception_does_not_propagate(self):
        # memory_store raises on use — should be caught and logged, not re-raised
        events = [
            _verdict_event("FAIL", 1),
            _verdict_event("PASS", 2),
        ]
        mock_store = MagicMock()
        mock_writer = MagicMock()
        # Make the writer raise when called
        mock_writer.write_mission_episode.side_effect = RuntimeError("DB down")

        # Should complete without raising
        summary = await post_task_learn(
            events=events,
            task="task",
            language="python",
            mission_id="test-mission-009",
            memory_store=mock_store,
            episode_writer=mock_writer,
        )
        assert isinstance(summary, dict)


# ---------------------------------------------------------------------------
# Dataclass structure
# ---------------------------------------------------------------------------


class TestDataclasses:
    def test_learned_pattern_fields(self):
        p = LearnedPattern(
            error_type="ImportError",
            error_detail="No module named 'flask'",
            fix_applied="pip install flask",
            language="python",
            library="flask",
            rounds_to_fix=2,
            source="debate",
        )
        assert p.error_type == "ImportError"
        assert p.rounds_to_fix == 2
        assert p.source == "debate"

    def test_knowledge_gap_fields(self):
        g = KnowledgeGap(
            query="how to use sqlalchemy",
            answer="Use Session() and db.commit()",
            was_used=True,
            language="python",
        )
        assert g.was_used is True
        assert g.language == "python"
