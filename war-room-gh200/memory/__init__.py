"""Hekaton 6-tier memory subsystem.

Track 2 — Gate G7+.

Components:
    EmbeddingEngine:      ONNX Runtime embedding pipeline (all-MiniLM-L6-v2, 384-dim).
                          Runs on Grace CPU — never touches GPU.
    MemoryStore:          Read/write API for 4 PostgreSQL-backed memory tiers
                          (episodic, semantic, procedural, knowledge).
    EpisodeWriter:        Converts War Room mission results into episodic memory entries.
                          Wraps EmbeddingEngine + MemoryStore.write_episode().
    SemanticConsolidator: Template-based episodic → semantic consolidation.
                          Clusters episodes by cosine similarity; no LLM calls.
    MemoryRetriever:      Multi-tier retrieval and prompt-injection formatter.
                          Queries all tiers and formats context within a token budget.
"""

from .consolidator import SemanticConsolidator
from .embedding import EmbeddingEngine
from .episode_writer import EpisodeWriter
from .retrieval import MemoryRetriever
from .store import MemoryStore

__all__ = [
    "EmbeddingEngine",
    "EpisodeWriter",
    "MemoryRetriever",
    "MemoryStore",
    "SemanticConsolidator",
]
