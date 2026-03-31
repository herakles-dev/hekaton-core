"""Tests for war-room-gh200/contracts.py — shared debate system contracts.

Covers:
- DebateOutcome protocol compliance for Sitrep and FormationResult
- Pydantic model validation (valid + invalid inputs)
- validate_handoff helper (success and failure paths)
- to_dict() on both types
"""
from __future__ import annotations

import pytest

from contracts import (
    DebateOutcome,
    ArchitectDecomposition,
    SapperSubmission,
    AuditorVerdict,
    validate_handoff,
    _PYDANTIC_AVAILABLE,
)


# ---------------------------------------------------------------------------
# Helpers: minimal concrete implementations of each result type
# ---------------------------------------------------------------------------


def _make_sitrep(**kwargs):
    """Return a Sitrep with sensible defaults, overridden by kwargs."""
    from adversarial_loop_gh200 import Sitrep
    defaults = dict(
        task="test task",
        mission_id="m-001",
        final_verdict="PASS",
        rounds_taken=2,
        total_ms=1500.0,
        debate_ms=1200.0,
        final_score=0.85,
        approved_artifact="def foo(): pass",
        raw_transcript="round 1...",
        scribe_summary="summary",
        scribe_findings=["f1"],
    )
    defaults.update(kwargs)
    return Sitrep(**defaults)


def _make_formation_result(**kwargs):
    """Return a FormationResult with sensible defaults, overridden by kwargs."""
    from formations.runner import FormationResult
    defaults = dict(
        task="test task",
        mission_id="m-002",
        final_verdict="PASS",
        rounds_taken=3,
        total_ms=2000.0,
        debate_ms=1800.0,
        final_score=0.9,
        approved_artifact="class Solution: pass",
        raw_transcript="actor logs...",
        post_processing={"summary": "formation summary", "findings": ["ff1"]},
    )
    defaults.update(kwargs)
    return FormationResult(**defaults)


# ---------------------------------------------------------------------------
# Protocol compliance
# ---------------------------------------------------------------------------


class TestDebateOutcomeProtocol:
    """Both Sitrep and FormationResult must satisfy DebateOutcome."""

    def test_sitrep_satisfies_protocol(self):
        sitrep = _make_sitrep()
        assert isinstance(sitrep, DebateOutcome), (
            "Sitrep does not satisfy the DebateOutcome protocol"
        )

    def test_formation_result_satisfies_protocol(self):
        fr = _make_formation_result()
        assert isinstance(fr, DebateOutcome), (
            "FormationResult does not satisfy the DebateOutcome protocol"
        )

    def test_plain_object_does_not_satisfy_protocol(self):
        """A random object missing required attrs should NOT satisfy the protocol."""
        class NotAResult:
            task = "x"
            # missing mission_id, final_verdict, final_score, etc.

        assert not isinstance(NotAResult(), DebateOutcome)

    def test_sitrep_required_attributes(self):
        s = _make_sitrep()
        for attr in ("task", "mission_id", "final_verdict", "final_score",
                     "rounds_taken", "total_ms", "approved_artifact"):
            assert hasattr(s, attr), f"Sitrep missing required attribute: {attr}"

    def test_formation_result_required_attributes(self):
        fr = _make_formation_result()
        for attr in ("task", "mission_id", "final_verdict", "final_score",
                     "rounds_taken", "total_ms", "approved_artifact"):
            assert hasattr(fr, attr), f"FormationResult missing required attribute: {attr}"


# ---------------------------------------------------------------------------
# to_dict() method
# ---------------------------------------------------------------------------


class TestToDict:
    def test_sitrep_to_dict_keys(self):
        s = _make_sitrep()
        d = s.to_dict()
        assert isinstance(d, dict)
        for key in ("task", "mission_id", "final_verdict", "final_score",
                    "rounds_taken", "total_ms", "approved_artifact"):
            assert key in d, f"to_dict() missing key: {key}"

    def test_sitrep_to_dict_values(self):
        s = _make_sitrep(final_verdict="FAIL", final_score=0.3)
        d = s.to_dict()
        assert d["final_verdict"] == "FAIL"
        assert d["final_score"] == pytest.approx(0.3)

    def test_sitrep_to_dict_scribe_fields(self):
        s = _make_sitrep(scribe_summary="my summary", scribe_findings=["x", "y"])
        d = s.to_dict()
        assert d["scribe_summary"] == "my summary"
        assert d["scribe_findings"] == ["x", "y"]

    def test_formation_result_to_dict_keys(self):
        fr = _make_formation_result()
        d = fr.to_dict()
        for key in ("task", "mission_id", "final_verdict", "final_score",
                    "rounds_taken", "total_ms", "approved_artifact"):
            assert key in d, f"to_dict() missing key: {key}"

    def test_formation_result_to_dict_scribe_fields(self):
        fr = _make_formation_result(
            post_processing={"summary": "fr summary", "findings": ["ff"]}
        )
        d = fr.to_dict()
        assert d["scribe_summary"] == "fr summary"
        assert d["scribe_findings"] == ["ff"]

    def test_formation_result_to_dict_no_scribe(self):
        fr = _make_formation_result(post_processing={})
        d = fr.to_dict()
        assert d["scribe_summary"] == ""
        assert d["scribe_findings"] == []

    def test_to_sitrep_dict_alias_still_works(self):
        """Backward-compat alias must delegate to to_dict()."""
        fr = _make_formation_result()
        assert fr.to_sitrep_dict() == fr.to_dict()


