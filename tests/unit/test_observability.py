"""Unit tests for observability modules (Sprint 22)."""

from __future__ import annotations

import json
import logging
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest

from monitoring.structured_log import (
    JSONFormatter,
    clear_mission_context,
    configure_logging,
    get_mission_context,
    set_mission_context,
)
from monitoring.health import get_health, _check_port


# ---------------------------------------------------------------------------
# Structured Logging
# ---------------------------------------------------------------------------


class TestMissionContext:
    def teardown_method(self):
        clear_mission_context()

    def test_set_and_get(self):
        set_mission_context(mission_id="abc-123", persona="sapper")
        ctx = get_mission_context()
        assert ctx["mission_id"] == "abc-123"
        assert ctx["persona"] == "sapper"

    def test_clear(self):
        set_mission_context(mission_id="abc-123")
        clear_mission_context()
        assert get_mission_context() == {}

    def test_partial_update(self):
        set_mission_context(mission_id="m1", persona="sapper")
        set_mission_context(round_number=3)
        ctx = get_mission_context()
        assert ctx["mission_id"] == "m1"
        assert ctx["round_number"] == 3


class TestJSONFormatter:
    def test_basic_format(self):
        formatter = JSONFormatter()
        record = logging.LogRecord(
            name="test.module",
            level=logging.INFO,
            pathname="test.py",
            lineno=42,
            msg="Test message",
            args=None,
            exc_info=None,
        )
        result = json.loads(formatter.format(record))
        assert result["level"] == "INFO"
        assert result["message"] == "Test message"
        assert result["line"] == 42
        assert "ts" in result

    def test_injects_context(self):
        set_mission_context(mission_id="m-001")
        formatter = JSONFormatter()
        record = logging.LogRecord(
            "test", logging.INFO, "test.py", 1, "msg", None, None,
        )
        result = json.loads(formatter.format(record))
        assert result["mission_id"] == "m-001"
        clear_mission_context()

    def test_exception_included(self):
        formatter = JSONFormatter()
        try:
            raise ValueError("boom")
        except ValueError:
            import sys
            record = logging.LogRecord(
                "test", logging.ERROR, "test.py", 1, "failed", None,
                sys.exc_info(),
            )
        result = json.loads(formatter.format(record))
        assert "exception" in result
        assert "ValueError" in result["exception"]


class TestConfigureLogging:
    def test_json_mode(self):
        buf = StringIO()
        configure_logging(stream=buf, json_format=True)
        logger = logging.getLogger("test.configure")
        logger.info("hello")
        output = buf.getvalue()
        parsed = json.loads(output.strip())
        assert parsed["message"] == "hello"
        assert parsed["level"] == "INFO"

    def test_human_mode(self):
        buf = StringIO()
        configure_logging(stream=buf, json_format=False)
        logger = logging.getLogger("test.human")
        logger.info("hello")
        output = buf.getvalue()
        assert "hello" in output
        assert "INFO" in output


# ---------------------------------------------------------------------------
# Health Endpoint
# ---------------------------------------------------------------------------


class TestCheckPort:
    def test_closed_port(self):
        assert _check_port(59999) is False


class TestGetHealth:
    @patch("monitoring.health._check_postgres")
    @patch("monitoring.health._check_vllm")
    @patch("monitoring.health._check_gpu")
    @patch("monitoring.health._check_port")
    def test_all_ok(self, mock_port, mock_gpu, mock_vllm, mock_pg):
        mock_pg.return_value = {"status": "ok", "missions": 5}
        mock_vllm.return_value = {8000: {"status": "ok"}}
        mock_gpu.return_value = {"status": "ok", "memory_used_gb": 45}
        mock_port.return_value = True

        health = get_health()
        assert health["overall"] == "ok"
        assert "timestamp" in health

    @patch("monitoring.health._check_postgres")
    @patch("monitoring.health._check_vllm")
    @patch("monitoring.health._check_gpu")
    @patch("monitoring.health._check_port")
    def test_degraded_on_error(self, mock_port, mock_gpu, mock_vllm, mock_pg):
        mock_pg.return_value = {"status": "error", "error": "connection refused"}
        mock_vllm.return_value = {}
        mock_gpu.return_value = {"status": "ok"}
        mock_port.return_value = False

        health = get_health()
        assert health["overall"] == "degraded"
        assert "postgres" in health["errors"]


# ---------------------------------------------------------------------------
# Audit Log (mock DB)
# ---------------------------------------------------------------------------


class TestAuditLogHashChain:
    def test_hash_deterministic(self):
        from monitoring.audit_log import AuditLog
        audit = AuditLog.__new__(AuditLog)
        audit._last_hash = None
        h1 = audit._compute_hash("test", "m1", {"key": "val"}, "2026-01-01T00:00:00")
        h2 = audit._compute_hash("test", "m1", {"key": "val"}, "2026-01-01T00:00:00")
        assert h1 == h2
        assert len(h1) == 32  # SHA-256

    def test_hash_changes_with_input(self):
        from monitoring.audit_log import AuditLog
        audit = AuditLog.__new__(AuditLog)
        audit._last_hash = None
        h1 = audit._compute_hash("test", "m1", {}, "t1")
        h2 = audit._compute_hash("test", "m2", {}, "t1")
        assert h1 != h2

    def test_hash_chain_depends_on_previous(self):
        from monitoring.audit_log import AuditLog
        audit = AuditLog.__new__(AuditLog)
        audit._last_hash = None
        h1 = audit._compute_hash("test", "m1", {}, "t1")
        audit._last_hash = h1
        h2_chained = audit._compute_hash("test", "m2", {}, "t2")
        audit._last_hash = None
        h2_unchained = audit._compute_hash("test", "m2", {}, "t2")
        assert h2_chained != h2_unchained


# ---------------------------------------------------------------------------
# Cost Tracker Persistence
# ---------------------------------------------------------------------------


class TestCostTrackerPersist:
    def test_persist_empty(self):
        from router.cost_tracker import CostTracker
        tracker = CostTracker()
        assert tracker.persist() == 0

    def test_persist_with_records(self):
        from router.cost_tracker import CostTracker
        tracker = CostTracker()
        tracker.record("sapper", "local", "test-model", 100, 50, "m-001")

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        with patch("psycopg2.connect", return_value=mock_conn):
            count = tracker.persist()

        assert count == 1
        mock_cursor.execute.assert_called_once()
