"""Unit tests for war-room-gh200/memory/episode_writer.py.

All dependencies (MemoryStore, EmbeddingEngine) are mocked — no live
PostgreSQL or ONNX model required.

Test coverage:
    - test_write_pass_episode: correct fields forwarded to store
    - test_write_fail_episode: lessons_learned reflects failure
    - test_summary_from_scribe: scribe_summary used when provided
    - test_summary_from_events: compressed from events when no scribe_summary
    - test_findings_capped: max 10 findings, each max 200 chars
    - test_embedding_input_format: embed_text called with correct composite string
    - test_embedding_failure_skips_episode: graceful degradation on embed error
    - test_duplicate_episode_returns_minus_one: store returns -1 → writer passes it through
    - test_pass_quick: lessons_learned for PASS in 1-2 rounds
    - test_pass_slow: lessons_learned for PASS in 3+ rounds
    - test_summary_cap_1000: summary truncated to 1000 chars from scribe
    - test_findings_from_events_fallback: findings extracted from last sapper event
    - test_extract_error_pattern: dominant error type extracted from debate events
    - test_extract_fix_applied: fix description extracted from passing rounds
    - test_extract_library_used: library detected from goal and file contents
    - test_structured_fields_in_lessons: new fields appear in lessons_learned
    - test_extraction_fallback_empty_string: graceful empty-string defaults
"""

from __future__ import annotations

from unittest.mock import MagicMock, call

import pytest

