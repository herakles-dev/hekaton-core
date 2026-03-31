"""Unit tests for war-room-gh200/self_improve/store.py.

Tests the PromptStore API using mocked psycopg2 connections.
No live PostgreSQL required.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

_mock_psycopg2 = MagicMock()
_mock_psycopg2.extras.RealDictCursor = MagicMock()

with patch.dict(
    "sys.modules",
    {"psycopg2": _mock_psycopg2, "psycopg2.extras": _mock_psycopg2.extras},
):
    from self_improve.store import PromptStore, PromptVersion, _hash_prompt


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
    """Create a PromptStore with mocked connection."""
    conn, cursor = mock_conn
    s = PromptStore.__new__(PromptStore)
    s.database_url = "postgresql://test@localhost/test"
    s._conn = conn
    return s, cursor


# ---------------------------------------------------------------------------
# _hash_prompt
# ---------------------------------------------------------------------------


class TestHashPrompt:
    def test_deterministic(self):
        h1 = _hash_prompt("test prompt")
        h2 = _hash_prompt("test prompt")
        assert h1 == h2

    def test_different_inputs(self):
        h1 = _hash_prompt("prompt A")
        h2 = _hash_prompt("prompt B")
        assert h1 != h2

    def test_length(self):
        h = _hash_prompt("any text")
        assert len(h) == 64  # SHA-256 hex digest


# ---------------------------------------------------------------------------
# PromptStore.ensure_schema
# ---------------------------------------------------------------------------


class TestEnsureSchema:
    def test_executes_ddl(self, store):
        s, cursor = store
        s.ensure_schema()
        assert cursor.execute.call_count == 2  # DDL + ALTER


# ---------------------------------------------------------------------------
# PromptStore.save_version
# ---------------------------------------------------------------------------


class TestSaveVersion:
    def test_save_new_version(self, store):
        s, cursor = store
        now = datetime.now(timezone.utc)

        # First query: check duplicate → None
        cursor.fetchone.side_effect = [
            None,  # No duplicate
            {"coalesce": 1},  # Next version = 1
            {  # RETURNING row
                "id": 1,
                "persona": "sapper",
                "version": 1,
                "prompt_text": "You are the Sapper.",
                "prompt_hash": _hash_prompt("You are the Sapper."),
                "parent_version": None,
                "mutation_strategy": "targeted_fix",
                "mutation_reason": "Fix imports",
                "created_at": now,
                "promoted_at": None,
                "retired_at": None,
                "staging_pass_rate": 0.8,
                "staging_missions": 5,
                "production_pass_rate": None,
                "production_missions": 0,
                "status": "staging",
            },
        ]

        version = s.save_version(
            persona="sapper",
            prompt_text="You are the Sapper.",
            mutation_strategy="targeted_fix",
            mutation_reason="Fix imports",
            staging_pass_rate=0.8,
            staging_missions=5,
        )

        assert version.persona == "sapper"
        assert version.version == 1
        assert version.status == "staging"
        assert version.staging_pass_rate == 0.8

    def test_skip_duplicate(self, store):
        s, cursor = store
        now = datetime.now(timezone.utc)

        # First query: check duplicate → found
        existing = {
            "id": 42,
            "persona": "sapper",
            "version": 3,
            "prompt_text": "existing",
            "prompt_hash": _hash_prompt("existing"),
            "parent_version": 2,
            "mutation_strategy": None,
            "mutation_reason": None,
            "created_at": now,
            "promoted_at": None,
            "retired_at": None,
            "staging_pass_rate": None,
            "staging_missions": 0,
            "production_pass_rate": None,
            "production_missions": 0,
            "status": "staging",
        }
        cursor.fetchone.side_effect = [
            {"id": 42},  # Duplicate found
            existing,  # Full row
        ]

        version = s.save_version(persona="sapper", prompt_text="existing")
        assert version.id == 42


# ---------------------------------------------------------------------------
# PromptStore.promote / rollback
# ---------------------------------------------------------------------------


class TestPromoteRollback:
    def test_promote(self, store):
        s, cursor = store
        cursor.rowcount = 1  # Update found the row

        s.promote(persona="sapper", version=2)
        # Two executes: retire old + promote new
        assert cursor.execute.call_count == 2

    def test_promote_nonexistent_raises(self, store):
        s, cursor = store
        cursor.rowcount = 0  # No row found

        with pytest.raises(ValueError, match="No prompt version"):
            s.promote(persona="sapper", version=999)

    def test_rollback_returns_previous(self, store):
        s, cursor = store
        now = datetime.now(timezone.utc)

        prev = {
            "id": 1,
            "persona": "sapper",
            "version": 1,
            "prompt_text": "v1 text",
            "prompt_hash": "abc123",
            "parent_version": None,
            "mutation_strategy": None,
            "mutation_reason": None,
            "created_at": now,
            "promoted_at": now,
            "retired_at": now,
            "staging_pass_rate": 0.7,
            "staging_missions": 5,
            "production_pass_rate": 0.65,
            "production_missions": 10,
            "status": "retired",
        }

        cursor.fetchone.side_effect = [
            {"version": 2},  # Retired current
            prev,  # Found previous
            {**prev, "status": "active", "retired_at": None},  # Re-activated
        ]

        result = s.rollback("sapper")
        assert result is not None
        assert result.version == 1
        assert result.status == "active"

    def test_rollback_no_previous(self, store):
        s, cursor = store
        cursor.fetchone.side_effect = [
            {"version": 1},  # Retired current
            None,  # No previous found
        ]

        result = s.rollback("sapper")
        assert result is None


# ---------------------------------------------------------------------------
# PromptStore.get_active / get_lineage
# ---------------------------------------------------------------------------


class TestGetters:
    def test_get_active_found(self, store):
        s, cursor = store
        now = datetime.now(timezone.utc)
        cursor.fetchone.return_value = {
            "id": 5,
            "persona": "architect",
            "version": 3,
            "prompt_text": "active prompt",
            "prompt_hash": "hash123",
            "parent_version": 2,
            "mutation_strategy": "generalize",
            "mutation_reason": None,
            "created_at": now,
            "promoted_at": now,
            "retired_at": None,
            "staging_pass_rate": 0.9,
            "staging_missions": 5,
            "production_pass_rate": 0.85,
            "production_missions": 20,
            "status": "active",
        }

        result = s.get_active("architect")
        assert result is not None
        assert result.status == "active"
        assert result.version == 3

    def test_get_active_none(self, store):
        s, cursor = store
        cursor.fetchone.return_value = None

        result = s.get_active("scribe")
        assert result is None

    def test_get_lineage(self, store):
        s, cursor = store
        now = datetime.now(timezone.utc)
        cursor.fetchall.return_value = [
            {
                "id": i,
                "persona": "sapper",
                "version": i,
                "prompt_text": f"v{i}",
                "prompt_hash": f"hash{i}",
                "parent_version": i - 1 if i > 1 else None,
                "mutation_strategy": None,
                "mutation_reason": None,
                "created_at": now,
                "promoted_at": None,
                "retired_at": None,
                "staging_pass_rate": None,
                "staging_missions": 0,
                "production_pass_rate": None,
                "production_missions": 0,
                "status": "staging",
            }
            for i in range(3, 0, -1)
        ]

        lineage = s.get_lineage("sapper", limit=3)
        assert len(lineage) == 3
        assert lineage[0].version == 3  # Newest first


# ---------------------------------------------------------------------------
# PromptStore.reject
# ---------------------------------------------------------------------------


class TestReject:
    def test_reject_marks_status(self, store):
        s, cursor = store
        s.reject("sapper", version=5, reason="Mode collapse detected")
        cursor.execute.assert_called_once()
        call_args = cursor.execute.call_args
        assert "REJECTED" in call_args[0][0]


# ---------------------------------------------------------------------------
# PromptVersion dataclass
# ---------------------------------------------------------------------------


class TestPromptVersion:
    def test_construction(self):
        now = datetime.now(timezone.utc)
        pv = PromptVersion(
            id=1,
            persona="sapper",
            version=1,
            prompt_text="text",
            prompt_hash="hash",
            parent_version=None,
            mutation_strategy=None,
            mutation_reason=None,
            created_at=now,
            promoted_at=None,
            retired_at=None,
            staging_pass_rate=None,
            staging_missions=0,
            production_pass_rate=None,
            production_missions=0,
            status="staging",
        )
        assert pv.persona == "sapper"
        assert pv.status == "staging"
