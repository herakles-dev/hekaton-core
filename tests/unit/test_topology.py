"""Unit tests for war-room-gh200/formations/topology.py."""

from __future__ import annotations

import pytest

from formations.topology import (
    EdgeType,
    NodeType,
    TopologyEdge,
    TopologyGraph,
    TopologyNode,
    parse_topology,
    _split_topology,
)


# ---------------------------------------------------------------------------
# _split_topology
# ---------------------------------------------------------------------------


class TestSplitTopology:
    def test_simple_chain(self):
        assert _split_topology("a->b->c") == ["a", "b", "c"]

    def test_single_node(self):
        assert _split_topology("a") == ["a"]

    def test_with_brackets(self):
        assert _split_topology("a->[b,c]->d") == ["a", "[b,c]", "d"]

    def test_nested_brackets_not_split(self):
        result = _split_topology("a->[b,c,d]->e")
        assert result == ["a", "[b,c,d]", "e"]

    def test_with_annotations(self):
        result = _split_topology("a->b(loop)")
        assert result == ["a", "b(loop)"]

    def test_complex(self):
        result = _split_topology("architect->sapper->auditor->sapper(loop)->scribe(api:sitrep)")
        assert result == ["architect", "sapper", "auditor", "sapper(loop)", "scribe(api:sitrep)"]


# ---------------------------------------------------------------------------
# parse_topology — linear chains
# ---------------------------------------------------------------------------


class TestParseLinear:
    def test_two_nodes(self):
        g = parse_topology("a->b")
        assert g.node_names == ["a", "b"]
        assert len(g.edges) == 1
        assert g.edges[0] == TopologyEdge("a", "b", EdgeType.FORWARD)
        assert g.entry_point == "a"

    def test_three_nodes(self):
        g = parse_topology("a->b->c")
        assert g.node_names == ["a", "b", "c"]
        assert len(g.edges) == 2
        assert g.entry_point == "a"

    def test_pipeline_four_nodes(self):
        g = parse_topology("ingester->transformer->validator->deployer")
        assert len(g.nodes) == 4
        assert len(g.edges) == 3
        assert g.topological_order() == [
            "ingester", "transformer", "validator", "deployer"
        ]


# ---------------------------------------------------------------------------
# parse_topology — loops
# ---------------------------------------------------------------------------


class TestParseLoop:
    def test_war_room_topology(self):
        g = parse_topology("architect->sapper->auditor->sapper(loop)")
        assert g.node_names == ["architect", "sapper", "auditor"]
        assert g.has_loops
        assert len(g.loop_edges) == 1
        assert g.loop_edges[0].source == "auditor"
        assert g.loop_edges[0].target == "sapper"

    def test_loop_target_marked(self):
        g = parse_topology("a->b->c->b(loop)")
        assert g.nodes["b"].is_loop_target

    def test_loop_target_must_exist(self):
        with pytest.raises(ValueError, match="must appear earlier"):
            parse_topology("a->b->c->d(loop)")

    def test_loop_with_continuation(self):
        """Loop target followed by more nodes."""
        g = parse_topology("a->b->c->b(loop)->d(api:report)")
        assert "d" in g.nodes
        assert g.nodes["d"].node_type == NodeType.API
        # b -> d edge (forward from loop target to continuation)
        forward_from_b = [
            e for e in g.edges
            if e.source == "b" and e.edge_type != EdgeType.LOOP
        ]
        assert any(e.target == "c" for e in forward_from_b)


# ---------------------------------------------------------------------------
# parse_topology — fan-out / fan-in
# ---------------------------------------------------------------------------


class TestParseFanout:
    def test_fanout(self):
        g = parse_topology("planner->[r1,r2,r3]->synthesizer")
        assert len(g.nodes) == 5
        assert g.has_fanout

        # planner -> r1, r2, r3 (fanout edges)
        fanout = [e for e in g.edges if e.source == "planner"]
        assert len(fanout) == 3
        assert all(e.edge_type == EdgeType.FANOUT for e in fanout)

        # r1, r2, r3 -> synthesizer (fanin edges)
        fanin = [e for e in g.edges if e.target == "synthesizer"]
        assert len(fanin) == 3
        assert all(e.edge_type == EdgeType.FANIN for e in fanin)

    def test_fanout_two(self):
        g = parse_topology("a->[b,c]->d")
        fanout = [e for e in g.edges if e.source == "a"]
        assert len(fanout) == 2

    def test_single_group_is_forward(self):
        g = parse_topology("a->[b]->c")
        # Single-element group is still forward
        edge = [e for e in g.edges if e.source == "a"][0]
        assert edge.edge_type == EdgeType.FORWARD