from memory.episode_writer import (
    EpisodeWriter,
    _MAX_FINDING_CHARS,
    _MAX_FINDINGS,
    _MAX_SUMMARY_CHARS,
    _extract_error_hint,
    _extract_error_pattern,
    _extract_fix_applied,
    _extract_library_used,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_embedding(dim: int = 384, seed: float = 0.1) -> list[float]:
    """Generate a deterministic fake embedding."""
    return [seed + i * 0.001 for i in range(dim)]


def _make_writer(store_return_id: int = 42) -> tuple[EpisodeWriter, MagicMock, MagicMock]:
    """Return (writer, mock_store, mock_embedding_engine)."""
    mock_store = MagicMock()
    mock_store.write_episode.return_value = store_return_id

    mock_engine = MagicMock()
    mock_engine.embed_text.return_value = _fake_embedding()

    writer = EpisodeWriter(store=mock_store, embedding_engine=mock_engine)
    return writer, mock_store, mock_engine


def _simple_events() -> list[dict]:
    """Minimal debate event list using actual actor/kind/payload format."""
    return [
        {"actor": "Sapper", "kind": "submission", "payload": {
            "verdict": "FAIL", "artifact_preview": "Flask code", "parse_ok": True, "round": 1,
        }},
        {"actor": "Executor", "kind": "execution", "payload": {
            "round": 1, "exit_code": 1, "timed_out": False,
            "test_summary": "FAILED test_app.py::test_404 - AssertionError",
            "test_passed": 2, "test_failed": 1, "duration_ms": 1200, "files_count": 3,
        }},
        {"actor": "Auditor", "kind": "verdict", "payload": {
            "verdict": "FAIL", "score": 0.5, "trace_preview": "Missing error handling for 404",
            "round": 1, "parse_ok": True,
        }},
        {"actor": "Sapper", "kind": "submission", "payload": {
            "verdict": "PASS", "artifact_preview": "Fixed Flask code", "parse_ok": True, "round": 2,
        }},
        {"actor": "Executor", "kind": "execution", "payload": {
            "round": 2, "exit_code": 0, "timed_out": False,
            "test_summary": "3 passed", "test_passed": 3, "test_failed": 0,
            "duration_ms": 800, "files_count": 3,
        }},
        {"actor": "Auditor", "kind": "verdict", "payload": {
            "verdict": "PASS", "score": 0.92, "trace_preview": "All criteria met",
            "round": 2, "parse_ok": True,
        }},
    ]


# ---------------------------------------------------------------------------
# Core write tests
# ---------------------------------------------------------------------------

class TestWritePassEpisode:
    def test_write_pass_episode(self):
        """Correct fields are forwarded to store.write_episode on PASS."""
        writer, mock_store, mock_engine = _make_writer(store_return_id=7)

        eid = writer.write_mission_episode(
            mission_id="m-pass-001",
            task="Build a Flask REST API",
            target_name="flask-api",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.92,
            rounds_taken=2,
            debate_events=_simple_events(),
            scribe_summary="Sapper built Flask API; Auditor passed after 2 rounds.",
            scribe_findings=["pytest passing", "404 handler present", "input validation added"],
        )

        assert eid == 7
        mock_store.write_episode.assert_called_once()
        kwargs = mock_store.write_episode.call_args[1] if mock_store.write_episode.call_args[1] else {}
        args = mock_store.write_episode.call_args[0] if mock_store.write_episode.call_args[0] else ()

        # Collect all args by inspecting the call (handles both positional + kw).
        call_kwargs = mock_store.write_episode.call_args
        all_args = {}
        if call_kwargs.args:
            import inspect
            from memory.episode_writer import EpisodeWriter as EW
            param_names = list(inspect.signature(EW.write_mission_episode).parameters.keys())[1:]
            # write_episode params (from store.py):
            # mission_id, target_name, target_type, mission_pass, final_score,
            # debate_round_count, transcript_summary, key_findings, lessons_learned, embedding
            store_param_names = [
                "mission_id", "target_name", "target_type", "mission_pass",
                "final_score", "debate_round_count", "transcript_summary",
                "key_findings", "lessons_learned", "embedding",
            ]
            for i, v in enumerate(call_kwargs.args):
                if i < len(store_param_names):
                    all_args[store_param_names[i]] = v
        all_args.update(call_kwargs.kwargs or {})

        assert all_args.get("mission_id") == "m-pass-001"
        assert all_args.get("target_name") == "flask-api"
        assert all_args.get("target_type") == "python-app"
        assert all_args.get("mission_pass") is True
        assert all_args.get("final_score") == 0.92
        assert all_args.get("debate_round_count") == 2
        # transcript_summary is structured extraction from debate events
        summary = all_args.get("transcript_summary", "")
        assert "Scores:" in summary  # Contains score progression
        assert len(summary) <= _MAX_SUMMARY_CHARS
        # key_findings come from scribe_findings
        assert all_args.get("key_findings") == ["pytest passing", "404 handler present", "input validation added"]
        # embedding must be 384-dim list
        assert isinstance(all_args.get("embedding"), list)
        assert len(all_args.get("embedding")) == 384


class TestWriteFailEpisode:
    def test_write_fail_episode(self):
        """lessons_learned reflects failure when final_verdict is FAIL."""
        writer, mock_store, mock_engine = _make_writer(store_return_id=8)

        writer.write_mission_episode(
            mission_id="m-fail-001",
            task="Build a Node.js server",
            target_name="node-server",
            target_type="node-app",
            final_verdict="FAIL",
            final_score=0.41,
            rounds_taken=5,
            debate_events=_simple_events(),
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        lessons = call_kwargs.get("lessons_learned", "")
        assert "FAIL" in lessons
        assert "5 rounds" in lessons

    def test_write_fail_episode_mission_pass_false(self):
        """mission_pass is False when verdict is FAIL."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-fail-002",
            task="task",
            target_name="target",
            target_type="binary",
            final_verdict="FAIL",
            final_score=0.3,
            rounds_taken=3,
            debate_events=[],
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        assert call_kwargs.get("mission_pass") is False


# ---------------------------------------------------------------------------
# Summary building
# ---------------------------------------------------------------------------

class TestSummaryFromScribe:
    def test_summary_from_scribe_fallback(self):
        """When no structured events exist, scribe_summary is used as fallback."""
        writer, mock_store, mock_engine = _make_writer()

        scribe_text = "Mission completed. Sapper generated REST API; Auditor PASS after 1 round."
        writer.write_mission_episode(
            mission_id="m-scribe-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.95,
            rounds_taken=1,
            debate_events=[],  # No structured events
            scribe_summary=scribe_text,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        assert call_kwargs.get("transcript_summary") == scribe_text

    def test_summary_prefers_structured_over_scribe(self):
        """When structured events exist, they are preferred over scribe_summary."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-struct-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=2,
            debate_events=_simple_events(),
            scribe_summary="This would be ignored",
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        summary = call_kwargs.get("transcript_summary", "")
        assert "Scores:" in summary  # Structured extraction won

    def test_summary_cap_1000(self):
        """Scribe summary longer than 1000 chars is truncated."""
        writer, mock_store, _ = _make_writer()

        long_summary = "x" * 1500
        writer.write_mission_episode(
            mission_id="m-cap-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.8,
            rounds_taken=1,
            debate_events=[],
            scribe_summary=long_summary,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        summary = call_kwargs.get("transcript_summary", "")
        assert len(summary) == _MAX_SUMMARY_CHARS
        assert _MAX_SUMMARY_CHARS == 1000


class TestSummaryFromEvents:
    def test_summary_from_events(self):
        """When no scribe_summary, summary is compressed from debate_events."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-events-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.88,
            rounds_taken=2,
            debate_events=_simple_events(),
            scribe_summary=None,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        summary = call_kwargs.get("transcript_summary", "")
        # Summary must contain structured data from events (scores, exec results).
        assert "Scores:" in summary or "exec:" in summary
        assert len(summary) <= _MAX_SUMMARY_CHARS

    def test_summary_from_events_empty(self):
        """Empty events list produces an empty summary (not a crash)."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-empty-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="FAIL",
            final_score=0.0,
            rounds_taken=0,
            debate_events=[],
            scribe_summary=None,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        summary = call_kwargs.get("transcript_summary", "UNSET")
        assert isinstance(summary, str)

    def test_summary_from_events_shows_score_progression(self):
        """Summary shows round-by-round score progression from verdicts."""
        writer, mock_store, _ = _make_writer()

        events = [
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.3, "trace_preview": "Missing tests", "round": 1,
            }},
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 2, "exit_code": 0, "timed_out": False,
                "test_summary": "5 passed", "test_passed": 5, "test_failed": 0,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "PASS", "score": 0.9, "trace_preview": "All criteria met", "round": 2,
            }},
        ]

        writer.write_mission_episode(
            mission_id="m-rounds-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=2,
            debate_events=events,
            scribe_summary=None,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        summary = call_kwargs.get("transcript_summary", "")
        # Should contain score progression and execution results.
        assert "R1:FAIL" in summary
        assert "R2:PASS" in summary
        assert "exec:" in summary


# ---------------------------------------------------------------------------
# Findings building
# ---------------------------------------------------------------------------

class TestFindingsCapped:
    def test_findings_capped_at_max(self):
        """More than 10 scribe_findings are capped to 10."""
        writer, mock_store, _ = _make_writer()

        many_findings = [f"Finding number {i}" for i in range(20)]
        writer.write_mission_episode(
            mission_id="m-cap-findings-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
            scribe_findings=many_findings,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        findings = call_kwargs.get("key_findings", [])
        assert len(findings) == _MAX_FINDINGS

    def test_finding_length_capped(self):
        """Each finding is capped at 200 characters."""
        writer, mock_store, _ = _make_writer()

        long_findings = ["x" * 400 for _ in range(3)]
        writer.write_mission_episode(
            mission_id="m-len-findings-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
            scribe_findings=long_findings,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        findings = call_kwargs.get("key_findings", [])
        for f in findings:
            assert len(f) <= _MAX_FINDING_CHARS
        assert _MAX_FINDING_CHARS == 200

    def test_findings_from_events_fallback(self):
        """When no scribe_findings, findings are extracted from last sapper event."""
        writer, mock_store, _ = _make_writer()

        events = [
            {"role": "sapper", "content": "Line 1 finding\nLine 2 finding\nLine 3 finding"},
            {"role": "auditor", "content": "PASS"},
        ]
        writer.write_mission_episode(
            mission_id="m-fallback-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.85,
            rounds_taken=1,
            debate_events=events,
            scribe_findings=None,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        findings = call_kwargs.get("key_findings", [])
        # Must have extracted lines from the sapper content.
        assert len(findings) > 0
        assert all(len(f) <= _MAX_FINDING_CHARS for f in findings)

    def test_findings_empty_when_no_sapper_events(self):
        """Empty findings list when no sapper events and no scribe_findings."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-no-sapper-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="FAIL",
            final_score=0.0,
            rounds_taken=0,
            debate_events=[{"role": "auditor", "content": "No sapper seen."}],
            scribe_findings=None,
        )

        call_kwargs = mock_store.write_episode.call_args.kwargs
        findings = call_kwargs.get("key_findings", "UNSET")
        assert findings == []


# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------

class TestEmbeddingInputFormat:
    def test_embedding_input_format(self):
        """embed_text is called with composite string: '{target_type}: {findings} {summary}'."""
        writer, mock_store, mock_engine = _make_writer()

        mock_engine.embed_text.return_value = _fake_embedding()

        writer.write_mission_episode(
            mission_id="m-embed-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
            scribe_summary="Summary text here.",
            scribe_findings=["finding one", "finding two"],
        )

        mock_engine.embed_text.assert_called_once()
        composite = mock_engine.embed_text.call_args[0][0]
        assert composite.startswith("python-app:")
        assert "finding one" in composite
        assert "finding two" in composite
        assert "Summary text here." in composite

    def test_embedding_uses_at_most_5_findings(self):
        """Only the first 5 findings are included in the embedding composite string."""
        writer, mock_store, mock_engine = _make_writer()

        findings = [f"finding-{i}" for i in range(8)]
        writer.write_mission_episode(
            mission_id="m-embed-5-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
            scribe_findings=findings,
        )

        composite = mock_engine.embed_text.call_args[0][0]
        # Findings 0-4 must be present.
        for i in range(5):
            assert f"finding-{i}" in composite
        # Findings 5-7 must NOT appear in the embedding input.
        for i in range(5, 8):
            assert f"finding-{i}" not in composite

    def test_embedding_failure_skips_episode(self):
        """If embed_text raises, episode is not written and -1 is returned."""
        mock_store = MagicMock()
        mock_engine = MagicMock()
        mock_engine.embed_text.side_effect = RuntimeError("ONNX session failed")

        writer = EpisodeWriter(store=mock_store, embedding_engine=mock_engine)

        result = writer.write_mission_episode(
            mission_id="m-embed-fail-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
        )

        assert result == -1
        mock_store.write_episode.assert_not_called()


# ---------------------------------------------------------------------------
# Duplicate handling
# ---------------------------------------------------------------------------

class TestDuplicateEpisode:
    def test_duplicate_episode_returns_minus_one(self):
        """When store returns -1 (ON CONFLICT), writer passes -1 through."""
        writer, mock_store, _ = _make_writer(store_return_id=-1)

        result = writer.write_mission_episode(
            mission_id="m-dup-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=2,
            debate_events=[],
        )

        assert result == -1
        # store.write_episode was still called — duplicate detection is DB-side.
        mock_store.write_episode.assert_called_once()


# ---------------------------------------------------------------------------
# Lessons learned templates
# ---------------------------------------------------------------------------

class TestLessonsLearned:
    def test_pass_with_metrics(self):
        """PASS lessons include verdict and score."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-quick-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=1.0,
            rounds_taken=1,
            debate_events=[],
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "PASS" in lessons
        assert "1.00" in lessons

    def test_pass_with_score_trend(self):
        """Lessons include score improvement when scores improve across rounds."""
        writer, mock_store, _ = _make_writer()

        events = [
            {"actor": "Auditor", "kind": "verdict", "payload": {"verdict": "FAIL", "score": 0.4, "round": 1}},
            {"actor": "Auditor", "kind": "verdict", "payload": {"verdict": "PASS", "score": 0.88, "round": 2}},
        ]
        writer.write_mission_episode(
            mission_id="m-quick-002",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.88,
            rounds_taken=2,
            debate_events=events,
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "PASS" in lessons
        assert "improved" in lessons.lower()

    def test_fail_with_exec_error(self):
        """FAIL lessons extract error hints from execution events."""
        writer, mock_store, _ = _make_writer()

        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 1, "timed_out": False,
                "test_summary": "ModuleNotFoundError: No module named 'flask_sqlalchemy'",
                "test_passed": 0, "test_failed": 3,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.2, "trace_preview": "Code fails to import",
                "round": 1,
            }},
        ]
        writer.write_mission_episode(
            mission_id="m-fail-003",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="FAIL",
            final_score=0.2,
            rounds_taken=5,
            debate_events=events,
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "FAIL" in lessons
        assert "flask_sqlalchemy" in lessons or "module" in lessons.lower()

    def test_fail_lessons_basic(self):
        """FAIL with no events still includes verdict and rounds."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-fail-004",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="FAIL",
            final_score=0.45,
            rounds_taken=5,
            debate_events=[],
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "FAIL" in lessons
        assert "5 rounds" in lessons

    def test_lessons_score_formatted(self):
        """Score in lessons_learned is formatted to 2 decimal places."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-score-001",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.926789,
            rounds_taken=1,
            debate_events=[],
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "0.93" in lessons  # 2 d.p. rounding


# ---------------------------------------------------------------------------
# New field: _extract_error_pattern
# ---------------------------------------------------------------------------

class TestExtractErrorPattern:
    def test_import_error_detected(self):
        """ImportError is extracted when modulenotfounderror appears in events."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "test_summary": "ModuleNotFoundError: No module named 'flask'",
                "exit_code": 1,
            }},
        ]
        result = _extract_error_pattern(events)
        assert result == "ImportError"

    def test_syntax_error_detected(self):
        """SyntaxError is extracted when syntaxerror appears."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "test_summary": "SyntaxError: invalid syntax at line 42",
                "exit_code": 1,
            }},
        ]
        result = _extract_error_pattern(events)
        assert result == "SyntaxError"

    def test_timeout_error_detected(self):
        """TimeoutError is extracted when 'timed out' appears."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "test_summary": "Process timed out after 30 seconds",
                "exit_code": 1,
            }},
        ]
        result = _extract_error_pattern(events)
        assert result == "TimeoutError"

    def test_most_frequent_error_wins(self):
        """The most frequently seen error label is returned when multiple types appear."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "test_summary": "AssertionError: expected True but got False",
            }},
            {"actor": "Executor", "kind": "execution", "payload": {
                "test_summary": "AssertionError: value mismatch",
            }},
            {"actor": "Executor", "kind": "execution", "payload": {
                "test_summary": "SyntaxError: invalid syntax",
            }},
        ]
        result = _extract_error_pattern(events)
        assert result == "AssertionError"

    def test_empty_events_returns_empty_string(self):
        """Empty debate rounds produce an empty string — never crash."""
        assert _extract_error_pattern([]) == ""

    def test_no_error_keywords_returns_empty_string(self):
        """Events with no error keywords return empty string."""
        events = [
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "PASS", "score": 0.95, "trace_preview": "All good",
            }},
        ]
        result = _extract_error_pattern(events)
        assert result == ""

    def test_role_content_format_supported(self):
        """role/content format (legacy) is also parsed correctly."""
        events = [
            {"role": "executor", "content": "ImportError: cannot import name 'app'"},
        ]
        result = _extract_error_pattern(events)
        assert result == "ImportError"

    def test_returns_string_always(self):
        """Return type is always str, never None or other type."""
        for events in [[], [{}], [{"role": "x", "content": ""}]]:
            result = _extract_error_pattern(events)
            assert isinstance(result, str)


