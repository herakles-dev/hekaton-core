"""Memory retrieval and prompt-injection formatter for Hekaton War Room.

Retrieves relevant context from all 4 memory tiers and formats it as a
string block suitable for prepending to Sapper or Auditor system prompts.

Usage::

    retriever = MemoryRetriever(store, engine)
    context = retriever.retrieve_context(
        task="Build a Flask REST API with JWT auth",
        target_type="python-app",
        persona="sapper",
        max_tokens=500,
    )
    # Inject `context` into the persona's system prompt before the mission.

    # After mission completes, update pattern usage counts:
    store.update_pattern_usage(retriever.get_retrieved_pattern_ids())
"""

from __future__ import annotations

import json
import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

# Control-character regex: strips anything below 0x20 except tab/newline/CR.
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sanitize(text: str) -> str:
    """Strip control characters from retrieved text.

    Prevents prompt-injection via malformed stored content.  Preserves
    printable ASCII, tabs (\\t), newlines (\\n) and carriage returns (\\r).
    """
    if not isinstance(text, str):
        return str(text)
    return _CTRL_RE.sub("", text)


def _truncate(text: str, max_chars: int) -> str:
    """Hard-truncate a string, appending '...' if cut."""
    if len(text) <= max_chars:
        return text
    return text[:max_chars - 3] + "..."


