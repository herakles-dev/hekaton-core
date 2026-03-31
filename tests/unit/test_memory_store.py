"""Unit tests for war-room-gh200/memory/store.py.

Tests the MemoryStore API using mocked psycopg2 connections.
No live PostgreSQL required.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch, call

import pytest

# We need to mock psycopg2 before importing the module under test
# because store.py imports psycopg2 at module level.
_mock_psycopg2 = MagicMock()
_mock_psycopg2.extras.Json = lambda x: json.dumps(x)

with patch.dict("sys.modules", {"psycopg2": _mock_psycopg2, "psycopg2.extras": _mock_psycopg2.extras}):
    from memory.store import MemoryStore, _vec_literal


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_conn():
    """Create a mock database connection."""
    conn = MagicMock()
    conn.closed = False
    conn.autocommit = True
    cursor = MagicMock()
    conn.cursor.return_value.__enter__ = MagicMock(return_value=cursor)
    conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    return conn, cursor


@pytest.fixture
def store(mock_conn):
    """Create a MemoryStore with mocked connection."""
    conn, cursor = mock_conn
    s = MemoryStore.__new__(MemoryStore)
    s.database_url = "postgresql://test@localhost/test"
    s._conn = conn
    return s, cursor


def _fake_embedding(dim: int = 384, seed: float = 0.1) -> list[float]:
    """Generate a deterministic fake embedding."""
    return [seed + i * 0.001 for i in range(dim)]


# ---------------------------------------------------------------------------
# _vec_literal
# ---------------------------------------------------------------------------

class TestVecLiteral:
    def test_basic_conversion(self):
        vec = [0.1, 0.2, 0.3]
        result = _vec_literal(vec)
        assert result.startswith("[")
        assert result.endswith("]")
        parts = result[1:-1].split(",")
        assert len(parts) == 3

    def test_384_dim(self):
        vec = _fake_embedding()
        result = _vec_literal(vec)
        parts = result[1:-1].split(",")
        assert len(parts) == 384

    def test_precision(self):
        vec = [0.123456789]
        result = _vec_literal(vec)
        assert "0.12345679" in result  # 8 decimal places


# ---------------------------------------------------------------------------
# Tier 1: Episodic
# ---------------------------------------------------------------------------

class TestEpisodicMemory:
    def test_write_episode(self, store):
        s, cursor = store
        cursor.fetchone.return_value = (42,)

        eid = s.write_episode(
            mission_id="test-mission-001",
            target_name="flask-api",
            target_type="python-app",
            mission_pass=True,
            final_score=0.95,
            debate_round_count=2,
            transcript_summary="Built Flask REST API with tests.",
            key_findings=["pytest passing", "proper error handling"],
            lessons_learned="Use pytest fixtures",
            embedding=_fake_embedding(),
        )

        assert eid == 42
        cursor.execute.assert_called_once()
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO memory_episodes" in sql
        assert "ON CONFLICT DO NOTHING" in sql

    def test_write_episode_duplicate(self, store):
        s, cursor = store
        cursor.fetchone.return_value = None  # ON CONFLICT returns nothing

        eid = s.write_episode(
            mission_id="dup-mission",
            target_name="test",
            target_type="python-app",
            mission_pass=False,
            final_score=0.3,
            debate_round_count=5,
            transcript_summary="Failed attempt.",
            key_findings=[],
            lessons_learned=None,
            embedding=_fake_embedding(),
        )

        assert eid == -1

    def test_search_episodes_with_target_type(self, store):
        s, cursor = store
        cursor.description = [
            ("id",), ("mission_id",), ("target_name",), ("target_type",),
            ("mission_pass",), ("final_score",), ("debate_round_count",),
            ("transcript_summary",), ("key_findings",), ("lessons_learned",),
            ("similarity",),
        ]
        cursor.fetchall.return_value = [
            (1, "m-001", "flask", "python-app", True, 0.95, 2,
             "Built Flask API", ["tests pass"], "Use fixtures", 0.92),
        ]

        results = s.search_episodes(
            query_embedding=_fake_embedding(),
            target_type="python-app",
            limit=5,
            min_similarity=0.5,
        )

        assert len(results) == 1
        assert results[0]["similarity"] == 0.92
        assert results[0]["target_type"] == "python-app"
        sql = cursor.execute.call_args[0][0]
        assert "target_type = %s" in sql

    def test_search_episodes_no_filter(self, store):
        s, cursor = store
        cursor.description = [
            ("id",), ("mission_id",), ("target_name",), ("target_type",),
            ("mission_pass",), ("final_score",), ("debate_round_count",),
            ("transcript_summary",), ("key_findings",), ("lessons_learned",),
            ("similarity",),
        ]
        cursor.fetchall.return_value = []

        results = s.search_episodes(
            query_embedding=_fake_embedding(),
            limit=3,
        )

        assert results == []
        sql = cursor.execute.call_args[0][0]
        # WHERE clause should not filter by target_type (column is still in SELECT)
        assert "WHERE" not in sql or "target_type = %s" not in sql

    def test_count_episodes(self, store):
        s, cursor = store
        cursor.fetchone.return_value = (15,)

        count = s.count_episodes(target_type="python-app")
        assert count == 15

    def test_count_episodes_all(self, store):
        s, cursor = store
        cursor.fetchone.return_value = (50,)

        count = s.count_episodes()
        assert count == 50

    def test_get_all_episodes(self, store):
        s, cursor = store
        cursor.description = [
            ("id",), ("mission_id",), ("target_name",), ("target_type",),
            ("mission_pass",), ("final_score",), ("debate_round_count",),
            ("transcript_summary",), ("key_findings",), ("lessons_learned",),
        ]
        cursor.fetchall.return_value = [
            (1, "m-001", "flask", "python-app", True, 0.95, 2,
             "Built Flask API", ["tests pass"], "Use fixtures"),
        ]

        results = s.get_all_episodes(target_type="python-app")
        assert len(results) == 1
        assert results[0]["mission_id"] == "m-001"


# ---------------------------------------------------------------------------
# Tier 2: Semantic
# ---------------------------------------------------------------------------

class TestSemanticMemory:
    def test_write_semantic_pattern(self, store):
        s, cursor = store
        cursor.fetchone.return_value = (7,)

        pid = s.write_semantic_pattern(
            label="Python Flask: standard REST pattern",
            description="Most Python Flask missions pass when using pytest fixtures.",
            applicable_target_types=["python-app"],
            source_episode_ids=[1, 2, 3, 4, 5],
            embedding=_fake_embedding(seed=0.5),
        )

        assert pid == 7
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO memory_semantic_patterns" in sql

    def test_search_semantic_with_type(self, store):
        s, cursor = store
        cursor.description = [
            ("id",), ("label",), ("description",), ("applicable_target_types",),
            ("source_episode_count",), ("usage_count",), ("effectiveness_score",),
            ("similarity",),
        ]
        cursor.fetchall.return_value = [
            (7, "Flask pattern", "REST pattern", '["python-app"]',
             5, 3, 0.85, 0.91),
        ]

        results = s.search_semantic(
            query_embedding=_fake_embedding(),
            target_type="python-app",
        )

        assert len(results) == 1
        assert results[0]["effectiveness_score"] == 0.85
        sql = cursor.execute.call_args[0][0]
        assert "applicable_target_types @>" in sql

    def test_update_pattern_usage(self, store):
        s, cursor = store
        s.update_pattern_usage([7, 8])
        sql = cursor.execute.call_args[0][0]
        assert "usage_count = usage_count + 1" in sql
        assert "ANY(%s)" in sql

    def test_update_pattern_usage_empty(self, store):
        s, cursor = store
        s.update_pattern_usage([])
        cursor.execute.assert_not_called()


# ---------------------------------------------------------------------------
# Tier 3: Procedural
# ---------------------------------------------------------------------------

class TestProceduralMemory:
    def test_write_playbook(self, store):
        s, cursor = store
        cursor.fetchone.return_value = (10,)

        pid = s.write_playbook(
            name="sapper-python-flask",
            category="sapper-prompt",
            applicable_target_types=["python-app"],
            template_body="Build a Flask app with {target_name}",
            required_params={"target_name": "string"},
        )

        assert pid == 10
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO memory_procedural_playbooks" in sql

    def test_get_playbooks_filtered(self, store):
        s, cursor = store
        cursor.description = [
            ("id",), ("name",), ("category",), ("applicable_target_types",),
            ("template_body",), ("required_params",), ("version",),
            ("missions_used",), ("pass_rate",), ("avg_rounds_to_pass",), ("source",),
        ]
        cursor.fetchall.return_value = [
            (10, "sapper-python-flask", "sapper-prompt", '["python-app"]',
             "Build a Flask app", '{"target_name": "string"}', "1.0.0",
             5, 0.80, 1.5, "initial-seed"),
        ]

        results = s.get_playbooks(category="sapper-prompt", target_type="python-app")
        assert len(results) == 1
        sql = cursor.execute.call_args[0][0]
        assert "category = %s" in sql
        assert "applicable_target_types @>" in sql


# ---------------------------------------------------------------------------
# Tier 5: Knowledge
# ---------------------------------------------------------------------------

class TestKnowledgeMemory:
    def test_write_knowledge_fact(self, store):
        s, cursor = store
        cursor.fetchone.return_value = (20,)

        fid = s.write_knowledge_fact(
            category="calibration-prior",
            fact_key="python-flask-pass-rate",
            fact_body={"pass_rate": 1.0, "avg_rounds": 1.5},
            target_type="python-app",
            confidence=0.95,
        )

        assert fid == 20
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO memory_knowledge_facts" in sql
        assert "ON CONFLICT ON CONSTRAINT uq_knowledge_fact" in sql
        assert "GREATEST" in sql  # confidence escalation

    def test_get_knowledge_facts_filtered(self, store):
        s, cursor = store
        cursor.description = [
            ("id",), ("target_type",), ("source_mission_id",), ("category",),
            ("fact_key",), ("fact_body",), ("confidence",), ("observation_count",),
            ("last_observed_at",),
        ]
        cursor.fetchall.return_value = [
            (20, "python-app", None, "calibration-prior",
             "python-flask-pass-rate", '{"pass_rate": 1.0}', 0.95, 3, None),
        ]

        results = s.get_knowledge_facts(
            target_type="python-app",
            category="calibration-prior",
        )

        assert len(results) == 1
        assert results[0]["fact_key"] == "python-flask-pass-rate"
        sql = cursor.execute.call_args[0][0]
        assert "target_type = %s OR target_type IS NULL" in sql
        assert "category = %s" in sql


# ---------------------------------------------------------------------------
# Stats & cleanup
# ---------------------------------------------------------------------------

class TestStoreUtils:
    def test_tier_stats(self, store):
        s, cursor = store
        cursor.fetchone.side_effect = [(50,), (30,), (5,), (3,), (10,)]

        stats = s.tier_stats()
        assert stats["episodes"] == 50
        assert stats["episodes_pass"] == 30
        assert stats["semantic_patterns"] == 5
        assert stats["playbooks"] == 3
        assert stats["knowledge_facts"] == 10

    def test_close(self, store):
        s, cursor = store
        conn_ref = s._conn  # save ref before close sets it to None
        s.close()
        conn_ref.close.assert_called_once()
        assert s._conn is None
