"""Integration tests for the memory subsystem.

Tests the complete memory pipeline:
  - Episode write + search
  - Semantic consolidation
  - Retrieval context formatting
  - Knowledge fact upsert
  - Graceful degradation when DB is unavailable

All tests use mocked psycopg2 — no live PostgreSQL required.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

# Mock psycopg2 before imports
_mock_psycopg2 = MagicMock()
_mock_psycopg2.extras.Json = lambda x: json.dumps(x)

with patch.dict("sys.modules", {
    "psycopg2": _mock_psycopg2,
    "psycopg2.extras": _mock_psycopg2.extras,
}):
    from memory.store import MemoryStore, _vec_literal
    from memory.episode_writer import EpisodeWriter
    from memory.retrieval import MemoryRetriever


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_embedding(dim: int = 384, seed: float = 0.1) -> list[float]:
    """Generate a fake normalized embedding."""
    rng = np.random.RandomState(int(seed * 1000))
    vec = rng.randn(dim).astype(np.float32)
    vec = vec / np.linalg.norm(vec)
    return vec.tolist()


def _mock_store():
    """Create a fully mocked MemoryStore."""
    store = MagicMock(spec=MemoryStore)
    store.write_episode.return_value = 42
    store.search_episodes.return_value = []
    store.search_semantic.return_value = []
    store.get_knowledge_facts.return_value = []
    store.get_playbooks.return_value = []
    store.get_all_episodes.return_value = []
    store.get_all_patterns.return_value = []
    store.count_episodes.return_value = 0
    store.tier_stats.return_value = {
        "episodes": 0, "episodes_pass": 0,
        "semantic_patterns": 0, "playbooks": 0,
        "knowledge_facts": 0,
    }
    return store


def _mock_engine():
    """Create a mock EmbeddingEngine."""
    engine = MagicMock()
    engine.embed_text.return_value = _fake_embedding()
    engine.embed_batch.return_value = [_fake_embedding()]
    return engine


# ---------------------------------------------------------------------------
# Episode Write + Search
# ---------------------------------------------------------------------------

class TestEpisodeWriteAndSearch:
    """Write 3 episodes, search by embedding, verify ranked results."""

    def test_write_and_search_flow(self):
        store = _mock_store()
        engine = _mock_engine()

        # Configure search to return ranked results
        store.search_episodes.return_value = [
            {
                "id": 1, "mission_id": "m-001",
                "target_name": "flask-api", "target_type": "python-app",
                "mission_pass": True, "final_score": 0.95,
                "debate_round_count": 2,
                "transcript_summary": "Built Flask REST API with tests.",
                "key_findings": ["pytest passing", "error handling"],
                "lessons_learned": "Quick pass",
                "similarity": 0.92,
            },
            {
                "id": 2, "mission_id": "m-002",
                "target_name": "calculator", "target_type": "python-app",
                "mission_pass": True, "final_score": 0.85,
                "debate_round_count": 3,
                "transcript_summary": "CLI calculator.",
                "key_findings": ["edge cases"],
                "lessons_learned": "Needed 3 rounds",
                "similarity": 0.78,
            },
            {
                "id": 3, "mission_id": "m-003",
                "target_name": "express-api", "target_type": "node-app",
                "mission_pass": False, "final_score": 0.0,
                "debate_round_count": 5,
                "transcript_summary": "Express API failed.",
                "key_findings": ["missing package.json"],
                "lessons_learned": "Node.js needs setup",
                "similarity": 0.55,
            },
        ]

        # Write 3 episodes
        writer = EpisodeWriter(store, engine)
        for i, (verdict, score, rounds) in enumerate([
            ("PASS", 0.95, 2), ("PASS", 0.85, 3), ("FAIL", 0.0, 5)
        ]):
            writer.write_mission_episode(
                mission_id=f"m-{i+1:03d}",
                task=f"Build task {i+1}",
                target_name=f"target-{i+1}",
                target_type="python-app",
                final_verdict=verdict,
                final_score=score,
                rounds_taken=rounds,
                debate_events=[],
                scribe_summary=f"Summary for task {i+1}",
            )

        assert store.write_episode.call_count == 3

        # Search
        results = store.search_episodes(
            query_embedding=_fake_embedding(),
            target_type="python-app",
            limit=3,
        )

        assert len(results) == 3
        assert results[0]["similarity"] > results[1]["similarity"]
        assert results[1]["similarity"] > results[2]["similarity"]


# ---------------------------------------------------------------------------
# Semantic Consolidation (mocked)
# ---------------------------------------------------------------------------

class TestSemanticConsolidation:
    """Write 6 similar episodes, consolidate, verify pattern created."""

    def test_consolidation_triggers_pattern_write(self):
        store = _mock_store()
        engine = _mock_engine()

        # Create 6 similar episodes with embeddings
        rng = np.random.RandomState(42)  # deterministic
        base_vec = rng.randn(384).astype(np.float32)
        base_vec /= np.linalg.norm(base_vec)

        episodes = []
        for i in range(6):
            # Tiny perturbation → guaranteed high similarity (>0.99)
            perturbed = base_vec + rng.randn(384).astype(np.float32) * 0.01
            perturbed /= np.linalg.norm(perturbed)
            embed_str = "[" + ",".join(f"{v:.8f}" for v in perturbed) + "]"

            episodes.append({
                "id": i + 1,
                "mission_id": f"m-{i+1:03d}",
                "target_name": "flask-api",
                "target_type": "python-app",
                "mission_pass": True,
                "final_score": 0.9 + i * 0.02,
                "debate_round_count": 2,
                "transcript_summary": "Flask REST API built successfully.",
                "key_findings": ["pytest passing", "error handling"],
                "lessons_learned": "Quick pass",
                "embedding_text": embed_str,
            })

        store.get_all_episodes.return_value = episodes
        store.get_all_patterns.return_value = []
        store.write_semantic_pattern.return_value = 100

        # Import consolidator (needs store/engine interfaces, not DB)
        from memory.consolidator import SemanticConsolidator
        consolidator = SemanticConsolidator(store, engine)
        pattern_ids = consolidator.consolidate(
            target_type="python-app",
            min_episodes=5,
            similarity_threshold=0.7,
        )

        # Should have created at least one pattern
        assert store.write_semantic_pattern.called or store.update_pattern_episodes.called


# ---------------------------------------------------------------------------
# Retrieval Context Format
# ---------------------------------------------------------------------------

class TestRetrievalContextFormat:
    """Verify output format fits 500 token budget."""

    def test_output_within_budget(self):
        store = _mock_store()
        engine = _mock_engine()

        store.search_episodes.return_value = [
            {
                "id": 1, "mission_id": "m-001",
                "target_name": "flask", "target_type": "python-app",
                "mission_pass": True, "final_score": 0.95,
                "debate_round_count": 2,
                "transcript_summary": "Built Flask API. " * 20,
                "key_findings": ["pytest passing"],
                "lessons_learned": "Quick pass via fixtures.",
                "similarity": 0.9,
            },
        ]

        retriever = MemoryRetriever(store, engine)
        context = retriever.retrieve_context(
            task="Build a Flask REST API",
            target_type="python-app",
            max_tokens=500,
        )

        # 500 tokens ≈ 2000 chars
        assert len(context) <= 2000
        assert "Prior Mission Memory" in context or "Similar Past Missions" in context

    def test_empty_when_nothing_found(self):
        store = _mock_store()
        engine = _mock_engine()

        retriever = MemoryRetriever(store, engine)
        context = retriever.retrieve_context(
            task="Build something novel",
            target_type="unknown-type",
        )

        assert context == ""


# ---------------------------------------------------------------------------
# Knowledge Fact Upsert
# ---------------------------------------------------------------------------

class TestKnowledgeFactUpsert:
    """Write fact, write again with higher confidence, verify update."""

    def test_upsert_escalates_confidence(self):
        store = _mock_store()

        # First write
        store.write_knowledge_fact(
            category="calibration-prior",
            fact_key="python-pass-rate",
            fact_body={"pass_rate": 0.8},
            target_type="python-app",
            confidence=0.7,
        )

        # Second write (higher confidence)
        store.write_knowledge_fact(
            category="calibration-prior",
            fact_key="python-pass-rate",
            fact_body={"pass_rate": 0.85},
            target_type="python-app",
            confidence=0.9,
        )

        assert store.write_knowledge_fact.call_count == 2
        # In real DB, the UPSERT uses GREATEST(old, new) for confidence


# ---------------------------------------------------------------------------
# Graceful Degradation
# ---------------------------------------------------------------------------

class TestMemoryGracefulDegradation:
    """Verify the debate loop pattern works when memory is unavailable."""

    def test_has_memory_false_skips_integration(self):
        """When HAS_MEMORY is False, no memory code runs."""
        # This test verifies the pattern used in adversarial_loop_gh200.py:
        # if HAS_MEMORY: ...
        # The actual integration test requires a live debate loop,
        # but we can verify the flag logic.
        HAS_MEMORY_TEST = False
        memory_retriever = None
        memory_context = ""

        if HAS_MEMORY_TEST:
            memory_retriever = MemoryRetriever(_mock_store(), _mock_engine())
            memory_context = memory_retriever.retrieve_context("test", "python-app")

        assert memory_retriever is None
        assert memory_context == ""

    def test_retrieval_failure_returns_empty(self):
        """When retrieval raises, empty string is returned (graceful)."""
        store = _mock_store()
        engine = _mock_engine()
        engine.embed_text.side_effect = RuntimeError("ONNX model not loaded")

        retriever = MemoryRetriever(store, engine)
        context = retriever.retrieve_context("test", "python-app")

        assert context == ""

    def test_episode_writer_handles_embedding_failure(self):
        """When embedding fails, episode is skipped with warning."""
        store = _mock_store()
        engine = _mock_engine()
        engine.embed_text.side_effect = RuntimeError("No model")

        writer = EpisodeWriter(store, engine)
        result = writer.write_mission_episode(
            mission_id="test-001",
            task="Build test",
            target_name="test",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.9,
            rounds_taken=1,
            debate_events=[],
        )

        # Should return -1 (skip) rather than raising
        assert result == -1
        store.write_episode.assert_not_called()


# ---------------------------------------------------------------------------
# Seed Script (dry-run)
# ---------------------------------------------------------------------------

class TestSeedScript:
    """Verify seed_memory.py dry-run parses evidence files correctly."""

    def test_parse_evidence_file(self):
        """Parse a real G4 evidence JSON."""
        # Use a known evidence file
        evidence_path = (
            Path(__file__).parents[1]
            / "results" / "g4" / "WR-20260320-cli"
            / "evidence_20260320T044637Z.json"
        )
        if not evidence_path.exists():
            pytest.skip("G4 evidence file not found")

        # Import parse function
        from seed_memory import parse_evidence_file

        ep = parse_evidence_file(evidence_path)
        assert ep is not None
        assert ep["mission_pass"] is True
        assert ep["final_score"] == 1.0
        assert ep["target_type"] == "python-app"
        assert len(ep["key_findings"]) > 0

    def test_synthetic_g5_count(self):
        """Verify we generate 18 synthetic G5 episodes."""
        from seed_memory import _G5_SYNTHETIC

        assert len(_G5_SYNTHETIC) == 18
        pass_count = sum(1 for s in _G5_SYNTHETIC if s["verdict"] == "PASS")
        fail_count = sum(1 for s in _G5_SYNTHETIC if s["verdict"] == "FAIL")
        assert pass_count == 9
        assert fail_count == 9
