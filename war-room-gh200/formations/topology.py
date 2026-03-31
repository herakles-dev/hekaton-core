"""Topology graph parser for Hekaton formations.

Parses topology strings into directed graphs that describe message flow
between personas in a formation.

Syntax:
    Linear:     "a->b->c"
    Loop:       "a->b->c->b(loop)"
    Fan-out:    "a->[b,c,d]->e"
    Fan-in:     "[a,b]->c"
    API-only:   "scribe(api:sitrep)"
    Mixed:      "architect->sapper->auditor->sapper(loop)->scribe(api:sitrep)"

The parser produces a TopologyGraph containing typed nodes and directed edges.
Nodes carry annotations (loop targets, API modes). Edges carry the message
flow direction used to derive ZMQ socket bindings.

Track 3 — Gate G12.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class NodeType(Enum):
    """Type of node in the topology graph."""

    ACTOR = "actor"          # Standard ZMQ actor (PUSH/PULL)
    API = "api"              # API-only node (no ZMQ socket)
    ORCHESTRATOR = "orchestrator"  # Entry point (Director)


class EdgeType(Enum):
    """Type of edge in the topology graph."""

    FORWARD = "forward"      # Normal message flow
    LOOP = "loop"            # Feedback loop (e.g., Auditor→Sapper)
    FANOUT = "fanout"        # One-to-many broadcast
    FANIN = "fanin"          # Many-to-one merge


@dataclass
class TopologyNode:
    """A node in the topology graph."""

    name: str
    node_type: NodeType = NodeType.ACTOR
    api_mode: Optional[str] = None   # e.g., "sitrep" for scribe(api:sitrep)
    is_loop_target: bool = False     # True if this node receives loop edges

    def __hash__(self) -> int:
        return hash(self.name)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TopologyNode):
            return NotImplemented
        return self.name == other.name


@dataclass
class TopologyEdge:
    """A directed edge in the topology graph."""

    source: str
    target: str
    edge_type: EdgeType = EdgeType.FORWARD

    def __hash__(self) -> int:
        return hash((self.source, self.target, self.edge_type))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TopologyEdge):
            return NotImplemented
        return (
            self.source == other.source
            and self.target == other.target
            and self.edge_type == other.edge_type
        )


@dataclass
class TopologyGraph:
    """Directed graph representing a formation's message flow.

    Provides methods for querying the topology: predecessors, successors,
    loop detection, topological ordering, and socket address derivation.
    """

    nodes: dict[str, TopologyNode] = field(default_factory=dict)
    edges: list[TopologyEdge] = field(default_factory=list)
    entry_point: Optional[str] = None  # First node in the topology

    @property
    def node_names(self) -> list[str]:
        """Ordered list of node names (insertion order)."""
        return list(self.nodes.keys())

    @property
    def actor_nodes(self) -> list[TopologyNode]:
        """Nodes that are ZMQ actors (not API-only)."""
        return [n for n in self.nodes.values() if n.node_type == NodeType.ACTOR]

    @property
    def api_nodes(self) -> list[TopologyNode]:
        """Nodes that are API-only."""
        return [n for n in self.nodes.values() if n.node_type == NodeType.API]

    @property
    def loop_edges(self) -> list[TopologyEdge]:
        """Edges that form feedback loops."""
        return [e for e in self.edges if e.edge_type == EdgeType.LOOP]

    @property
    def has_loops(self) -> bool:
        """True if the topology contains feedback loops."""
        return any(e.edge_type == EdgeType.LOOP for e in self.edges)

    @property
    def has_fanout(self) -> bool:
        """True if any node fans out to multiple targets."""
        return any(e.edge_type == EdgeType.FANOUT for e in self.edges)

    def successors(self, node_name: str) -> list[str]:
        """Get names of nodes that receive messages from this node."""
        return [e.target for e in self.edges if e.source == node_name]

    def predecessors(self, node_name: str) -> list[str]:
        """Get names of nodes that send messages to this node."""
        return [e.source for e in self.edges if e.target == node_name]

    def forward_successors(self, node_name: str) -> list[str]:
        """Successors excluding loop-back edges."""
        return [
            e.target
            for e in self.edges
            if e.source == node_name and e.edge_type != EdgeType.LOOP
        ]

    def topological_order(self) -> list[str]:
        """Return nodes in topological order (ignoring loop edges).

        Uses Kahn's algorithm on forward edges only.
        Raises ValueError if the forward graph has cycles.
        """
        # Build adjacency from forward edges only
        in_degree: dict[str, int] = {name: 0 for name in self.nodes}
        adj: dict[str, list[str]] = {name: [] for name in self.nodes}

        for edge in self.edges:
            if edge.edge_type == EdgeType.LOOP:
                continue
            adj[edge.source].append(edge.target)
            in_degree[edge.target] += 1

        queue = [n for n, d in in_degree.items() if d == 0]
        order: list[str] = []

        while queue:
            # Stable sort: pick alphabetically first among zero-degree nodes
            queue.sort()
            node = queue.pop(0)
            order.append(node)
            for neighbor in adj[node]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if len(order) != len(self.nodes):
            raise ValueError(
                "Forward edges contain a cycle — use (loop) annotation "
                "for intentional feedback loops"
            )

        return order

    def socket_addresses(
        self, mission_id: str, transport: str = "ipc", ipc_dir: str = "/tmp/hekaton"
    ) -> dict[str, dict[str, str]]:
        """Derive ZMQ socket addresses for each edge.

        Returns a dict keyed by node name, containing:
            - "bind": address this node binds (PULL)
            - "connects": list of addresses this node connects to (PUSH)

        For fan-out, the source connects to each target's bind address.
        For loops, the looping node connects back to the target's bind.
        """
        addresses: dict[str, dict] = {}
        for name in self.nodes:
            addresses[name] = {"bind": None, "connects": []}

        # Each node that receives messages gets a bind address
        receivers = {e.target for e in self.edges}
        for name in receivers:
            if self.nodes[name].node_type == NodeType.API:
                continue
            if transport == "ipc":
                addresses[name]["bind"] = (
                    f"ipc://{ipc_dir}/{mission_id}_{name}_in"
                )
            else:
                addresses[name]["bind"] = f"tcp://127.0.0.1:0"

        # Each sender connects to its targets' bind addresses
        for edge in self.edges:
            target_node = self.nodes.get(edge.target)
            if target_node and target_node.node_type == NodeType.API:
                continue
            target_addr = addresses[edge.target]["bind"]
            if target_addr and target_addr not in addresses[edge.source]["connects"]:
                addresses[edge.source]["connects"].append(target_addr)

        return addresses

    def validate(self) -> list[str]:
        """Validate topology for common errors.

        Returns a list of error messages. Empty list means valid.
        """
        errors: list[str] = []

        if not self.nodes:
            errors.append("Topology has no nodes")
            return errors

        if self.entry_point is None:
            errors.append("No entry point defined")
        elif self.entry_point not in self.nodes:
            errors.append(f"Entry point '{self.entry_point}' not in node list")

        # Check for unreachable nodes (ignoring API-only nodes)
        if self.entry_point:
            reachable = set()
            stack = [self.entry_point]
            while stack:
                node = stack.pop()
                if node in reachable:
                    continue
                reachable.add(node)
                stack.extend(self.successors(node))

            for name, node in self.nodes.items():
                if node.node_type == NodeType.API:
                    continue
                if name not in reachable:
                    errors.append(f"Node '{name}' is unreachable from entry point")

        # Check that loop targets exist
        for edge in self.loop_edges:
            if edge.target not in self.nodes:
                errors.append(f"Loop target '{edge.target}' not in node list")

        # Check for duplicate edges
        seen_edges: set[tuple[str, str, EdgeType]] = set()
        for edge in self.edges:
            key = (edge.source, edge.target, edge.edge_type)
            if key in seen_edges:
                errors.append(f"Duplicate edge: {edge.source}->{edge.target}")
            seen_edges.add(key)

        return errors


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

# Regex for node annotations: name(annotation)
_NODE_PATTERN = re.compile(
    r"^(?P<name>[a-z_][a-z0-9_]*)(?:\((?P<annotation>[^)]+)\))?$"
)

# Regex for fan-out/fan-in groups: [a, b, c]
_GROUP_PATTERN = re.compile(r"^\[([^\]]+)\]$")


def _parse_node_token(token: str) -> tuple[str, Optional[str]]:
    """Parse a single node token into (name, annotation).

    Examples:
        "sapper" -> ("sapper", None)
        "sapper(loop)" -> ("sapper", "loop")
        "scribe(api:sitrep)" -> ("scribe", "api:sitrep")
    """
    token = token.strip()
    match = _NODE_PATTERN.match(token)
    if not match:
        raise ValueError(f"Invalid node token: '{token}'")
    return match.group("name"), match.group("annotation")


def _parse_group_token(token: str) -> list[str]:
    """Parse a fan-out/fan-in group token.

    Example: "[reviewer_1, reviewer_2, reviewer_3]" -> ["reviewer_1", "reviewer_2", "reviewer_3"]
    """
    match = _GROUP_PATTERN.match(token.strip())
    if not match:
        raise ValueError(f"Invalid group token: '{token}'")
    return [name.strip() for name in match.group(1).split(",")]


def parse_topology(topology_str: str) -> TopologyGraph:
    """Parse a topology string into a TopologyGraph.

    Syntax rules:
        - Nodes separated by "->"
        - Groups enclosed in brackets: [a, b, c]
        - Annotations in parentheses: node(annotation)
        - Loop annotation: node(loop) — creates a LOOP edge back to that node
        - API annotation: node(api:mode) — marks node as API-only

    Examples:
        "architect->sapper->auditor->sapper(loop)"
        "planner->[reviewer_1, reviewer_2]->synthesizer"
        "architect->sapper->auditor->sapper(loop)->scribe(api:sitrep)"

    Returns:
        TopologyGraph with nodes, edges, and entry point.

    Raises:
        ValueError: If the topology string is malformed.
    """
    if not topology_str or not topology_str.strip():
        raise ValueError("Empty topology string")

    graph = TopologyGraph()

    # Split on "->" but preserve bracket groups
    segments = _split_topology(topology_str.strip())

    if not segments:
        raise ValueError("No segments found in topology string")

    prev_names: list[str] = []

    for i, segment in enumerate(segments):
        segment = segment.strip()

        if _GROUP_PATTERN.match(segment):
            # Fan-out or fan-in group
            group_names = _parse_group_token(segment)
            for gname in group_names:
                name, annotation = _parse_node_token(gname)
                _ensure_node(graph, name, annotation)

            # Connect previous nodes to all group members (fan-out)
            # or group members to next (fan-in — handled when next segment is processed)
            if prev_names:
                edge_type = (
                    EdgeType.FANOUT if len(group_names) > 1 else EdgeType.FORWARD
                )
                for prev in prev_names:
                    for gname in group_names:
                        gn, _ = _parse_node_token(gname)
                        graph.edges.append(TopologyEdge(prev, gn, edge_type))

            prev_names = [_parse_node_token(gn)[0] for gn in group_names]

        else:
            # Single node (possibly with annotation)
            name, annotation = _parse_node_token(segment)

            if annotation and annotation == "loop":
                # Loop edge: previous node connects BACK to this existing node
                if name not in graph.nodes:
                    raise ValueError(
                        f"Loop target '{name}' must appear earlier in the topology"
                    )
                graph.nodes[name].is_loop_target = True
                for prev in prev_names:
                    graph.edges.append(
                        TopologyEdge(prev, name, EdgeType.LOOP)
                    )
                # After a loop annotation, prev_names stays as-is
                # (the loop target is where the loop goes, not a new forward step)
                # But we advance prev to the loop target for any subsequent nodes
                prev_names = [name]
                continue

            _ensure_node(graph, name, annotation)

            # Connect previous nodes to this one
            if prev_names:
                edge_type = (
                    EdgeType.FANIN if len(prev_names) > 1 else EdgeType.FORWARD
                )
                for prev in prev_names:
                    graph.edges.append(TopologyEdge(prev, name, edge_type))

            prev_names = [name]

    # Set entry point to first node
    if graph.nodes:
        graph.entry_point = next(iter(graph.nodes))

    return graph


def _ensure_node(
    graph: TopologyGraph, name: str, annotation: Optional[str]
) -> None:
    """Add a node to the graph if not already present."""
    if name in graph.nodes:
        return

    node_type = NodeType.ACTOR
    api_mode = None

    if annotation and annotation.startswith("api:"):
        node_type = NodeType.API
        api_mode = annotation[4:]  # e.g., "sitrep"

    graph.nodes[name] = TopologyNode(
        name=name,
        node_type=node_type,
        api_mode=api_mode,
    )


def _split_topology(s: str) -> list[str]:
    """Split topology string on '->' while preserving bracket groups.

    "a->[b,c]->d" -> ["a", "[b,c]", "d"]
    """
    segments: list[str] = []
    current: list[str] = []
    bracket_depth = 0

    i = 0
    while i < len(s):
        char = s[i]

        if char == "[":
            bracket_depth += 1
            current.append(char)
        elif char == "]":
            bracket_depth -= 1
            current.append(char)
        elif char == "-" and i + 1 < len(s) and s[i + 1] == ">" and bracket_depth == 0:
            # Found "->" separator outside brackets
            segments.append("".join(current))
            current = []
            i += 2  # Skip both '-' and '>'
            continue
        else:
            current.append(char)

        i += 1

    if current:
        segments.append("".join(current))

    return segments
