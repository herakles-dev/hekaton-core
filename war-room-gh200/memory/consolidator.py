"""Semantic consolidator for Hekaton 6-tier memory.

Clusters episodic memories into semantic patterns using greedy cosine
similarity grouping.  No LLM calls — purely template-based at Gate G7.

Algorithm summary:
  1. Fetch all episodes (optionally filtered by target_type).
  2. Parse stored pgvector text embeddings into a numpy array.
  3. Compute pairwise cosine similarity (embeddings are L2-normalised,
     so similarity = dot product).
  4. Greedy clustering: iterate unclustered episodes; collect all
     episodes with similarity >= threshold.  Form a cluster when
     group size >= min_episodes.
  5. For each cluster decide create-vs-update:
     - If an active pattern already covers >50% of the cluster IDs,
       call update_pattern_episodes().
     - Otherwise call write_semantic_pattern().
  6. Pattern metadata is synthesised from cluster statistics — no LLM.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)


class SemanticConsolidator:
    """Template-based episodic → semantic consolidation engine.

    Args:
        store:            MemoryStore instance (live or mock).
        embedding_engine: EmbeddingEngine instance — used only when a
                          cluster needs a fresh embedding for an
                          updated pattern description.  Pass None to
                          skip re-embedding (the mean cluster embedding
                          is used directly in that case).
    """

    def __init__(self, store, embedding_engine) -> None:
        self._store = store
        self._engine = embedding_engine

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def consolidate_check(self, target_type: Optional[str] = None) -> bool:
        """Quick check: does any target_type have ≥5 unconsolidated episodes?

        An episode is 'unconsolidated' if its ID does not appear in any
        active semantic pattern's source_episode_ids.

        Args:
            target_type: Optional filter; when supplied the check is
                         scoped to episodes of that type only.

        Returns:
            True  — at least 5 unconsolidated episodes exist.
            False — fewer than 5 unconsolidated episodes exist.
        """
        episodes = self._store.get_all_episodes(target_type)
        if not episodes:
            return False

        episode_ids = {ep["id"] for ep in episodes}

        # Collect all episode IDs already claimed by active patterns.
        patterns = self._store.get_all_patterns(active_only=True)
        consolidated_ids: set[int] = set()
        for pattern in patterns:
            raw = pattern.get("source_episode_ids") or []
            # source_episode_ids may be a Python list (psycopg2 JSONB) or a
            # string when the cursor returns it as JSON text.
            if isinstance(raw, str):
                import json as _json
                raw = _json.loads(raw)
            consolidated_ids.update(int(i) for i in raw)

        unconsolidated = episode_ids - consolidated_ids
        return len(unconsolidated) >= 5

    def consolidate(
        self,
        target_type: Optional[str] = None,
        min_episodes: int = 5,
        similarity_threshold: float = 0.7,
    ) -> list[int]:
        """Run consolidation. Returns list of new/updated pattern IDs.

        Args:
            target_type:          Optional target-type scope.
            min_episodes:         Minimum cluster size to form a pattern.
            similarity_threshold: Cosine similarity threshold (0–1).

        Returns:
            List of pattern IDs that were created or updated.
        """
        # ------------------------------------------------------------------
        # Step 1: Fetch episodes with embeddings
        # ------------------------------------------------------------------
        episodes = self._store.get_all_episodes(
            target_type, include_embeddings=True
        )
        if not episodes:
            logger.debug("consolidate: no episodes found (target_type=%s)", target_type)
            return []

        # ------------------------------------------------------------------
        # Step 2: Parse embeddings
        # ------------------------------------------------------------------
        valid_episodes: list[dict] = []
        raw_embeddings: list[np.ndarray] = []

        for ep in episodes:
            text = ep.get("embedding_text")
            if not text:
                logger.warning(
                    "Episode %s has no embedding_text — skipping", ep.get("id")
                )
                continue
            try:
                vec = _parse_embedding(text)
                valid_episodes.append(ep)
                raw_embeddings.append(vec)
            except Exception as exc:
                logger.warning(
                    "Episode %s: failed to parse embedding (%s) — skipping",
                    ep.get("id"), exc,
                )

        if not valid_episodes:
            logger.debug("consolidate: no episodes with valid embeddings")
            return []

        # ------------------------------------------------------------------
        # Step 3: Build embedding matrix (N x 384), already L2-normalised
        # ------------------------------------------------------------------
        emb_matrix = np.stack(raw_embeddings, axis=0).astype(np.float32)

        # Re-normalise defensively in case stored values drifted slightly.
        norms = np.linalg.norm(emb_matrix, axis=1, keepdims=True)
        norms = np.where(norms == 0.0, 1.0, norms)
        emb_matrix = emb_matrix / norms

        # ------------------------------------------------------------------
        # Step 4: Pairwise cosine similarity (dot product of unit vectors)
        # ------------------------------------------------------------------
        sims = emb_matrix @ emb_matrix.T  # shape (N, N)

        # ------------------------------------------------------------------
        # Step 5: Greedy clustering
        # ------------------------------------------------------------------
        n = len(valid_episodes)
        assigned = [False] * n
        clusters: list[list[int]] = []  # list of index lists into valid_episodes

        for i in range(n):
            if assigned[i]:
                continue
            # Find all episodes similar enough to episode i.
            group = [
                j for j in range(n)
                if not assigned[j] and float(sims[i, j]) >= similarity_threshold
            ]
            if len(group) >= min_episodes:
                clusters.append(group)
                for j in group:
                    assigned[j] = True

        if not clusters:
            logger.debug(
                "consolidate: no cluster of size >= %d found (threshold=%.2f)",
                min_episodes, similarity_threshold,
            )
            return []

        logger.info(
            "consolidate: formed %d cluster(s) from %d episodes",
            len(clusters), n,
        )

        # ------------------------------------------------------------------
        # Step 6: Load active patterns for create-vs-update decision
        # ------------------------------------------------------------------
        existing_patterns = self._store.get_all_patterns(active_only=True)

        pattern_episode_sets: list[tuple[int, set[int]]] = []
        for p in existing_patterns:
            raw = p.get("source_episode_ids") or []
            if isinstance(raw, str):
                import json as _json
                raw = _json.loads(raw)
            pattern_episode_sets.append(
                (int(p["id"]), {int(x) for x in raw})
            )

        # ------------------------------------------------------------------
        # Process each cluster
        # ------------------------------------------------------------------
        result_ids: list[int] = []

        for cluster_indices in clusters:
            cluster_eps = [valid_episodes[i] for i in cluster_indices]
            cluster_embs = emb_matrix[cluster_indices]  # shape (k, 384)
            cluster_episode_ids = [ep["id"] for ep in cluster_eps]

            # ---- (a) Create vs update decision ---------------------------
            cluster_id_set = set(cluster_episode_ids)
            matched_pattern_id: Optional[int] = None

            for pattern_id, pattern_ep_set in pattern_episode_sets:
                if len(pattern_ep_set) == 0:
                    continue
                overlap = len(cluster_id_set & pattern_ep_set)
                if overlap / len(pattern_ep_set) > 0.5:
                    matched_pattern_id = pattern_id
                    break

            # ---- (b) Generate label and description from cluster ---------
            label, description = _synthesise_metadata(cluster_eps)

            # ---- (c) Compute mean embedding (L2-normalised) --------------
            mean_emb = cluster_embs.mean(axis=0)
            norm = float(np.linalg.norm(mean_emb))
            if norm > 0.0:
                mean_emb = mean_emb / norm
            pattern_embedding = mean_emb.tolist()

            # ---- (d) effectiveness_score = pass rate ---------------------
            pass_count = sum(1 for ep in cluster_eps if ep.get("mission_pass"))
            effectiveness_score = pass_count / len(cluster_eps)

            # ---- (e) applicable_target_types from cluster ----------------
            applicable_types = list(
                {ep["target_type"] for ep in cluster_eps if ep.get("target_type")}
            )

            # ---- Write or update -----------------------------------------
            if matched_pattern_id is not None:
                logger.info(
                    "consolidate: updating pattern %d with %d new episodes",
                    matched_pattern_id, len(cluster_episode_ids),
                )
                self._store.update_pattern_episodes(
                    pattern_id=matched_pattern_id,
                    new_episode_ids=cluster_episode_ids,
                    effectiveness_score=effectiveness_score,
                )
                result_ids.append(matched_pattern_id)
            else:
                logger.info(
                    "consolidate: creating new pattern — label=%r, size=%d",
                    label, len(cluster_episode_ids),
                )
                pid = self._store.write_semantic_pattern(
                    label=label,
                    description=description,
                    applicable_target_types=applicable_types,
                    source_episode_ids=cluster_episode_ids,
                    embedding=pattern_embedding,
                    effectiveness_score=effectiveness_score,
                )
                result_ids.append(pid)

        return result_ids


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _parse_embedding(text: str) -> np.ndarray:
    """Parse a pgvector text embedding into a numpy array.

    pgvector stores vectors as '[0.1,0.2,...]'.

    Args:
        text: pgvector text representation.

    Returns:
        numpy array of shape (384,) dtype float32.

    Raises:
        ValueError: If the text cannot be parsed.
    """
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    values = [float(v) for v in text.split(",")]
    return np.array(values, dtype=np.float32)


def _synthesise_metadata(cluster_eps: list[dict]) -> tuple[str, str]:
    """Generate a label and description string from cluster statistics.

    No LLM is called — purely statistical.

    Args:
        cluster_eps: List of episode dicts in the cluster.

    Returns:
        (label, description) tuple.
    """
    # Most common target_type.
    type_counts: Counter = Counter(
        ep["target_type"] for ep in cluster_eps if ep.get("target_type")
    )
    dominant_type = type_counts.most_common(1)[0][0] if type_counts else "unknown"

    # Top 3 key findings by frequency.
    finding_counts: Counter = Counter()
    for ep in cluster_eps:
        findings = ep.get("key_findings") or []
        if isinstance(findings, str):
            import json as _json
            try:
                findings = _json.loads(findings)
            except Exception:
                logger.debug("key_findings JSON parse failed, treating as single string", exc_info=True)
                findings = [findings]
        for f in findings:
            finding_counts[str(f)] += 1

    top_findings = [f for f, _ in finding_counts.most_common(3)]

    # Pass rate and average rounds.
    pass_count = sum(1 for ep in cluster_eps if ep.get("mission_pass"))
    pass_rate = pass_count / len(cluster_eps)

    rounds_list = [
        ep["debate_round_count"]
        for ep in cluster_eps
        if ep.get("debate_round_count") is not None
    ]
    avg_rounds = sum(rounds_list) / len(rounds_list) if rounds_list else 0.0

    # Distinct target types in cluster for description.
    all_types = ", ".join(sorted(type_counts.keys())) or dominant_type

    # Label.
    top_finding_str = top_findings[0] if top_findings else "no common findings"
    label = f"{dominant_type}: {top_finding_str}"[:120]

    # Description using the template from the spec.
    top_findings_str = (
        ", ".join(f'"{f}"' for f in top_findings)
        if top_findings
        else "(none)"
    )
    description = (
        f"Pattern from {len(cluster_eps)} missions ({all_types}). "
        f"Common findings: {top_findings_str}. "
        f"Pass rate: {pass_count}/{len(cluster_eps)} ({pass_rate:.0%}). "
        f"Avg rounds: {avg_rounds:.1f}."
    )

    return label, description
