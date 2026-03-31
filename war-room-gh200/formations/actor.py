"""Generic actor factory for formation-based debate.

Creates asyncio actor coroutines from topology nodes and persona slots.
Each actor: binds a PULL socket (incoming), connects PUSH sockets (outgoing),
calls vLLM/API for inference, and routes messages per the topology graph.

Track 3 — Gate G12.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Optional, Protocol

from .topology import EdgeType, NodeType, TopologyEdge, TopologyGraph, TopologyNode

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Message Protocol
# ---------------------------------------------------------------------------


@dataclass
class ActorMessage:
    """A message passed between actors in the formation."""

    sender: str
    content: str
    round_num: int = 0
    message_type: str = "default"  # directive, submission, verdict, report
    metadata: dict = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps({
            "sender": self.sender,
            "content": self.content,
            "round_num": self.round_num,
            "message_type": self.message_type,
            "metadata": self.metadata,
        })

    @classmethod
    def from_json(cls, data: str) -> ActorMessage:
        d = json.loads(data)
        return cls(
            sender=d["sender"],
            content=d["content"],
            round_num=d.get("round_num", 0),
            message_type=d.get("message_type", "default"),
            metadata=d.get("metadata", {}),
        )


# ---------------------------------------------------------------------------
# Inference Backend Protocol
# ---------------------------------------------------------------------------


class InferenceBackend(Protocol):
    """Protocol for inference backends (vLLM, API, mock)."""

    async def generate(
        self, persona: str, system_prompt: str, user_message: str
    ) -> str: ...


# ---------------------------------------------------------------------------
# Actor Specification
# ---------------------------------------------------------------------------


@dataclass
class ActorSpec:
    """Complete specification for spawning an actor coroutine.

    Built by ActorFactory from topology + persona config.
    """

    name: str
    role: str
    node_type: NodeType
    bind_address: Optional[str]         # Address this actor binds (PULL)
    connect_addresses: list[str]        # Addresses this actor connects to (PUSH)
    loop_targets: list[str]             # Names of nodes this actor loops back to
    is_entry: bool = False              # True if this is the first actor
    is_terminal: bool = False           # True if this is the last actor
    is_loop_target: bool = False        # True if this actor receives loop feedback
    system_prompt: str = ""
    persona_config_path: str = ""
    produces: list[str] = field(default_factory=list)
    consumes: list[str] = field(default_factory=list)
    api_mode: Optional[str] = None      # For API-only actors


# ---------------------------------------------------------------------------
# Actor Factory
# ---------------------------------------------------------------------------


class ActorFactory:
    """Builds ActorSpec objects from a TopologyGraph and persona configuration.

    Usage::

        factory = ActorFactory(topology, persona_slots, mission_id)
        specs = factory.build_all()
        # specs is a dict[str, ActorSpec] ready for the FormationRunner
    """

    def __init__(
        self,
        topology: TopologyGraph,
        persona_slots: dict[str, Any],
        mission_id: str,
        ipc_dir: str = "/tmp/hekaton",
        transport: str = "ipc",
    ):
        self.topology = topology
        self.persona_slots = persona_slots
        self.mission_id = mission_id
        self.ipc_dir = ipc_dir
        self.transport = transport

    def build_all(self) -> dict[str, ActorSpec]:
        """Build ActorSpecs for all nodes in the topology."""
        addresses = self.topology.socket_addresses(
            self.mission_id, self.transport, self.ipc_dir
        )
        topo_order = self.topology.topological_order()
        entry = self.topology.entry_point
        # Terminal = last in topological order (among actor nodes)
        actor_order = [
            n for n in topo_order
            if self.topology.nodes[n].node_type == NodeType.ACTOR
        ]
        terminal = actor_order[-1] if actor_order else None

        specs: dict[str, ActorSpec] = {}

        for name, node in self.topology.nodes.items():
            addr_info = addresses.get(name, {"bind": None, "connects": []})
            slot = self.persona_slots.get(name)

            # Determine loop targets (nodes this actor sends LOOP edges to)
            loop_targets = [
                e.target for e in self.topology.edges
                if e.source == name and e.edge_type == EdgeType.LOOP
            ]

            specs[name] = ActorSpec(
                name=name,
                role=slot.role if slot else "",
                node_type=node.node_type,
                bind_address=addr_info["bind"],
                connect_addresses=addr_info["connects"],
                loop_targets=loop_targets,
                is_entry=(name == entry),
                is_terminal=(name == terminal and not node.is_loop_target),
                is_loop_target=node.is_loop_target,
                system_prompt="",  # Loaded later by FormationRunner
                persona_config_path=slot.config if slot else "",
                produces=slot.produces if slot else [],
                consumes=slot.consumes if slot else [],
                api_mode=node.api_mode,
            )

        return specs

    def get_spawn_order(self) -> list[str]:
        """Return the order actors should be spawned (topological).

        Entry actor first, terminal last. Loop targets get extra
        consideration (they must bind before senders connect).
        """
        order = self.topology.topological_order()
        # Move loop targets earlier (they must bind before their sources)
        loop_targets = {
            e.target for e in self.topology.edges
            if e.edge_type == EdgeType.LOOP
        }
        # Ensure loop targets appear before their loop sources
        prioritized = []
        remaining = []
        for name in order:
            if name in loop_targets:
                prioritized.append(name)
            else:
                remaining.append(name)
        return prioritized + remaining
