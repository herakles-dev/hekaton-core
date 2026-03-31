"""Unit tests for secondary topology wiring in config_loader and FormationRunner."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import yaml

from config_loader import (
    FormationConfig,
    FormationDebateConfig,
    FormationPersonaSlot,
    load_formation,
    get_formation,
    clear_config_cache,
)
from formations.topology import parse_topology


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

PRECISION_SWARM_PATH = Path(__file__).parents[2] / "config" / "formations" / "precision-swarm.yaml"


# ---------------------------------------------------------------------------
# FormationConfig — secondary topology fields
# ---------------------------------------------------------------------------


class TestFormationConfigSecondaryFields:
    def test_defaults_are_empty(self):
        """FormationConfig has secondary_topology_str="" and secondary_topology=None by default."""
        fc = FormationConfig(name="test", topology_str="a->b")
        assert fc.secondary_topology_str == ""
        assert fc.secondary_topology is None

    def test_secondary_topology_stored(self):
        """secondary_topology is stored when provided."""
        topo = parse_topology("x->y->x(loop)")
        fc = FormationConfig(
            name="test",
            topology_str="a->b",
            secondary_topology_str="x->y->x(loop)",
            secondary_topology=topo,
        )
        assert fc.secondary_topology is not None
        assert set(fc.secondary_topology.node_names) == {"x", "y"}


# ---------------------------------------------------------------------------
# FormationDebateConfig — consensus fields
# ---------------------------------------------------------------------------


class TestFormationDebateConfigConsensus:
    def test_defaults(self):
        dc = FormationDebateConfig()
        assert dc.consensus_enabled is False
        assert dc.consensus_mode == "majority"
        assert dc.consensus_auditor_count == 1

    def test_consensus_fields_set(self):
        dc = FormationDebateConfig(
            consensus_enabled=True,
            consensus_mode="unanimous",
            consensus_auditor_count=2,
        )
        assert dc.consensus_enabled is True
        assert dc.consensus_mode == "unanimous"
        assert dc.consensus_auditor_count == 2


# ---------------------------------------------------------------------------
# load_formation — precision-swarm parses secondary topology
# ---------------------------------------------------------------------------


class TestPrecisionSwarmSecondaryTopology:
    @pytest.fixture(autouse=True)
    def clear_cache(self):
        clear_config_cache()
        yield
        clear_config_cache()

    def test_loads_secondary_topology_str(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert fm.secondary_topology_str == "sapper_2->auditor_2->sapper_2(loop)"

    def test_secondary_topology_parsed(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert fm.secondary_topology is not None

    def test_secondary_topology_nodes(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert fm.secondary_topology is not None
        node_names = set(fm.secondary_topology.node_names)
        assert "sapper_2" in node_names
        assert "auditor_2" in node_names

    def test_secondary_topology_has_loop(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert fm.secondary_topology is not None
        assert fm.secondary_topology.has_loops

    def test_primary_topology_unchanged(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert fm.topology is not None
        assert fm.topology_str == "architect->researcher->sapper->auditor->sapper(loop)"
        assert "architect" in fm.topology.node_names
        assert "sapper" in fm.topology.node_names

    def test_consensus_config_loaded(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert fm.debate.consensus_enabled is True
        assert fm.debate.consensus_mode == "unanimous"
        assert fm.debate.consensus_auditor_count == 2

    def test_all_persona_slots_present(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        assert "sapper_2" in fm.persona_slots
        assert "auditor_2" in fm.persona_slots

    def test_validates_clean(self):
        fm = load_formation(str(PRECISION_SWARM_PATH))
        errors = fm.validate()
        assert errors == [], f"precision-swarm validation failed: {errors}"


# ---------------------------------------------------------------------------
# FormationConfig.validate — secondary topology node checks
# ---------------------------------------------------------------------------


class TestValidateSecondaryTopology:
    def _make_fc(self, primary_str, secondary_str, slots):
        """Convenience factory for test fixtures."""
        from config_loader import FormationPersonaSlot, FormationConfig
        from formations.topology import parse_topology

        topo = parse_topology(primary_str)
        sec_topo = parse_topology(secondary_str) if secondary_str else None
        return FormationConfig(
            name="test",
            topology_str=primary_str,
            topology=topo,
            secondary_topology_str=secondary_str,
            secondary_topology=sec_topo,
            persona_slots={k: FormationPersonaSlot(role=k) for k in slots},
            min_personas=len(slots),
        )

    def test_valid_secondary_topology_no_errors(self):
        fc = self._make_fc(
            "a->b->a(loop)",
            "c->d->c(loop)",
            ["a", "b", "c", "d"],
        )
        assert fc.validate() == []

    def test_missing_persona_slot_for_secondary_node(self):
        """Secondary topology node without persona slot produces an error."""
        fc = self._make_fc(
            "a->b->a(loop)",
            "c->d->c(loop)",
            ["a", "b", "c"],  # "d" missing
        )
        errors = fc.validate()
        assert any("d" in e and "Secondary topology" in e for e in errors), errors

    def test_secondary_topology_is_validated(self):
        """Errors in secondary topology itself propagate upward."""
        from config_loader import FormationConfig, FormationPersonaSlot
        from formations.topology import TopologyGraph, TopologyNode, NodeType

        # Manually construct a broken secondary topology (no entry_point)
        broken = TopologyGraph(nodes={"x": TopologyNode("x")})
        # entry_point is None which triggers "No entry point" error

        fc = FormationConfig(
            name="test",
            topology_str="a->b->a(loop)",
            topology=parse_topology("a->b->a(loop)"),
            secondary_topology_str="x",
            secondary_topology=broken,
            persona_slots={
                "a": FormationPersonaSlot(role="a"),
                "b": FormationPersonaSlot(role="b"),
                "x": FormationPersonaSlot(role="x"),
            },
            min_personas=3,
        )
        errors = fc.validate()
        # Should include "Secondary topology: No entry point"
        assert any("Secondary topology" in e for e in errors), errors

    def test_no_secondary_topology_still_validates(self):
        """Formations without secondary topology still validate normally."""
        from config_loader import FormationConfig, FormationPersonaSlot

        fc = FormationConfig(
            name="test",
            topology_str="a->b->a(loop)",
            topology=parse_topology("a->b->a(loop)"),
            persona_slots={
                "a": FormationPersonaSlot(role="a"),
                "b": FormationPersonaSlot(role="b"),
            },
            min_personas=2,
        )
        assert fc.validate() == []


# ---------------------------------------------------------------------------
# load_formation — secondary_topology gracefully skipped on bad string
# ---------------------------------------------------------------------------


class TestLoadFormationSecondaryTopologyErrors:
    def test_bad_secondary_topology_skipped(self, tmp_path):
        """Malformed secondary_topology string logs a warning, sets secondary_topology=None."""
        data = {
            "name": "broken-secondary",
            "topology": "a->b->a(loop)",
            "secondary_topology": "!!!invalid!!!",
            "min_personas": 2,
            "personas": {
                "a": {"role": "planner"},
                "b": {"role": "builder"},
            },
        }
        path = tmp_path / "broken-secondary.yaml"
        with open(path, "w") as f:
            yaml.dump(data, f)

        fc = load_formation(str(path))
        assert fc.secondary_topology is None
        # primary topology still parses
        assert fc.topology is not None

    def test_no_secondary_topology_in_yaml(self, tmp_path):
        """Formations without secondary_topology key have empty secondary fields."""
        data = {
            "name": "no-secondary",
            "topology": "a->b->a(loop)",
            "min_personas": 2,
            "personas": {
                "a": {"role": "planner"},
                "b": {"role": "builder"},
            },
        }
        path = tmp_path / "no-secondary.yaml"
        with open(path, "w") as f:
            yaml.dump(data, f)

        fc = load_formation(str(path))
        assert fc.secondary_topology_str == ""
        assert fc.secondary_topology is None


# ---------------------------------------------------------------------------
# IPC path isolation — secondary lane uses distinct IPC paths
# ---------------------------------------------------------------------------


class TestIpcPathIsolation:
    def test_secondary_lane_ipc_paths_differ_from_primary(self):
        """sapper_2 and auditor_2 IPC paths must not overlap with sapper and auditor."""
        primary = parse_topology("architect->sapper->auditor->sapper(loop)")
        secondary = parse_topology("sapper_2->auditor_2->sapper_2(loop)")

        primary_addrs = primary.socket_addresses("mission-001", "ipc", "/tmp/hekaton")
        secondary_addrs = secondary.socket_addresses("mission-001", "ipc", "/tmp/hekaton")

        primary_paths = {
            v["bind"] for v in primary_addrs.values() if v.get("bind")
        }
        secondary_paths = {
            v["bind"] for v in secondary_addrs.values() if v.get("bind")
        }

        # No overlap between primary and secondary IPC socket paths
        overlap = primary_paths & secondary_paths
        assert overlap == set(), f"IPC path collision: {overlap}"

    def test_secondary_sapper_2_ipc_contains_sapper_2(self):
        """sapper_2 inbox path contains 'sapper_2' not 'sapper'."""
        secondary = parse_topology("sapper_2->auditor_2->sapper_2(loop)")
        addrs = secondary.socket_addresses("m1", "ipc", "/tmp/hekaton")
        sapper_2_bind = addrs.get("sapper_2", {}).get("bind", "")
        assert "sapper_2" in sapper_2_bind
        # Must not be the plain sapper IPC path
        assert sapper_2_bind != f"ipc:///tmp/hekaton/m1_sapper_in"


# ---------------------------------------------------------------------------
# _select_best_result
# ---------------------------------------------------------------------------


class TestSelectBestResult:
    @pytest.fixture(autouse=True)
    def import_select(self):
        import importlib
        import sys
        # runner.py uses relative imports; import via sys.path from formations package
        import formations.runner as runner_mod
        self._select = runner_mod._select_best_result

    def test_first_pass_wins(self):
        results = [("FAIL", 3, "art1", 0.4), ("PASS", 2, "art2", 0.9)]
        outcome, rounds, artifact, score = self._select(results)
        assert outcome == "PASS"
        assert artifact == "art2"

    def test_no_pass_returns_best_score(self):
        results = [("FAIL", 3, "art1", 0.4), ("FAIL", 2, "art2", 0.6)]
        outcome, rounds, artifact, score = self._select(results)
        assert outcome == "FAIL"
        assert score == 0.6

    def test_empty_results(self):
        outcome, rounds, artifact, score = self._select([])
        assert outcome == "QUEUE_TIMEOUT"

    def test_single_pass(self):
        results = [("PASS", 1, "art", 0.95)]
        outcome, _, artifact, score = self._select(results)
        assert outcome == "PASS"
        assert score == 0.95

    def test_consensus_unanimous_all_pass(self):
        results = [("PASS", 2, "art1", 0.9), ("PASS", 3, "art2", 0.8)]
        outcome, _, _, _ = self._select(
            results, consensus_enabled=True, consensus_mode="unanimous"
        )
        assert outcome == "PASS"

    def test_consensus_unanimous_one_fail(self):
        results = [("PASS", 2, "art1", 0.9), ("FAIL", 3, "art2", 0.4)]
        outcome, _, _, _ = self._select(
            results, consensus_enabled=True, consensus_mode="unanimous"
        )
        assert outcome == "FAIL"

    def test_consensus_majority_two_pass_one_fail(self):
        results = [
            ("PASS", 1, "a", 0.9),
            ("PASS", 2, "b", 0.8),
            ("FAIL", 3, "c", 0.3),
        ]
        outcome, _, _, _ = self._select(
            results, consensus_enabled=True, consensus_mode="majority"
        )
        assert outcome == "PASS"

    def test_consensus_majority_tied(self):
        results = [("PASS", 1, "a", 0.9), ("FAIL", 2, "b", 0.3)]
        outcome, _, _, _ = self._select(
            results, consensus_enabled=True, consensus_mode="majority"
        )
        # 1 PASS out of 2 is NOT > 1, so majority fails
        assert outcome == "FAIL"

    def test_consensus_disabled_first_pass_wins(self):
        """With consensus disabled, fall through to first-PASS logic."""
        results = [("FAIL", 3, "art1", 0.4), ("PASS", 2, "art2", 0.9)]
        outcome, _, _, _ = self._select(
            results, consensus_enabled=False, consensus_mode="unanimous"
        )
        assert outcome == "PASS"


# ---------------------------------------------------------------------------
# FormationRunner secondary factory initialisation
# ---------------------------------------------------------------------------


class TestFormationRunnerSecondaryFactory:
    """Verify FormationRunner creates _secondary_factory when topology present."""

    def test_secondary_factory_created(self):
        """When formation has secondary_topology, _secondary_factory is not None."""
        from formations.runner import FormationRunner
        from formations.actor import InferenceBackend

        class _MockBackend:
            async def generate(self, persona, system_prompt, user_message):
                return "mock"

        # Build a minimal FormationConfig with secondary topology
        primary = parse_topology("a->b->a(loop)")
        secondary = parse_topology("c->d->c(loop)")

        fc = FormationConfig(
            name="test-runner",
            topology_str="a->b->a(loop)",
            topology=primary,
            secondary_topology_str="c->d->c(loop)",
            secondary_topology=secondary,
            persona_slots={
                "a": FormationPersonaSlot(role="sapper"),
                "b": FormationPersonaSlot(role="auditor"),
                "c": FormationPersonaSlot(role="sapper"),
                "d": FormationPersonaSlot(role="auditor"),
            },
            min_personas=4,
        )
        runner = FormationRunner(
            formation=fc,
            backend=_MockBackend(),
            mission_id="test-001",
        )
        assert runner._secondary_factory is not None
        assert runner._secondary_topology is not None

    def test_no_secondary_factory_without_topology(self):
        """When formation has no secondary_topology, _secondary_factory is None."""
        from formations.runner import FormationRunner

        class _MockBackend:
            async def generate(self, persona, system_prompt, user_message):
                return "mock"

        primary = parse_topology("a->b->a(loop)")
        fc = FormationConfig(
            name="test-runner-no-sec",
            topology_str="a->b->a(loop)",
            topology=primary,
            persona_slots={
                "a": FormationPersonaSlot(role="sapper"),
                "b": FormationPersonaSlot(role="auditor"),
            },
            min_personas=2,
        )
        runner = FormationRunner(
            formation=fc,
            backend=_MockBackend(),
            mission_id="test-002",
        )
        assert runner._secondary_factory is None
        assert runner._secondary_topology is None


# ---------------------------------------------------------------------------
# _build_lane_coros — entry-point loop producer uses self_bootstrap
# ---------------------------------------------------------------------------


class TestBuildLaneCoros:
    """Verify _build_lane_coros routes entry-point loop producers correctly.

    Regression for the sapper_2 deadlock bug: when the secondary topology is
    ``sapper_2->auditor_2->sapper_2(loop)``, sapper_2 is BOTH the entry point
    AND the loop target.  _build_lane_coros must pass self_bootstrap=True to
    _run_loop_producer so it seeds itself from the task string instead of
    blocking on inbox.recv_string() indefinitely.
    """

    @pytest.fixture()
    def runner(self):
        from formations.runner import FormationRunner

        class _MockBackend:
            async def generate(self, persona, system_prompt, user_message):
                return "mock"

        # Secondary topology where sapper_2 is both entry and loop target
        primary = parse_topology("architect->sapper->auditor->sapper(loop)")
        secondary = parse_topology("sapper_2->auditor_2->sapper_2(loop)")

        fc = FormationConfig(
            name="test-bootstrap",
            topology_str="architect->sapper->auditor->sapper(loop)",
            topology=primary,
            secondary_topology_str="sapper_2->auditor_2->sapper_2(loop)",
            secondary_topology=secondary,
            persona_slots={
                "architect": FormationPersonaSlot(role="architect"),
                "sapper": FormationPersonaSlot(role="sapper"),
                "auditor": FormationPersonaSlot(role="auditor"),
                "sapper_2": FormationPersonaSlot(role="sapper"),
                "auditor_2": FormationPersonaSlot(role="auditor"),
            },
            min_personas=5,
        )
        return FormationRunner(
            formation=fc,
            backend=_MockBackend(),
            mission_id="test-bootstrap-001",
        )

    def test_secondary_factory_built(self, runner):
        """Secondary factory is constructed."""
        assert runner._secondary_factory is not None

    def test_entry_loop_producer_gets_self_bootstrap(self, runner):
        """_build_lane_coros must pass self_bootstrap=True for sapper_2.

        We patch _run_loop_producer and inspect call_args to verify that the
        entry-point loop producer (sapper_2) is called with self_bootstrap=True.
        The returned coroutines are closed immediately — we only care about the
        arguments passed at call time, not the coroutine execution.
        """
        import asyncio
        from unittest.mock import patch, AsyncMock
        try:
            import zmq.asyncio as zmq_asyncio
        except ImportError:
            pytest.skip("pyzmq not available")

        ctx = zmq_asyncio.Context()
        try:
            sec_specs = runner._secondary_factory.build_all()
            sec_order = runner._secondary_factory.get_spawn_order()
            queue: asyncio.Queue = asyncio.Queue()
            done_event = asyncio.Event()

            mock_producer = AsyncMock(return_value=None)

            with patch("formations.runner._run_loop_producer", mock_producer):
                coros = runner._build_lane_coros(
                    specs=sec_specs,
                    spawn_order=sec_order,
                    topology=runner._secondary_topology,
                    ctx=ctx,
                    task="test task",
                    events=[],
                    result_queue=queue,
                    debate_done=done_event,
                    max_rounds=3,
                    round_timeout=30,
                    pass_threshold=0.75,
                )
                # Close returned coroutines without running them — we only
                # need the call_args from the mock to verify kwargs.
                for coro in coros:
                    coro.close()

            # _run_loop_producer must have been called exactly once (for sapper_2 only;
            # auditor_2 is the reviewer and uses _run_loop_reviewer).
            assert mock_producer.call_count == 1, (
                f"Expected 1 call to _run_loop_producer, got {mock_producer.call_count}"
            )

            # Extract the kwargs from the single call
            _, call_kwargs = mock_producer.call_args
            assert call_kwargs.get("self_bootstrap") is True, (
                "Entry-point loop producer sapper_2 must be called with self_bootstrap=True; "
                f"got self_bootstrap={call_kwargs.get('self_bootstrap')!r}"
            )
        finally:
            ctx.destroy()
