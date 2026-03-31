"""Plug-and-play formation system for Hekaton (G12).

Usage:
    from formations.topology import TopologyGraph, parse_topology
    from formations.actor import ActorFactory, ActorMessage, ActorSpec
    from formations.runner import FormationRunner, FormationResult
    from formations.research_actor import run_research_actor, RESEARCH_ROLES
"""

from .actor import (
    ActorFactory,
    ActorMessage,
    ActorSpec,
    InferenceBackend,
)
from .research_actor import (
    RESEARCH_ROLES,
    run_research_actor,
)
from .runner import (
    FormationResult,
    FormationRunner,
)
from .topology import (
    EdgeType,
    NodeType,
    TopologyEdge,
    TopologyGraph,
    TopologyNode,
    parse_topology,
)

__all__ = [
    "ActorFactory",
    "ActorMessage",
    "ActorSpec",
    "EdgeType",
    "FormationResult",
    "FormationRunner",
    "InferenceBackend",
    "NodeType",
    "RESEARCH_ROLES",
    "TopologyEdge",
    "TopologyGraph",
    "TopologyNode",
    "parse_topology",
    "run_research_actor",
]
