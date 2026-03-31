"""Tests for dynamic model pool router."""

from __future__ import annotations

import time

import pytest

from formations.model_pool import ModelInfo, ModelPool, _ROLE_AFFINITY


# ---------------------------------------------------------------------------
# Pool construction
# ---------------------------------------------------------------------------

@pytest.fixture
def heavy_hitter_pool():
    """Formation E pool: 6 models."""
    return ModelPool(models={
        8000: ModelInfo(name="architect", port=8000, size_b=14, family="phi"),
        8001: ModelInfo(name="sapper", port=8001, size_b=32, family="coder"),
        8002: ModelInfo(name="auditor", port=8002, size_b=7, family="r1"),
        8010: ModelInfo(name="sapper_2", port=8010, size_b=14, family="coder"),
        8011: ModelInfo(name="auditor_2", port=8011, size_b=7, family="r1"),
        8050: ModelInfo(name="command", port=8050, size_b=7, family="general"),
    })


class TestPoolConstruction:
    def test_pool_size(self, heavy_hitter_pool):
        assert len(heavy_hitter_pool) == 6

    def test_from_persona_ports(self):
        pool = ModelPool.from_persona_ports(
            persona_ports={"sapper": 8001, "auditor": 8002},
            port_model_names={8001: "sapper", 8002: "auditor"},
            model_sizes={"sapper": 32, "auditor": 7},
        )
        assert len(pool) == 2

    def test_all_ports(self, heavy_hitter_pool):
        ports = heavy_hitter_pool.all_ports()
        assert 8001 in ports
        assert 8002 in ports
        assert len(ports) == 6


# ---------------------------------------------------------------------------
# Role affinity routing
# ---------------------------------------------------------------------------

class TestRoleAffinity:
    def test_sapper_prefers_coder(self, heavy_hitter_pool):
        """Sapper role should route to a Coder-family model."""
        port, name = heavy_hitter_pool.route("sapper")
        assert port == 8001  # 32B Coder is best for code gen
        assert name == "sapper"

    def test_auditor_prefers_r1(self, heavy_hitter_pool):
        """Auditor role should route to an R1-family model."""
        port, name = heavy_hitter_pool.route("auditor")
        # R1 7B on 8002 or 8011 — should pick bigger ctx / first match
        assert port in (8002, 8011)

    def test_architect_prefers_phi(self, heavy_hitter_pool):
        """Architect role should route to Phi-family model."""
        port, name = heavy_hitter_pool.route("architect")
        assert port == 8000  # Phi-4 14B

    def test_reviewer_prefers_r1_or_phi(self, heavy_hitter_pool):
        """Reviewer role should prefer R1 or Phi models."""
        port, _ = heavy_hitter_pool.route("reviewer")
        assert port in (8002, 8011, 8000)  # R1 or Phi

    def test_worker_uses_any_available(self, heavy_hitter_pool):
        """Worker role prefers 'general' family first, then largest."""
        port, _ = heavy_hitter_pool.route("worker")
        # Worker affinity: general > coder > r1 > phi. Only "general" is command (8050).
        assert port == 8050

    def test_min_size_filter(self, heavy_hitter_pool):
        """min_size should filter out small models."""
        port, _ = heavy_hitter_pool.route("worker", min_size=14)
        assert port in (8000, 8001, 8010)  # Only 14B+ models

    def test_min_size_too_large_raises(self, heavy_hitter_pool):
        """min_size larger than all models should raise."""
        with pytest.raises(ValueError, match="No models"):
            heavy_hitter_pool.route("worker", min_size=70)


# ---------------------------------------------------------------------------
# Bigger model preferred within same affinity
# ---------------------------------------------------------------------------

class TestSizePreference:
    def test_sapper_picks_32b_over_14b(self, heavy_hitter_pool):
        """When two Coder models available, pick the 32B."""
        port, _ = heavy_hitter_pool.route("sapper")
        assert port == 8001  # 32B, not 8010 (14B)

    def test_sapper_2_also_gets_32b(self, heavy_hitter_pool):
        """sapper_2 role also prefers the biggest Coder model."""
        port, _ = heavy_hitter_pool.route("sapper_2")
        assert port == 8001  # Same — pool doesn't reserve models


# ---------------------------------------------------------------------------
# Busy tracking
# ---------------------------------------------------------------------------

class TestBusyTracking:
    def test_mark_busy_and_free(self, heavy_hitter_pool):
        heavy_hitter_pool.mark_busy(8001, estimated_duration=10.0)
        stats = heavy_hitter_pool.stats()
        assert stats["models"]["sapper"]["busy"] is True

        heavy_hitter_pool.mark_free(8001)
        stats = heavy_hitter_pool.stats()
        assert stats["models"]["sapper"]["busy"] is False

    def test_busy_model_deprioritized(self, heavy_hitter_pool):
        """When 32B Coder is busy, sapper should route to 14B Coder."""
        heavy_hitter_pool.mark_busy(8001, estimated_duration=10.0)
        port, _ = heavy_hitter_pool.route("sapper")
        # Affinity (coder) still wins over busyness, but busy_score breaks the tie
        # Both 8001 and 8010 are "coder", so 8010 (idle) wins over 8001 (busy)
        assert port == 8010
        heavy_hitter_pool.mark_free(8001)

    def test_all_busy_still_routes(self, heavy_hitter_pool):
        """Even when all models are busy, routing still works (picks least busy)."""
        for port in heavy_hitter_pool.all_ports():
            heavy_hitter_pool.mark_busy(port, estimated_duration=5.0)
        # Should still return something (least busy)
        port, _ = heavy_hitter_pool.route("sapper")
        assert port in heavy_hitter_pool.all_ports()
        # Cleanup
        for p in heavy_hitter_pool.all_ports():
            heavy_hitter_pool.mark_free(p)


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------

class TestPoolStats:
    def test_stats_structure(self, heavy_hitter_pool):
        stats = heavy_hitter_pool.stats()
        assert stats["total_models"] == 6
        assert stats["busy"] == 0
        assert stats["idle"] == 6

    def test_call_counting(self, heavy_hitter_pool):
        heavy_hitter_pool.route("sapper")
        heavy_hitter_pool.route("sapper")
        heavy_hitter_pool.route("auditor")
        stats = heavy_hitter_pool.stats()
        assert stats["total_calls"] == 3


# ---------------------------------------------------------------------------
# Role affinity coverage
# ---------------------------------------------------------------------------

class TestRoleAffinityCoverage:
    def test_all_standard_roles_have_affinity(self):
        """Every role used in Formation D/E should have an affinity entry."""
        expected_roles = {
            "sapper", "sapper_2", "auditor", "auditor_2",
            "architect", "command", "researcher", "worker", "reasoner", "executor",
        }
        for role in expected_roles:
            assert role in _ROLE_AFFINITY, f"Missing affinity for role: {role}"

    def test_every_affinity_has_valid_families(self):
        """Every affinity list should contain valid family names."""
        valid_families = {"coder", "r1", "phi", "general"}
        for role, families in _ROLE_AFFINITY.items():
            for f in families:
                assert f in valid_families, f"Invalid family '{f}' in role '{role}'"