class MemoryRetriever:
    """Retrieves relevant memory and formats it for persona prompt injection.

    Queries all 6 memory tiers in priority order and builds a Markdown-formatted
    context block within a token budget:
      Tier 1 — Episodic (past mission outcomes)
      Tier 2 — Semantic (consolidated patterns)
      Tier 3 — Procedural (playbook templates)
      Tier 4 — Resource/Athenaeum (external research, if available)
      Tier 5 — Knowledge (calibration facts)
      Tier 6 — Project (file deps, decisions, load-bearing files)

    Args:
        store:  A :class:`~memory.store.MemoryStore` instance (live or mock).
        engine: An :class:`~memory.embedding.EmbeddingEngine` instance for
                computing query embeddings.
        athenaeum_bridge: Optional AthenaeumBridge for Tier 4 search.
        project_store: Optional ProjectStore for Tier 6 context.
    """

    def __init__(self, store, engine, athenaeum_bridge=None, project_store=None) -> None:
        self._store = store
        self._engine = engine
        self._athenaeum = athenaeum_bridge
        self._project_store = project_store
        self._last_pattern_ids: list[int] = []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def retrieve_context(
        self,
        task: str,
        target_type: str,
        persona: str = "sapper",
        max_tokens: int = 500,
        **kwargs,
    ) -> str:
        """Retrieve relevant memory context for prompt injection.

        Args:
            task:        The mission task/goal text.
            target_type: Target classification (e.g. 'python-app').
            persona:     Which persona receives this context.
                         ``"sapper"`` queries sapper-prompt playbooks;
                         ``"auditor"`` queries auditor-prompt playbooks.
            max_tokens:  Budget in approximate tokens (4 chars ~= 1 token).

        Returns:
            Formatted Markdown context string, or empty string if nothing
            was retrieved from any tier.
        """
        self._last_pattern_ids = []
        max_chars = max_tokens * 4

        # --- Step 1: embed the task query ---------------------------------
        embedding = self._safe_embed(task)
        if embedding is None:
            logger.warning(
                "retrieve_context: embedding failed for task=%r — "
                "returning empty context",
                task[:80],
            )
            return ""

        # --- Step 2: query each tier independently ------------------------
        episodes = self._safe_search_episodes(embedding, target_type)
        patterns = self._safe_search_semantic(embedding, target_type)
        facts = self._safe_get_knowledge_facts(target_type)
        playbooks = self._safe_get_playbooks(persona, target_type)

        # Track retrieved pattern IDs for post-mission usage update.
        self._last_pattern_ids = [p["id"] for p in patterns if "id" in p]

        # --- Step 3: Tier 4 (Athenaeum) — external research ----------------
        athenaeum_results = self._safe_search_athenaeum(task)

        # --- Step 4: Tier 6 (Project) — file deps, decisions, load-bearing
        project_context = self._safe_get_project_context(
            kwargs.get("project_id", "")
        ) if kwargs.get("project_id") else ""

        # --- Step 5: bail out early if every tier returned nothing --------
        if (not episodes and not patterns and not facts and not playbooks
                and not athenaeum_results and not project_context):
            return ""

        # --- Step 6: build formatted sections within budget ---------------
        sections: list[str] = []
        remaining = max_chars

        # Priority 0: project context (load-bearing warnings first!)
        if project_context:
            proj_block = _truncate(project_context, min(remaining // 3, 600))
            sections.append(proj_block)
            remaining -= len(proj_block)

        # Priority 1: episodic episodes
        ep_block, remaining = self._format_episodes(episodes, remaining)
        if ep_block:
            sections.append(ep_block)

        # Priority 2: semantic patterns
        pat_block, remaining = self._format_patterns(patterns, remaining)
        if pat_block:
            sections.append(pat_block)

        # Priority 3: knowledge facts
        fact_block, remaining = self._format_facts(facts, remaining)
        if fact_block:
            sections.append(fact_block)

        # Priority 4: playbooks
        pb_block, remaining = self._format_playbooks(playbooks, remaining)
        if pb_block:
            sections.append(pb_block)

        # Priority 5: Athenaeum research (fills remaining budget)
        if athenaeum_results and remaining > 100:
            ath_block = self._format_athenaeum(athenaeum_results, remaining)
            if ath_block:
                sections.append(ath_block)

        if not sections:
            return ""

        header = "## Prior Mission Memory (auto-retrieved)\n"
        return header + "\n".join(sections)

    def get_retrieved_pattern_ids(self) -> list[int]:
        """Return IDs of semantic patterns retrieved in the last call.

        Use this to update usage counts after the mission completes::

            store.update_pattern_usage(retriever.get_retrieved_pattern_ids())
        """
        return list(self._last_pattern_ids)

    # ------------------------------------------------------------------
    # Safe tier wrappers (log + continue on failure)
    # ------------------------------------------------------------------

    def _safe_embed(self, text: str) -> Optional[list[float]]:
        try:
            return self._engine.embed_text(text)
        except Exception as exc:
            logger.warning("MemoryRetriever: embed_text failed: %s", exc)
            return None

    def _safe_search_episodes(
        self, embedding: list[float], target_type: str
    ) -> list[dict]:
        try:
            return self._store.search_episodes(
                embedding,
                target_type=target_type,
                limit=3,
                min_similarity=0.5,
                pass_only=True,
            )
        except Exception as exc:
            logger.warning("MemoryRetriever: search_episodes failed: %s", exc)
            return []

    def _safe_search_semantic(
        self, embedding: list[float], target_type: str
    ) -> list[dict]:
        try:
            return self._store.search_semantic(
                embedding,
                target_type=target_type,
                limit=2,
            )
        except Exception as exc:
            logger.warning("MemoryRetriever: search_semantic failed: %s", exc)
            return []

    def _safe_get_knowledge_facts(self, target_type: str) -> list[dict]:
        try:
            return self._store.get_knowledge_facts(
                target_type=target_type,
                category="calibration-prior",
            )
        except Exception as exc:
            logger.warning("MemoryRetriever: get_knowledge_facts failed: %s", exc)
            return []

    def _safe_get_playbooks(self, persona: str, target_type: str) -> list[dict]:
        category = "sapper-prompt" if persona == "sapper" else "auditor-prompt"
        try:
            return self._store.get_playbooks(
                category=category,
                target_type=target_type,
            )
        except Exception as exc:
            logger.warning("MemoryRetriever: get_playbooks failed: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Section formatters — each returns (block_str, remaining_chars)
    # A returned block_str of "" means the section was empty or budget
    # was already exhausted before this section.
    # ------------------------------------------------------------------

    def _format_episodes(
        self, episodes: list[dict], remaining: int
    ) -> tuple[str, int]:
        if not episodes or remaining <= 0:
            return "", remaining

        lines: list[str] = ["### Similar Past Missions"]
        budget = remaining - len(lines[0]) - 1  # account for header + newline

        for ep in episodes:
            if budget <= 0:
                break

            mission_id = _sanitize(str(ep.get("mission_id", "unknown")))
            target_type = _sanitize(str(ep.get("target_type", "unknown")))
            verdict = "PASS" if ep.get("mission_pass") else "FAIL"
            score = ep.get("final_score")
            score_str = f"{score:.2f}" if score is not None else "n/a"

            raw_summary = _sanitize(str(ep.get("transcript_summary") or ""))
            raw_lessons = _sanitize(str(ep.get("lessons_learned") or ""))

            summary_short = _truncate(raw_summary, 150)
            lessons_short = _truncate(raw_lessons, 100)

            line = (
                f"- Mission {mission_id} ({target_type}, {verdict}, "
                f"score {score_str}): {summary_short}"
            )
            if raw_lessons:
                line += f"\n  Lessons: {lessons_short}"

            if len(line) + 1 > budget:
                # Truncate this entry and stop the section.
                line = _truncate(line, budget - 1)
                lines.append(line)
                budget -= len(line) + 1
                break

            lines.append(line)
            budget -= len(line) + 1

        block = "\n".join(lines) + "\n"
        cost = remaining - budget
        return block, remaining - cost

    def _format_patterns(
        self, patterns: list[dict], remaining: int
    ) -> tuple[str, int]:
        if not patterns or remaining <= 0:
            return "", remaining

        lines: list[str] = ["### Known Patterns"]
        budget = remaining - len(lines[0]) - 1

        for pat in patterns:
            if budget <= 0:
                break

            label = _sanitize(str(pat.get("label", "unknown")))
            desc = _sanitize(str(pat.get("description") or ""))
            desc_short = _truncate(desc, 200)

            line = f"- {label}: {desc_short}"

            if len(line) + 1 > budget:
                line = _truncate(line, budget - 1)
                lines.append(line)
                budget -= len(line) + 1
                break

            lines.append(line)
            budget -= len(line) + 1

        block = "\n".join(lines) + "\n"
        cost = remaining - budget
        return block, remaining - cost

    def _format_facts(
        self, facts: list[dict], remaining: int
    ) -> tuple[str, int]:
        if not facts or remaining <= 0:
            return "", remaining

        lines: list[str] = ["### Calibration Data"]
        budget = remaining - len(lines[0]) - 1

        for fact in facts:
            if budget <= 0:
                break

            fact_key = _sanitize(str(fact.get("fact_key", "unknown")))
            fact_body = fact.get("fact_body")

            # Produce a compact JSON summary of the body.
            try:
                if isinstance(fact_body, str):
                    body_obj = json.loads(fact_body)
                elif isinstance(fact_body, dict):
                    body_obj = fact_body
                else:
                    body_obj = {"value": str(fact_body)}
                body_summary = json.dumps(body_obj, separators=(",", ":"))
            except Exception:
                logger.debug("fact body JSON parse failed, using string fallback", exc_info=True)
                body_summary = _sanitize(str(fact_body))

            body_summary = _sanitize(body_summary)
            line = f"- {fact_key}: {body_summary}"

            if len(line) + 1 > budget:
                line = _truncate(line, budget - 1)
                lines.append(line)
                budget -= len(line) + 1
                break

            lines.append(line)
            budget -= len(line) + 1

        block = "\n".join(lines) + "\n"
        cost = remaining - budget
        return block, remaining - cost

    def _format_playbooks(
        self, playbooks: list[dict], remaining: int
    ) -> tuple[str, int]:
        if not playbooks or remaining <= 0:
            return "", remaining

        lines: list[str] = ["### Recommended Approach"]
        budget = remaining - len(lines[0]) - 1

        for pb in playbooks:
            if budget <= 0:
                break

            template = _sanitize(str(pb.get("template_body") or ""))
            template_short = _truncate(template, 200)

            pass_rate = pb.get("pass_rate")
            if pass_rate is not None:
                try:
                    rate_str = f" (pass rate: {float(pass_rate):.0%})"
                except (TypeError, ValueError):
                    rate_str = ""
            else:
                rate_str = ""

            line = f"- {template_short}{rate_str}"

            if len(line) + 1 > budget:
                line = _truncate(line, budget - 1)
                lines.append(line)
                budget -= len(line) + 1
                break

            lines.append(line)
            budget -= len(line) + 1

        block = "\n".join(lines) + "\n"
        cost = remaining - budget
        return block, remaining - cost

    # ------------------------------------------------------------------
    # Tier 4: Athenaeum (external research library)
    # ------------------------------------------------------------------

    def _safe_search_athenaeum(self, task: str) -> list[dict]:
        """Search Athenaeum for relevant documentation (Tier 4)."""
        if self._athenaeum is None:
            return []
        try:
            if hasattr(self._athenaeum, "search_as_context"):
                results = self._athenaeum.search_as_context(task, limit=3)
                if isinstance(results, str):
                    return [{"text": results}] if results.strip() else []
                return results if isinstance(results, list) else []
            elif hasattr(self._athenaeum, "search"):
                return self._athenaeum.search(task, limit=3, mode="hybrid")
            return []
        except Exception as exc:
            logger.warning("MemoryRetriever: Athenaeum search failed: %s", exc)
            return []

    def _format_athenaeum(self, results: list[dict], remaining: int) -> str:
        """Format Athenaeum search results."""
        if not results or remaining <= 0:
            return ""

        lines = ["### Research Library (Athenaeum)"]
        budget = remaining - len(lines[0]) - 1

        for r in results:
            if budget <= 0:
                break
            text = r.get("text", r.get("snippet", r.get("content", "")))
            if not text:
                continue
            text = _sanitize(str(text))
            line = f"- {_truncate(text, min(200, budget - 3))}"
            lines.append(line)
            budget -= len(line) + 1

        return "\n".join(lines) + "\n" if len(lines) > 1 else ""

    # ------------------------------------------------------------------
    # Tier 6: Project Memory (persistent project context)
    # ------------------------------------------------------------------

    def _safe_get_project_context(self, project_id: str) -> str:
        """Get project-level context: files, deps, decisions, load-bearing (Tier 6)."""
        if not self._project_store or not project_id:
            return ""
        try:
            return self._project_store.get_project_context(project_id, max_tokens=150)
        except Exception as exc:
            logger.warning("MemoryRetriever: project_store failed: %s", exc)
            return ""
