"""Unit tests for war-room-gh200/self_improve/trajectory.py.

Tests trajectory analysis, failure classification, blame attribution,
and evolution triggering using mocked database.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

_mock_psycopg2 = MagicMock()
_mock_psycopg2.extras.RealDictCursor = MagicMock()

with patch.dict(
    "sys.modules",
    {"psycopg2": _mock_psycopg2, "psycopg2.extras": _mock_psycopg2.extras},
):
    from self_improve.trajectory import (
        TrajectoryAnalyser,
        TrajectoryRecord,
        RoundDetail,
        FailureCategory,
        FailureCluster,
        _classify_failure,
        _extract_blame,
    )


# ---------------------------------------------------------------------------
# _classify_failure
# ---------------------------------------------------------------------------


class TestClassifyFailure:
    def test_syntax_error(self):
        texts = ["SyntaxError: unexpected EOF", "code is malformed"]
        assert _classify_failure(texts) == FailureCategory.SYNTAX

    def test_import_error(self):
        texts = ["ModuleNotFoundError: No module named 'flask'"]
        assert _classify_failure(texts) == FailureCategory.IMPORT

    def test_logic_error(self):
        texts = ["AssertionError: expected 5 but got 3", "test failed"]
        assert _classify_failure(texts) == FailureCategory.LOGIC

    def test_timeout(self):
        texts = ["execution timed out after 60s"]
        assert _classify_failure(texts) == FailureCategory.TIMEOUT

    def test_test_infrastructure(self):
        texts = ["no tests found", "conftest.py missing"]
        assert _classify_failure(texts) == FailureCategory.TEST

    def test_structure(self):
        texts = ["file not found: src/app.py", "import path wrong"]
        assert _classify_failure(texts) == FailureCategory.STRUCTURE

    def test_format(self):
        texts = ["missing function definition", "output format violated"]
        assert _classify_failure(texts) == FailureCategory.FORMAT

    def test_unknown(self):
        texts = ["something completely unrelated happened"]
        assert _classify_failure(texts) == FailureCategory.UNKNOWN

    def test_empty(self):
        assert _classify_failure([]) == FailureCategory.UNKNOWN

    def test_multiple_categories_picks_highest(self):
        texts = [
            "ModuleNotFoundError: flask",
            "ImportError: no module",
            "also SyntaxError once",
        ]
        # import patterns appear 2x, syntax 1x → import wins
        assert _classify_failure(texts) == FailureCategory.IMPORT


# ---------------------------------------------------------------------------
# _extract_blame
# ---------------------------------------------------------------------------


class TestExtractBlame:
    def _make_rounds(
        self,
        scores: list[float | None] | None = None,
        sapper_outputs: list[str] | None = None,
    ) -> list[RoundDetail]:
        rounds = []
        if scores:
            for i, score in enumerate(scores):
                rounds.append(
                    RoundDetail(
                        round_number=i + 1,
                        persona="auditor",
                        content_preview=f"Round {i+1} verdict",
                        verdict="FAIL",
                        score=score,
                        token_count=100,
                        latency_ms=500,
                    )
                )
        if sapper_outputs:
            for i, output in enumerate(sapper_outputs):
                rounds.append(
                    RoundDetail(
                        round_number=i + 1,
                        persona="sapper",
                        content_preview=output,
                        verdict=None,
                        score=None,
                        token_count=200,
                        latency_ms=1000,
                    )
                )
        return rounds

    def test_timeout_blames_sapper(self):
        rounds = self._make_rounds(scores=[0.3])
        persona, reason = _extract_blame(rounds, FailureCategory.TIMEOUT)
        assert persona == "sapper"
        assert "timed out" in reason.lower()

    def test_syntax_blames_sapper(self):
        rounds = self._make_rounds(scores=[0.2])
        persona, reason = _extract_blame(rounds, FailureCategory.SYNTAX)
        assert persona == "sapper"
        assert "syntax" in reason.lower()

    def test_import_blames_sapper(self):
        rounds = self._make_rounds(scores=[0.1])
        persona, reason = _extract_blame(rounds, FailureCategory.IMPORT)
        assert persona == "sapper"
        assert "import" in reason.lower()

    def test_decreasing_scores_blames_auditor(self):
        rounds = self._make_rounds(scores=[0.8, 0.6, 0.4])
        persona, reason = _extract_blame(rounds, FailureCategory.LOGIC)
        assert persona == "auditor"
        assert "degraded" in reason.lower()

    def test_unchanged_sapper_blames_architect(self):
        # Sapper outputs nearly identical content = stuck = unclear task
        rounds = self._make_rounds(
            scores=[0.5, 0.5],
            sapper_outputs=[
                "the quick brown fox jumps over the lazy dog repeatedly",
                "the quick brown fox jumps over the lazy dog repeatedly",
            ],
        )
        persona, reason = _extract_blame(rounds, FailureCategory.LOGIC)
        assert persona == "architect"
        assert "unchanged" in reason.lower()

    def test_default_blames_sapper(self):
        rounds = self._make_rounds(scores=[0.3, 0.5])  # Scores improving = not auditor
        persona, reason = _extract_blame(rounds, FailureCategory.LOGIC)
        assert persona == "sapper"


# ---------------------------------------------------------------------------
# TrajectoryAnalyser.cluster_failures
# ---------------------------------------------------------------------------


class TestClusterFailures:
    def test_clusters_by_category(self):
        analyser = TrajectoryAnalyser.__new__(TrajectoryAnalyser)

        trajectories = [
            TrajectoryRecord(
                mission_id="m1",
                target="t1",
                target_type="python-app",
                mode="debate",
                verdict="FAIL",
                final_score=0.3,
                rounds_taken=5,
                runtime_seconds=60,
                failure_category=FailureCategory.IMPORT,
                blame_persona="sapper",
                blame_reason="ModuleNotFoundError",
                auditor_traces=["No module named flask"],
            ),
            TrajectoryRecord(
                mission_id="m2",
                target="t2",
                target_type="python-app",
                mode="debate",
                verdict="FAIL",
                final_score=0.2,
                rounds_taken=5,
                runtime_seconds=60,
                failure_category=FailureCategory.IMPORT,
                blame_persona="sapper",
                blame_reason="ImportError",
                auditor_traces=["ImportError: cannot import name"],
            ),
            TrajectoryRecord(
                mission_id="m3",
                target="t3",
                target_type="python-app",
                mode="debate",
                verdict="FAIL",
                final_score=0.4,
                rounds_taken=3,
                runtime_seconds=30,
                failure_category=FailureCategory.SYNTAX,
                blame_persona="sapper",
                blame_reason="SyntaxError",
                auditor_traces=["SyntaxError in line 42"],
            ),
            TrajectoryRecord(
                mission_id="m4",
                target="t4",
                target_type="python-app",
                mode="debate",
                verdict="PASS",
                final_score=0.9,
                rounds_taken=2,
                runtime_seconds=20,
            ),
        ]

        clusters = analyser.cluster_failures(trajectories)
        assert len(clusters) == 2
        # Import cluster is dominant (2 failures)
        assert clusters[0].category == FailureCategory.IMPORT
        assert clusters[0].count == 2
        assert clusters[1].category == FailureCategory.SYNTAX
        assert clusters[1].count == 1

    def test_no_failures_returns_empty(self):
        analyser = TrajectoryAnalyser.__new__(TrajectoryAnalyser)
        trajectories = [
            TrajectoryRecord(
                mission_id="m1",
                target="t1",
                target_type="python-app",
                mode="debate",
                verdict="PASS",
                final_score=0.9,
                rounds_taken=2,
                runtime_seconds=20,
            ),
        ]
        clusters = analyser.cluster_failures(trajectories)
        assert len(clusters) == 0


# ---------------------------------------------------------------------------
# TrajectoryAnalyser.get_failure_summary
# ---------------------------------------------------------------------------


class TestGetFailureSummary:
    def test_summary_format(self):
        analyser = TrajectoryAnalyser.__new__(TrajectoryAnalyser)

        trajectories = [
            TrajectoryRecord(
                mission_id="m1",
                target="t1",
                target_type="python-app",
                mode="debate",
                verdict="FAIL",
                final_score=0.3,
                rounds_taken=5,
                runtime_seconds=60,
                failure_category=FailureCategory.IMPORT,
                blame_persona="sapper",
                blame_reason="ModuleNotFoundError: flask",
                auditor_traces=["No module named 'flask'"],
            ),
        ]

        summary = analyser.get_failure_summary(trajectories=trajectories)
        assert "1 missions analysed" in summary
        assert "import" in summary.lower()
        assert "sapper" in summary

    def test_empty_trajectories(self):
        analyser = TrajectoryAnalyser.__new__(TrajectoryAnalyser)
        summary = analyser.get_failure_summary(trajectories=[])
        assert "No recent failures" in summary


# ---------------------------------------------------------------------------
# FailureCategory enum
# ---------------------------------------------------------------------------


class TestFailureCategory:
    def test_values(self):
        assert FailureCategory.SYNTAX.value == "syntax"
        assert FailureCategory.IMPORT.value == "import"
        assert FailureCategory.UNKNOWN.value == "unknown"

    def test_string_enum(self):
        assert isinstance(FailureCategory.SYNTAX, str)
        assert FailureCategory.SYNTAX == "syntax"