# ---------------------------------------------------------------------------
# Pydantic models — valid inputs
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestArchitectDecompositionValid:
    def test_minimal(self):
        m = ArchitectDecomposition(tasks=[{"description": "task 1"}])
        assert len(m.tasks) == 1

    def test_multiple_tasks(self):
        m = ArchitectDecomposition(tasks=[
            {"description": "task 1"},
            {"description": "task 2"},
        ])
        assert len(m.tasks) == 2

    def test_extra_fields_allowed(self):
        m = ArchitectDecomposition(
            tasks=[{"description": "t"}],
            project_name="myproject",
            language="python",
        )
        assert m.project_name == "myproject"  # type: ignore[attr-defined]


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestArchitectDecompositionInvalid:
    def test_empty_tasks_rejected(self):
        with pytest.raises(Exception):
            ArchitectDecomposition(tasks=[])

    def test_missing_tasks_rejected(self):
        with pytest.raises(Exception):
            ArchitectDecomposition()  # type: ignore[call-arg]


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestSapperSubmissionValid:
    def test_minimal(self):
        m = SapperSubmission(files={"solution.py": "def foo(): pass"})
        assert "solution.py" in m.files

    def test_multiple_files(self):
        m = SapperSubmission(files={
            "app.py": "from flask import Flask",
            "tests/test_app.py": "def test_ok(): pass",
        })
        assert len(m.files) == 2

    def test_extra_fields_allowed(self):
        m = SapperSubmission(
            files={"main.py": "print('hi')"},
            test_cmd="pytest",
        )
        assert m.test_cmd == "pytest"  # type: ignore[attr-defined]


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestSapperSubmissionInvalid:
    def test_empty_files_rejected(self):
        with pytest.raises(Exception):
            SapperSubmission(files={})

    def test_missing_files_rejected(self):
        with pytest.raises(Exception):
            SapperSubmission()  # type: ignore[call-arg]


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestAuditorVerdictValid:
    def test_pass_verdict(self):
        m = AuditorVerdict(verdict="PASS", score=0.9)
        assert m.verdict == "PASS"
        assert m.score == pytest.approx(0.9)

    def test_fail_verdict(self):
        m = AuditorVerdict(verdict="FAIL", score=0.1, reasoning="bad code")
        assert m.verdict == "FAIL"
        assert m.reasoning == "bad code"

    def test_zero_score(self):
        m = AuditorVerdict(verdict="FAIL", score=0.0)
        assert m.score == 0.0

    def test_max_score(self):
        m = AuditorVerdict(verdict="PASS", score=1.0)
        assert m.score == 1.0

    def test_extra_fields_allowed(self):
        m = AuditorVerdict(verdict="PASS", score=0.8, round=2)
        assert m.round == 2  # type: ignore[attr-defined]


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestAuditorVerdictInvalid:
    def test_unknown_verdict_rejected(self):
        with pytest.raises(Exception):
            AuditorVerdict(verdict="UNKNOWN", score=0.5)

    def test_score_above_1_rejected(self):
        with pytest.raises(Exception):
            AuditorVerdict(verdict="PASS", score=1.1)

    def test_negative_score_rejected(self):
        with pytest.raises(Exception):
            AuditorVerdict(verdict="FAIL", score=-0.1)

    def test_missing_verdict_rejected(self):
        with pytest.raises(Exception):
            AuditorVerdict(score=0.5)  # type: ignore[call-arg]

    def test_missing_score_rejected(self):
        with pytest.raises(Exception):
            AuditorVerdict(verdict="PASS")  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# validate_handoff helper
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _PYDANTIC_AVAILABLE, reason="pydantic not installed")
class TestValidateHandoff:
    def test_valid_auditor_verdict_returns_model(self):
        result = validate_handoff(
            {"verdict": "PASS", "score": 0.85},
            AuditorVerdict,
            "auditor round=1",
        )
        assert result is not None
        assert result.verdict == "PASS"

    def test_invalid_auditor_verdict_returns_none(self):
        result = validate_handoff(
            {"verdict": "UNKNOWN", "score": 0.5},
            AuditorVerdict,
            "auditor round=1",
        )
        assert result is None

    def test_valid_sapper_submission_returns_model(self):
        result = validate_handoff(
            {"files": {"main.py": "x = 1"}},
            SapperSubmission,
            "sapper round=1",
        )
        assert result is not None
        assert "main.py" in result.files

    def test_invalid_sapper_empty_files_returns_none(self):
        result = validate_handoff(
            {"files": {}},
            SapperSubmission,
            "sapper round=1",
        )
        assert result is None

    def test_valid_architect_decomposition_returns_model(self):
        result = validate_handoff(
            {"tasks": [{"description": "build app"}]},
            ArchitectDecomposition,
            "architect",
        )
        assert result is not None
        assert len(result.tasks) == 1

    def test_invalid_architect_empty_tasks_returns_none(self):
        result = validate_handoff(
            {"tasks": []},
            ArchitectDecomposition,
            "architect",
        )
        assert result is None

    def test_none_model_class_returns_none(self):
        """When model_class is None (pydantic absent), always return None."""
        result = validate_handoff(
            {"verdict": "PASS", "score": 1.0},
            None,
            "test",
        )
        assert result is None

    def test_validation_failure_does_not_raise(self):
        """A bad payload must never propagate an exception — only log."""
        result = validate_handoff(
            {"completely": "wrong"},
            AuditorVerdict,
            "bad payload",
        )
        assert result is None  # no exception raised

    def test_context_label_in_warning(self, caplog):
        """The context string should appear in the warning log message."""
        import logging
        with caplog.at_level(logging.WARNING, logger="contracts"):
            validate_handoff(
                {"verdict": "INVALID", "score": 99.0},
                AuditorVerdict,
                "my-context-label",
            )
        assert "my-context-label" in caplog.text