# ---------------------------------------------------------------------------
# parse_topology — API nodes
# ---------------------------------------------------------------------------


class TestParseAPI:
    def test_api_node(self):
        g = parse_topology("a->b->c(api:sitrep)")
        assert g.nodes["c"].node_type == NodeType.API
        assert g.nodes["c"].api_mode == "sitrep"

    def test_api_node_in_full_topology(self):
        g = parse_topology("architect->sapper->auditor->sapper(loop)->scribe(api:sitrep)")
        assert g.nodes["scribe"].node_type == NodeType.API
        assert len(g.api_nodes) == 1
        assert len(g.actor_nodes) == 3


# ---------------------------------------------------------------------------
# parse_topology — error cases
# ---------------------------------------------------------------------------


class TestParseErrors:
    def test_empty_string(self):
        with pytest.raises(ValueError, match="Empty"):
            parse_topology("")

    def test_whitespace_only(self):
        with pytest.raises(ValueError, match="Empty"):
            parse_topology("   ")

    def test_invalid_node_name(self):
        with pytest.raises(ValueError, match="Invalid node token"):
            parse_topology("123bad->b")


# ---------------------------------------------------------------------------
# TopologyGraph methods
# ---------------------------------------------------------------------------


class TestTopologyGraph:
    @pytest.fixture
    def war_room(self):
        return parse_topology("architect->sapper->auditor->sapper(loop)")

    @pytest.fixture
    def parallel(self):
        return parse_topology("planner->[r1,r2,r3]->synthesizer")

    def test_successors(self, war_room):
        assert war_room.successors("architect") == ["sapper"]
        succ = war_room.successors("auditor")
        assert "sapper" in succ

    def test_predecessors(self, war_room):
        preds = war_room.predecessors("sapper")
        assert "architect" in preds
        assert "auditor" in preds  # loop edge

    def test_forward_successors_excludes_loops(self, war_room):
        fwd = war_room.forward_successors("auditor")
        assert "sapper" not in fwd  # loop edge excluded

    def test_topological_order_war_room(self, war_room):
        order = war_room.topological_order()
        assert order == ["architect", "auditor", "sapper"] or order == ["architect", "sapper", "auditor"]
        # architect must come first
        assert order[0] == "architect"

    def test_topological_order_parallel(self, parallel):
        order = parallel.topological_order()
        assert order[0] == "planner"
        assert order[-1] == "synthesizer"
        # r1, r2, r3 in middle (any order)
        middle = set(order[1:-1])
        assert middle == {"r1", "r2", "r3"}

    def test_validate_valid(self, war_room):
        assert war_room.validate() == []

    def test_validate_no_nodes(self):
        g = TopologyGraph()
        errors = g.validate()
        assert any("no nodes" in e for e in errors)

    def test_validate_no_entry(self):
        g = TopologyGraph(nodes={"a": TopologyNode("a")})
        errors = g.validate()
        assert any("No entry point" in e for e in errors)

    def test_socket_addresses(self, war_room):
        addrs = war_room.socket_addresses("mission-001")
        # sapper receives from architect and auditor(loop)
        assert addrs["sapper"]["bind"] is not None
        assert "mission-001_sapper_in" in addrs["sapper"]["bind"]
        # architect connects to sapper
        assert len(addrs["architect"]["connects"]) >= 1

    def test_socket_addresses_parallel(self, parallel):
        addrs = parallel.socket_addresses("m1")
        # planner connects to r1, r2, r3
        assert len(addrs["planner"]["connects"]) == 3


# ---------------------------------------------------------------------------
# TopologyNode / TopologyEdge
# ---------------------------------------------------------------------------


class TestDataclasses:
    def test_node_hash(self):
        n1 = TopologyNode("a")
        n2 = TopologyNode("a")
        assert n1 == n2
        assert hash(n1) == hash(n2)

    def test_node_inequality(self):
        assert TopologyNode("a") != TopologyNode("b")

    def test_edge_hash(self):
        e1 = TopologyEdge("a", "b", EdgeType.FORWARD)
        e2 = TopologyEdge("a", "b", EdgeType.FORWARD)
        assert e1 == e2
        assert hash(e1) == hash(e2)

    def test_edge_type_matters(self):
        e1 = TopologyEdge("a", "b", EdgeType.FORWARD)
        e2 = TopologyEdge("a", "b", EdgeType.LOOP)
        assert e1 != e2