# ---------------------------------------------------------------------------
# New field: _extract_fix_applied
# ---------------------------------------------------------------------------

class TestExtractFixApplied:
    def test_import_error_fix(self):
        """'added missing import' returned when prior round had import error and final is PASS."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 1, "timed_out": False,
                "test_summary": "ModuleNotFoundError: No module named 'requests'",
                "test_passed": 0, "test_failed": 3,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.2, "round": 1,
            }},
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 2, "exit_code": 0, "timed_out": False,
                "test_summary": "3 passed", "test_passed": 3, "test_failed": 0,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "PASS", "score": 0.9, "round": 2,
                "trace_preview": "All criteria met",
            }},
        ]
        result = _extract_fix_applied(events)
        assert result == "added missing import"

    def test_syntax_error_fix(self):
        """'fixed syntax error' returned when prior round had SyntaxError."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 1,
                "test_summary": "SyntaxError: unexpected indent",
                "test_passed": 0, "test_failed": 0,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.1, "round": 1,
            }},
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 2, "exit_code": 0,
                "test_summary": "2 passed", "test_passed": 2, "test_failed": 0,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "PASS", "score": 0.88, "round": 2,
            }},
        ]
        result = _extract_fix_applied(events)
        assert result == "fixed syntax error"

    def test_fail_verdict_returns_empty(self):
        """Empty string returned when final verdict is FAIL."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 1,
                "test_summary": "3 failed", "test_passed": 0, "test_failed": 3,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.3, "round": 1,
            }},
        ]
        result = _extract_fix_applied(events)
        assert result == ""

    def test_no_verdicts_returns_empty(self):
        """Empty string returned when no auditor verdict events exist."""
        events = [
            {"actor": "Sapper", "kind": "submission", "payload": {"round": 1}},
        ]
        result = _extract_fix_applied(events)
        assert result == ""

    def test_empty_events_returns_empty_string(self):
        """Empty debate rounds produce empty string."""
        assert _extract_fix_applied([]) == ""

    def test_first_pass_success(self):
        """'first-pass success' returned when no prior execution failures."""
        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 0,
                "test_summary": "5 passed", "test_passed": 5, "test_failed": 0,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "PASS", "score": 0.95, "round": 1,
            }},
        ]
        result = _extract_fix_applied(events)
        assert "first-pass success" in result
        assert "5" in result

    def test_returns_string_always(self):
        """Return type is always str."""
        for events in [[], [{}], [{"kind": "verdict", "actor": "auditor", "payload": {}}]]:
            assert isinstance(_extract_fix_applied(events), str)


# ---------------------------------------------------------------------------
# New field: _extract_library_used
# ---------------------------------------------------------------------------

class TestExtractLibraryUsed:
    def test_flask_from_goal(self):
        """'flask' detected from goal text."""
        result = _extract_library_used("Build a Flask REST API with tests", {})
        assert result == "flask"

    def test_numpy_from_goal(self):
        """'numpy' detected from goal text."""
        result = _extract_library_used("Process data arrays using numpy", {})
        assert result == "numpy"

    def test_pytest_from_goal(self):
        """'pytest' detected from goal text."""
        result = _extract_library_used("Write pytest unit tests for the module", {})
        assert result == "pytest"

    def test_library_from_file_content(self):
        """Library detected from file import statements when not in goal."""
        files = {"app.py": "import numpy as np\n\ndef compute(): pass"}
        result = _extract_library_used("Compute values", files)
        assert result == "numpy"

    def test_goal_takes_priority_over_file(self):
        """Flask in goal wins even if numpy is in file content (earlier in list)."""
        files = {"data.py": "import numpy as np"}
        result = _extract_library_used("Build a Flask application", files)
        assert result == "flask"

    def test_unknown_library_returns_empty(self):
        """Empty string returned when no known library is found."""
        result = _extract_library_used("Build a custom binary protocol handler", {})
        assert result == ""

    def test_empty_goal_and_files_returns_empty(self):
        """Empty inputs produce empty string — never crash."""
        assert _extract_library_used("", {}) == ""

    def test_fastapi_detected(self):
        """'fastapi' detected in goal."""
        result = _extract_library_used("Create a FastAPI microservice", {})
        assert result == "fastapi"

    def test_zmq_from_goal(self):
        """'zmq' detected from goal text."""
        result = _extract_library_used("Build a ZMQ message broker", {})
        assert result == "zmq"

    def test_returns_string_always(self):
        """Return type is always str, never None."""
        assert isinstance(_extract_library_used("anything", {}), str)
        assert isinstance(_extract_library_used("", {"f": None}), str)

    def test_non_string_file_content_is_safe(self):
        """Non-string file content values do not crash."""
        files = {"config.json": None, "data.py": 42}
        result = _extract_library_used("task", files)
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# Integration: structured fields appear in lessons_learned
# ---------------------------------------------------------------------------

class TestStructuredFieldsIntegration:
    def test_error_pattern_in_lessons(self):
        """error_pattern appears in lessons_learned metadata block."""
        writer, mock_store, _ = _make_writer()

        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 1, "timed_out": False,
                "test_summary": "SyntaxError: invalid syntax",
                "test_passed": 0, "test_failed": 1,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.2, "round": 1,
            }},
        ]
        writer.write_mission_episode(
            mission_id="m-meta-001",
            task="Build a tool",
            target_name="tool",
            target_type="python-app",
            final_verdict="FAIL",
            final_score=0.2,
            rounds_taken=1,
            debate_events=events,
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "[meta:" in lessons
        assert "error=SyntaxError" in lessons

    def test_library_used_in_lessons(self):
        """library_used appears in lessons_learned metadata block when flask in task."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-meta-002",
            task="Build a Flask REST API",
            target_name="flask-api",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "lib=flask" in lessons

    def test_fix_applied_in_lessons_on_pass(self):
        """fix_applied appears in lessons_learned when PASS after prior import error."""
        writer, mock_store, _ = _make_writer()

        events = [
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 1, "exit_code": 1,
                "test_summary": "ImportError: cannot import 'app'",
                "test_passed": 0, "test_failed": 2,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "FAIL", "score": 0.3, "round": 1,
            }},
            {"actor": "Executor", "kind": "execution", "payload": {
                "round": 2, "exit_code": 0,
                "test_summary": "2 passed", "test_passed": 2, "test_failed": 0,
            }},
            {"actor": "Auditor", "kind": "verdict", "payload": {
                "verdict": "PASS", "score": 0.9, "round": 2,
                "trace_preview": "All criteria met",
            }},
        ]
        writer.write_mission_episode(
            mission_id="m-meta-003",
            task="Build module",
            target_name="module",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=2,
            debate_events=events,
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "fix=added missing import" in lessons

    def test_no_metadata_when_no_fields_detected(self):
        """No [meta: ...] block when none of the three fields are detected."""
        writer, mock_store, _ = _make_writer()

        writer.write_mission_episode(
            mission_id="m-meta-004",
            task="Do something unspecified",
            target_name="target",
            target_type="binary",
            final_verdict="PASS",
            final_score=0.8,
            rounds_taken=1,
            debate_events=[],
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        # No meta block should be present when all three fields are empty.
        assert "[meta:" not in lessons

    def test_lessons_still_capped_at_max(self):
        """lessons_learned is always capped at _MAX_SUMMARY_CHARS even with metadata."""
        writer, mock_store, _ = _make_writer()

        # Use many execution failures to bloat lessons text.
        events = []
        for i in range(10):
            events.append({"actor": "Executor", "kind": "execution", "payload": {
                "round": i + 1, "exit_code": 1, "timed_out": False,
                "test_summary": f"AssertionError: value mismatch in test_{i} with extra long description " + "x" * 80,
                "test_passed": 0, "test_failed": 5,
            }})

        writer.write_mission_episode(
            mission_id="m-meta-005",
            task="Build a Flask REST API with database integration",
            target_name="api",
            target_type="python-app",
            final_verdict="FAIL",
            final_score=0.1,
            rounds_taken=10,
            debate_events=events,
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert len(lessons) <= _MAX_SUMMARY_CHARS

    def test_files_param_used_for_library_detection(self):
        """files parameter is forwarded to _extract_library_used."""
        writer, mock_store, _ = _make_writer()

        files = {"requirements.txt": "flask\ngunicorn\npsycopg2"}
        writer.write_mission_episode(
            mission_id="m-meta-006",
            task="Build a web server",
            target_name="web",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.85,
            rounds_taken=1,
            debate_events=[],
            files=files,
        )

        lessons = mock_store.write_episode.call_args.kwargs.get("lessons_learned", "")
        assert "lib=flask" in lessons

    def test_extraction_graceful_on_malformed_events(self):
        """Malformed events (None values, missing keys) never crash extraction."""
        writer, mock_store, _ = _make_writer()

        malformed_events = [
            None,
            {},
            {"actor": None, "kind": None, "payload": None},
            {"actor": "Executor", "kind": "execution", "payload": "not-a-dict"},
            {"role": "auditor", "content": None},
        ]
        # Filter out None at the list level — the writer receives a list of dicts.
        events = [e for e in malformed_events if e is not None]

        result = writer.write_mission_episode(
            mission_id="m-meta-007",
            task="task",
            target_name="target",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.5,
            rounds_taken=1,
            debate_events=events,
        )

        # Should not raise; episode written (or -1 from mock).
        assert isinstance(result, int)
