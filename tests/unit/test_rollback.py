"""Unit tests for war-room-gh200/self_improve/rollback.py."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from self_improve.rollback import RollbackDecision, RollbackMonitor


def _make_version(
    version=1,
    production_pass_rate=0.8,
    staging_pass_rate=0.85,
    production_missions=10,
    status="active",
):
    """Create a mock PromptVersion."""
    v = MagicMock()
    v.version = version
    v.production_pass_rate = production_pass_rate
    v.staging_pass_rate = staging_pass_rate
    v.production_missions = production_missions
    v.status = status
    return v


# ---------------------------------------------------------------------------
# RollbackDecision
# ---------------------------------------------------------------------------


class TestRollbackDecision:
    def test_construction(self):
        d = RollbackDecision(
            should_rollback=True,
            reason="PASS rate too low",
            persona="sapper",
            current_version=3,
            production_pass_rate=0.2,
            staging_pass_rate=0.8,
            production_missions=10,
        )
        assert d.should_rollback
        assert d.persona == "sapper"


# ---------------------------------------------------------------------------
# RollbackMonitor.evaluate
# ---------------------------------------------------------------------------


class TestEvaluate:
    @pytest.fixture
    def mock_store(self):
        return MagicMock()

    def test_no_active_version(self, mock_store):
        mock_store.get_active.return_value = None
        monitor = RollbackMonitor(store=mock_store)
        decision = monitor.evaluate("sapper")
        assert not decision.should_rollback
        assert "No active version" in decision.reason

    def test_insufficient_missions(self, mock_store):
        mock_store.get_active.return_value = _make_version(
            production_missions=2
        )
        monitor = RollbackMonitor(store=mock_store, min_production_missions=5)
        decision = monitor.evaluate("sapper")
        assert not decision.should_rollback
        assert "Insufficient data" in decision.reason

    def test_absolute_floor_triggers_rollback(self, mock_store):
        mock_store.get_active.return_value = _make_version(
            production_pass_rate=0.20,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=mock_store)
        decision = monitor.evaluate("sapper")
        assert decision.should_rollback
        assert "absolute minimum" in decision.reason

    def test_degradation_triggers_rollback(self, mock_store):
        mock_store.get_active.return_value = _make_version(
            production_pass_rate=0.60,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=mock_store, max_degradation=0.15)
        decision = monitor.evaluate("sapper")
        assert decision.should_rollback
        assert "degraded" in decision.reason

    def test_acceptable_performance_no_rollback(self, mock_store):
        mock_store.get_active.return_value = _make_version(
            production_pass_rate=0.80,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=mock_store)
        decision = monitor.evaluate("sapper")
        assert not decision.should_rollback
        assert "acceptable" in decision.reason

    def test_slight_drop_no_rollback(self, mock_store):
        mock_store.get_active.return_value = _make_version(
            production_pass_rate=0.75,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=mock_store, max_degradation=0.15)
        decision = monitor.evaluate("sapper")
        assert not decision.should_rollback  # 10% drop < 15% threshold

    def test_null_production_rate_triggers_floor(self, mock_store):
        mock_store.get_active.return_value = _make_version(
            production_pass_rate=None,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=mock_store)
        decision = monitor.evaluate("sapper")
        assert decision.should_rollback  # 0.0 < 0.30 absolute min


# ---------------------------------------------------------------------------
# RollbackMonitor.execute_rollback
# ---------------------------------------------------------------------------


class TestExecuteRollback:
    @pytest.fixture
    def mock_store(self):
        store = MagicMock()
        store.get_active.return_value = _make_version(
            version=5,
            production_pass_rate=0.20,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        prev = _make_version(version=4)
        store.rollback.return_value = prev
        return store

    def test_executes_rollback(self, mock_store):
        monitor = RollbackMonitor(store=mock_store)
        version = monitor.execute_rollback("sapper")
        assert version == 4
        mock_store.reject.assert_called_once()
        mock_store.rollback.assert_called_once_with("sapper")

    def test_no_rollback_when_healthy(self):
        store = MagicMock()
        store.get_active.return_value = _make_version(
            production_pass_rate=0.85,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=store)
        version = monitor.execute_rollback("sapper")
        assert version is None
        store.reject.assert_not_called()

    def test_no_previous_version(self):
        store = MagicMock()
        store.get_active.return_value = _make_version(
            version=1,
            production_pass_rate=0.10,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        store.rollback.return_value = None
        monitor = RollbackMonitor(store=store)
        version = monitor.execute_rollback("sapper")
        assert version is None


# ---------------------------------------------------------------------------
# RollbackMonitor.check_all_personas
# ---------------------------------------------------------------------------


class TestCheckAllPersonas:
    def test_checks_three_personas(self):
        store = MagicMock()
        store.get_active.return_value = _make_version(
            production_pass_rate=0.85,
            staging_pass_rate=0.85,
            production_missions=10,
        )
        monitor = RollbackMonitor(store=store)
        decisions = monitor.check_all_personas()
        assert len(decisions) == 3

    def test_custom_personas(self):
        store = MagicMock()
        store.get_active.return_value = None
        monitor = RollbackMonitor(store=store)
        decisions = monitor.check_all_personas(personas=["sapper"])
        assert len(decisions) == 1
        assert decisions[0].persona == "sapper"
