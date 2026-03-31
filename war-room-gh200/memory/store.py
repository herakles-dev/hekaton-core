"""Memory store for Hekaton 6-tier memory system.

Read/write API for all 4 PostgreSQL-backed memory tiers:
  Tier 1 — Episodic (memory_episodes)
  Tier 2 — Semantic (memory_semantic_patterns)
  Tier 3 — Procedural (memory_procedural_playbooks)
  Tier 5 — Knowledge (memory_knowledge_facts)

Tiers 0 (Core) and 4 (Resource/Athenaeum) are handled elsewhere.

Uses psycopg2 with pgvector <=> cosine distance operator.
All vectors are 384-dimensional (all-MiniLM-L6-v2).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import psycopg2
from psycopg2.extras import Json

logger = logging.getLogger(__name__)

# Default connection string matches docker-compose.yml
_DEFAULT_DB_URL = "postgresql://hekaton@localhost:5470/hekaton"


def _vec_literal(vec: list[float]) -> str:
    """Convert a Python float list to pgvector literal format: '[0.1,0.2,...]'."""
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


class MemoryStore:
    """Read/write API for Hekaton's 4 PostgreSQL-backed memory tiers.

    Connection is lazy-initialized and autocommit. Follows the same
    pattern as MissionTracker and SitrepPipeline.

    Usage::

        store = MemoryStore()
        eid = store.write_episode(...)
        results = store.search_episodes(query_vec, target_type="python-app")
        store.close()
    """

    def __init__(self, database_url: str = _DEFAULT_DB_URL) -> None:
        self.database_url = database_url
        self._conn = None

    @property
    def conn(self):
        """Lazy database connection with autocommit and liveness check."""
        if self._conn is None or self._conn.closed:
            self._reconnect()
        else:
            # Test connection liveness (handles silent TCP resets)
            try:
                self._conn.cursor().execute("SELECT 1")
            except Exception:
                self._reconnect()
        return self._conn

    def _reconnect(self) -> None:
        """Close any stale connection and re-establish with autocommit."""
        try:
            if self._conn and not self._conn.closed:
                self._conn.close()
        except Exception:
            pass
        self._conn = psycopg2.connect(self.database_url)
        self._conn.autocommit = True

    # ------------------------------------------------------------------
    # Tier 1: Episodic Memory
    # ------------------------------------------------------------------

    def write_episode(
        self,
        mission_id: str,
        target_name: str,
        target_type: str,
        mission_pass: bool,
        final_score: Optional[float],
        debate_round_count: int,
        transcript_summary: str,
        key_findings: list[str],
        lessons_learned: Optional[str],
        embedding: list[float],
    ) -> int:
        """Write a new episodic memory entry.

        Args:
            mission_id: FK to missions table.
            target_name: Human-readable target name.
            target_type: Target classification (e.g., 'python-app').
            mission_pass: True if Auditor issued final PASS.
            final_score: Auditor confidence 0.0–1.0.
            debate_round_count: Total debate rounds.
            transcript_summary: Compressed Scribe summary.
            key_findings: List of key finding strings.
            lessons_learned: What worked/failed.
            embedding: 384-dim float vector.

        Returns:
            The episode row ID.
        """
        vec = _vec_literal(embedding)
        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO memory_episodes
                   (mission_id, target_name, target_type, mission_pass,
                    final_score, debate_round_count, transcript_summary,
                    key_findings, lessons_learned, embedding)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                   ON CONFLICT DO NOTHING
                   RETURNING id""",
                (
                    mission_id, target_name, target_type, mission_pass,
                    final_score, debate_round_count, transcript_summary,
                    key_findings, lessons_learned, vec,
                ),
            )
            row = cur.fetchone()
            if row is None:
                logger.debug("Episode already exists for mission %s", mission_id)
                return -1
            return row[0]

    def search_episodes(
        self,
        query_embedding: list[float],
        target_type: Optional[str] = None,
        limit: int = 5,
        min_similarity: float = 0.5,
        pass_only: bool = False,
    ) -> list[dict]:
        """Search episodic memory by embedding similarity.

        Uses pgvector cosine distance operator ``<=>``.  Lower distance
        = higher similarity.  Cosine similarity = 1 - cosine_distance.

        Args:
            query_embedding: 384-dim query vector.
            target_type: Optional filter by target type.
            limit: Max results.
            min_similarity: Minimum cosine similarity (0–1).

        Returns:
            List of episode dicts with ``similarity`` field, ordered
            by descending similarity.
        """
        vec = _vec_literal(query_embedding)
        max_distance = 1.0 - min_similarity

        pass_filter = "AND mission_pass = TRUE" if pass_only else ""

        if target_type:
            sql = f"""
                SELECT id, mission_id, target_name, target_type,
                       mission_pass, final_score, debate_round_count,
                       transcript_summary, key_findings, lessons_learned,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM memory_episodes
                WHERE target_type = %s
                  AND (embedding <=> %s::vector) <= %s
                  {pass_filter}
                ORDER BY embedding <=> %s::vector
                LIMIT %s
            """
            params = (vec, target_type, vec, max_distance, vec, limit)
        else:
            sql = f"""
                SELECT id, mission_id, target_name, target_type,
                       mission_pass, final_score, debate_round_count,
                       transcript_summary, key_findings, lessons_learned,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM memory_episodes
                WHERE (embedding <=> %s::vector) <= %s
                  {pass_filter}
                ORDER BY embedding <=> %s::vector
                LIMIT %s
            """
            params = (vec, vec, max_distance, vec, limit)

        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def get_all_episodes(
        self,
        target_type: Optional[str] = None,
        include_embeddings: bool = False,
    ) -> list[dict]:
        """Fetch all episodes, optionally filtered by target type.

        Used by the consolidator to cluster episodes.

        Args:
            target_type: Optional filter.
            include_embeddings: If True, include raw embedding vectors.

        Returns:
            List of episode dicts.
        """
        embed_col = ", embedding::text AS embedding_text" if include_embeddings else ""
        where = "WHERE target_type = %s" if target_type else ""
        params: tuple = (target_type,) if target_type else ()

        sql = f"""
            SELECT id, mission_id, target_name, target_type,
                   mission_pass, final_score, debate_round_count,
                   transcript_summary, key_findings, lessons_learned{embed_col}
            FROM memory_episodes
            {where}
            ORDER BY created_at DESC
        """
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def count_episodes(self, target_type: Optional[str] = None) -> int:
        """Count episodes, optionally filtered by target type."""
        if target_type:
            sql = "SELECT COUNT(*) FROM memory_episodes WHERE target_type = %s"
            params: tuple = (target_type,)
        else:
            sql = "SELECT COUNT(*) FROM memory_episodes"
            params = ()
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()[0]

    # ------------------------------------------------------------------
    # Tier 2: Semantic Memory
    # ------------------------------------------------------------------

    def write_semantic_pattern(
        self,
        label: str,
        description: str,
        applicable_target_types: list[str],
        source_episode_ids: list[int],
        embedding: list[float],
        effectiveness_score: float = 0.0,
    ) -> int:
        """Write a new semantic pattern.

        Args:
            label: Short label for the pattern cluster.
            description: Full description of the abstracted pattern.
            applicable_target_types: List of target types.
            source_episode_ids: IDs of episodes consolidated into this.
            embedding: 384-dim vector over label + description.
            effectiveness_score: Initial score (0.0).

        Returns:
            The pattern row ID.
        """
        vec = _vec_literal(embedding)
        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO memory_semantic_patterns
                   (label, description, applicable_target_types,
                    source_episode_ids, source_episode_count,
                    effectiveness_score, embedding)
                   VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                   RETURNING id""",
                (
                    label, description,
                    Json(applicable_target_types),
                    Json(source_episode_ids),
                    len(source_episode_ids),
                    effectiveness_score, vec,
                ),
            )
            return cur.fetchone()[0]

    def search_semantic(
        self,
        query_embedding: list[float],
        target_type: Optional[str] = None,
        limit: int = 3,
    ) -> list[dict]:
        """Search semantic patterns by embedding similarity.

        Args:
            query_embedding: 384-dim query vector.
            target_type: Optional filter (checks JSONB array containment).
            limit: Max results.

        Returns:
            List of pattern dicts with ``similarity``.
        """
        vec = _vec_literal(query_embedding)

        if target_type:
            sql = """
                SELECT id, label, description, applicable_target_types,
                       source_episode_count, usage_count, effectiveness_score,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM memory_semantic_patterns
                WHERE is_active = TRUE
                  AND applicable_target_types @> %s::jsonb
                ORDER BY embedding <=> %s::vector
                LIMIT %s
            """
            type_json = Json([target_type])
            params = (vec, type_json, vec, limit)
        else:
            sql = """
                SELECT id, label, description, applicable_target_types,
                       source_episode_count, usage_count, effectiveness_score,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM memory_semantic_patterns
                WHERE is_active = TRUE
                ORDER BY embedding <=> %s::vector
                LIMIT %s
            """
            params = (vec, vec, limit)

        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def update_pattern_usage(self, pattern_ids: list[int]) -> None:
        """Increment usage_count and update last_used_at for patterns."""
        if not pattern_ids:
            return
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE memory_semantic_patterns
                   SET usage_count = usage_count + 1,
                       last_used_at = NOW(),
                       updated_at = NOW()
                   WHERE id = ANY(%s)""",
                (pattern_ids,),
            )

    def update_pattern_episodes(
        self,
        pattern_id: int,
        new_episode_ids: list[int],
        effectiveness_score: float,
    ) -> None:
        """Update an existing pattern with new source episodes."""
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE memory_semantic_patterns
                   SET source_episode_ids = (
                       SELECT jsonb_agg(DISTINCT val)
                       FROM (
                           SELECT jsonb_array_elements(source_episode_ids) AS val
                           UNION ALL
                           SELECT jsonb_array_elements(%s::jsonb) AS val
                       ) combined
                   ),
                   source_episode_count = (
                       SELECT COUNT(DISTINCT val)
                       FROM (
                           SELECT jsonb_array_elements(source_episode_ids) AS val
                           UNION ALL
                           SELECT jsonb_array_elements(%s::jsonb) AS val
                       ) combined
                   ),
                   effectiveness_score = %s,
                   updated_at = NOW()
                   WHERE id = %s""",
                (Json(new_episode_ids), Json(new_episode_ids),
                 effectiveness_score, pattern_id),
            )

    def get_all_patterns(self, active_only: bool = True) -> list[dict]:
        """Fetch all semantic patterns."""
        where = "WHERE is_active = TRUE" if active_only else ""
        with self.conn.cursor() as cur:
            cur.execute(f"""
                SELECT id, label, description, applicable_target_types,
                       source_episode_ids, source_episode_count,
                       usage_count, effectiveness_score
                FROM memory_semantic_patterns
                {where}
                ORDER BY effectiveness_score DESC
            """)
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    # ------------------------------------------------------------------
    # Tier 3: Procedural Memory
    # ------------------------------------------------------------------

    def write_playbook(
        self,
        name: str,
        category: str,
        applicable_target_types: list[str],
        template_body: str,
        required_params: Optional[dict] = None,
        source: str = "initial-seed",
        version: str = "1.0.0",
    ) -> int:
        """Write a new procedural playbook.

        Args:
            name: Unique playbook name within category.
            category: e.g., 'sapper-prompt', 'auditor-prompt'.
            applicable_target_types: List of target types.
            template_body: Prompt template with {vars}.
            required_params: Dict of required substitution params.
            source: 'human', 'self-improve-scaffold', 'initial-seed'.
            version: Semantic version string.

        Returns:
            The playbook row ID.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO memory_procedural_playbooks
                   (name, category, applicable_target_types, template_body,
                    required_params, source, version)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (
                    name, category, Json(applicable_target_types),
                    template_body, Json(required_params or {}),
                    source, version,
                ),
            )
            return cur.fetchone()[0]

    def get_playbooks(
        self,
        category: Optional[str] = None,
        target_type: Optional[str] = None,
        active_only: bool = True,
    ) -> list[dict]:
        """Get procedural playbooks filtered by category/target type.

        Args:
            category: Filter by category.
            target_type: Filter by applicable target type.
            active_only: Only return active playbooks.

        Returns:
            List of playbook dicts.
        """
        conditions = []
        params: list = []

        if active_only:
            conditions.append("is_active = TRUE")
        if category:
            conditions.append("category = %s")
            params.append(category)
        if target_type:
            conditions.append("applicable_target_types @> %s::jsonb")
            params.append(Json([target_type]))

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        sql = f"""
            SELECT id, name, category, applicable_target_types,
                   template_body, required_params, version,
                   missions_used, pass_rate, avg_rounds_to_pass, source
            FROM memory_procedural_playbooks
            {where}
            ORDER BY pass_rate DESC NULLS LAST
        """
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def update_playbook_stats(
        self,
        playbook_id: int,
        passed: bool,
        rounds: int,
    ) -> None:
        """Update playbook performance stats after a mission."""
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE memory_procedural_playbooks
                   SET missions_used = missions_used + 1,
                       pass_rate = (
                           COALESCE(pass_rate * missions_used, 0) + %s::int
                       ) / (missions_used + 1)::float,
                       avg_rounds_to_pass = CASE
                           WHEN %s THEN (
                               COALESCE(avg_rounds_to_pass * missions_used, 0) + %s
                           ) / (missions_used + 1)::float
                           ELSE avg_rounds_to_pass
                       END,
                       updated_at = NOW()
                   WHERE id = %s""",
                (int(passed), passed, rounds, playbook_id),
            )

    # ------------------------------------------------------------------
    # Tier 5: Knowledge Memory
    # ------------------------------------------------------------------

    def write_knowledge_fact(
        self,
        category: str,
        fact_key: str,
        fact_body: dict,
        target_type: Optional[str] = None,
        confidence: float = 1.0,
        source_mission_id: Optional[str] = None,
    ) -> int:
        """Write or update a knowledge fact (UPSERT on unique constraint).

        Args:
            category: Fact category (e.g., 'calibration-prior').
            fact_key: Short key (e.g., 'python-flask-pass-rate').
            fact_body: JSONB fact data.
            target_type: Scope (None = global).
            confidence: 0.0–1.0.
            source_mission_id: Optional link to source mission.

        Returns:
            The fact row ID.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO memory_knowledge_facts
                   (target_type, source_mission_id, category, fact_key,
                    fact_body, confidence, observation_count)
                   VALUES (%s, %s, %s, %s, %s, %s, 1)
                   ON CONFLICT ON CONSTRAINT uq_knowledge_fact
                   DO UPDATE SET
                       fact_body = EXCLUDED.fact_body,
                       confidence = GREATEST(
                           memory_knowledge_facts.confidence,
                           EXCLUDED.confidence
                       ),
                       observation_count = memory_knowledge_facts.observation_count + 1,
                       last_observed_at = NOW(),
                       updated_at = NOW(),
                       source_mission_id = COALESCE(
                           EXCLUDED.source_mission_id,
                           memory_knowledge_facts.source_mission_id
                       )
                   RETURNING id""",
                (
                    target_type, source_mission_id, category,
                    fact_key, Json(fact_body), confidence,
                ),
            )
            return cur.fetchone()[0]

    def get_knowledge_facts(
        self,
        target_type: Optional[str] = None,
        category: Optional[str] = None,
        valid_only: bool = True,
    ) -> list[dict]:
        """Get knowledge facts filtered by type/category.

        Args:
            target_type: Filter by target type (None = all).
            category: Filter by category.
            valid_only: Only return valid (non-invalidated) facts.

        Returns:
            List of fact dicts.
        """
        conditions = []
        params: list = []

        if valid_only:
            conditions.append("is_valid = TRUE")
        if target_type:
            conditions.append("(target_type = %s OR target_type IS NULL)")
            params.append(target_type)
        if category:
            conditions.append("category = %s")
            params.append(category)

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        sql = f"""
            SELECT id, target_type, source_mission_id, category,
                   fact_key, fact_body, confidence, observation_count,
                   last_observed_at
            FROM memory_knowledge_facts
            {where}
            ORDER BY confidence DESC, observation_count DESC
        """
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    # ------------------------------------------------------------------
    # Tier health / stats
    # ------------------------------------------------------------------

    def tier_stats(self) -> dict:
        """Get counts for all memory tiers."""
        stats = {}
        queries = {
            "episodes": "SELECT COUNT(*) FROM memory_episodes",
            "episodes_pass": "SELECT COUNT(*) FROM memory_episodes WHERE mission_pass = TRUE",
            "semantic_patterns": "SELECT COUNT(*) FROM memory_semantic_patterns WHERE is_active = TRUE",
            "playbooks": "SELECT COUNT(*) FROM memory_procedural_playbooks WHERE is_active = TRUE",
            "knowledge_facts": "SELECT COUNT(*) FROM memory_knowledge_facts WHERE is_valid = TRUE",
        }
        with self.conn.cursor() as cur:
            for key, sql in queries.items():
                try:
                    cur.execute(sql)
                    stats[key] = cur.fetchone()[0]
                except Exception:
                    logger.warning("tier_stats query failed for key '%s'", key)
                    stats[key] = -1
        return stats

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Close the database connection."""
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
