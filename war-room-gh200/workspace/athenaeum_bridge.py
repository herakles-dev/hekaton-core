"""
athenaeum_bridge.py — Knowledge persistence via Athenaeum API.

Integrates War Room with Athenaeum for:
  1. Pre-mission knowledge retrieval (Architect/Sapper context enrichment)
  2. Post-mission knowledge ingestion (Scribe findings → searchable library)

Uses Athenaeum programmatic API only. NEVER /chat endpoint.

Usage:
    bridge = AthenaeumBridge()
    # Before mission: enrich context
    context = await bridge.search("Flask REST API authentication patterns", limit=5)
    # After mission: persist findings
    await bridge.ingest_findings(mission_id, findings, artifact)
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    import aiohttp
except ImportError:
    aiohttp = None  # type: ignore

logger = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────

_ATHENAEUM_URL = os.environ.get("HEKATON_ATHENAEUM_URL", "http://localhost:8140")
_LIBRARY_ID = int(os.environ.get("HEKATON_ATHENAEUM_LIBRARY", "113"))
_USER_HEADER = os.environ.get("HEKATON_ATHENAEUM_USER", "user@your-domain.example.com")


@dataclass
class SearchResult:
    """A single search result from Athenaeum."""
    document_title: str
    text: str
    score: float
    document_id: int


class AthenaeumBridge:
    """Programmatic interface to Athenaeum research library."""

    def __init__(
        self,
        base_url: str = _ATHENAEUM_URL,
        library_id: int = _LIBRARY_ID,
    ):
        self.base_url = base_url.rstrip("/")
        self.library_id = library_id
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if aiohttp is None:
            raise RuntimeError("aiohttp required for Athenaeum bridge")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    # ── Search (pre-mission context enrichment) ───────────────────────────────

    async def search(
        self,
        query: str,
        limit: int = 5,
        mode: str = "hybrid",
    ) -> list[SearchResult]:
        """Search Athenaeum for relevant knowledge.

        Args:
            query: Natural language search query
            limit: Max results (default 5)
            mode: Search mode — "hybrid" (default), "semantic", "keyword"

        Returns:
            List of SearchResult with document excerpts
        """
        session = await self._get_session()
        url = f"{self.base_url}/api/libraries/{self.library_id}/search"
        params = {"q": query, "mode": mode, "limit": limit}

        try:
            async with session.get(url, params=params) as resp:
                if resp.status != 200:
                    return []
                data = await resp.json()
                results = data.get("results", [])
                return [
                    SearchResult(
                        document_title=r.get("document_title", ""),
                        text=r.get("text", ""),
                        score=r.get("score", 0.0),
                        document_id=r.get("document_id", 0),
                    )
                    for r in results
                ]
        except Exception:
            logger.warning("Athenaeum search failed for query %r", query, exc_info=True)
            return []

    async def search_as_context(
        self,
        query: str,
        limit: int = 5,
        max_chars: int = 3000,
    ) -> str:
        """Search and format results as prompt context string.

        Returns a formatted string suitable for LLM prompt injection.
        """
        results = await self.search(query, limit=limit)
        if not results:
            return ""

        parts = ["--- PRIOR KNOWLEDGE (from Athenaeum) ---"]
        total = 0
        for r in results:
            entry = f"\n[{r.document_title}] (relevance: {r.score:.2f})\n{r.text}\n"
            if total + len(entry) > max_chars:
                break
            parts.append(entry)
            total += len(entry)
        parts.append("--- END PRIOR KNOWLEDGE ---")
        return "\n".join(parts)

    # ── Cross-library search ──────────────────────────────────────────────────

    async def search_cross_library(
        self,
        query: str,
        library_ids: Optional[list[int]] = None,
        limit: int = 3,
    ) -> list[SearchResult]:
        """Search across multiple Athenaeum libraries.

        Default libraries: Hekaton (113), Problem-Solving (42),
        AI/ML (46), Software Architecture (44), Security (43).
        """
        if library_ids is None:
            library_ids = [113, 42, 46, 44, 43]

        all_results = []
        session = await self._get_session()

        for lib_id in library_ids:
            url = f"{self.base_url}/api/libraries/{lib_id}/search"
            params = {"q": query, "mode": "hybrid", "limit": limit}
            try:
                async with session.get(url, params=params) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for r in data.get("results", []):
                            all_results.append(SearchResult(
                                document_title=r.get("document_title", ""),
                                text=r.get("text", ""),
                                score=r.get("score", 0.0),
                                document_id=r.get("document_id", 0),
                            ))
            except Exception:
                logger.warning("Athenaeum cross-library search failed for library %d", lib_id, exc_info=True)
                continue

        # Sort by relevance score, return top results
        all_results.sort(key=lambda r: r.score, reverse=True)
        return all_results[:limit * 2]

    # ── Ingest (post-mission knowledge persistence) ───────────────────────────

    async def ingest_findings(
        self,
        mission_id: str,
        task: str,
        findings: list[str],
        artifact: str = "",
        summary: str = "",
        verdict: str = "",
        score: float = 0.0,
    ) -> bool:
        """Ingest mission findings into Athenaeum as a searchable document.

        Only ingests missions with meaningful findings (PASS or high-score FAIL).
        Creates a markdown document with structured sections.

        Returns True if ingestion succeeded.
        """
        if not findings:
            return False

        # Build markdown document
        doc_lines = [
            f"# Mission Report: {mission_id}",
            f"",
            f"**Task:** {task}",
            f"**Verdict:** {verdict} (score: {score:.2f})",
            f"**Date:** {mission_id.split('-')[1] if '-' in mission_id else 'unknown'}",
            f"",
            f"## Findings",
            f"",
        ]
        for i, finding in enumerate(findings, 1):
            doc_lines.append(f"{i}. {finding}")

        if summary:
            doc_lines.extend(["", "## Summary", "", summary])

        if artifact and verdict == "PASS":
            # Only include artifact for successful missions
            artifact_preview = artifact[:3000]
            if len(artifact) > 3000:
                artifact_preview += "\n... [truncated]"
            doc_lines.extend(["", "## Approved Artifact", "", "```", artifact_preview, "```"])

        doc_content = "\n".join(doc_lines)

        # Write to temp file and upload
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".md",
            prefix=f"mission_{mission_id}_",
            delete=False,
        ) as f:
            f.write(doc_content)
            temp_path = f.name

        try:
            session = await self._get_session()
            url = f"{self.base_url}/api/libraries/{self.library_id}/upload"
            headers = {"Remote-User": _USER_HEADER}

            with open(temp_path, "rb") as fh:
                data = aiohttp.FormData()
                data.add_field("file", fh, filename=f"mission_{mission_id}.md")
                async with session.post(url, data=data, headers=headers) as resp:
                    success = resp.status in (200, 201)
                    return success
        except Exception:
            logger.warning("Athenaeum ingest_findings upload failed for mission %r", mission_id, exc_info=True)
            return False
        finally:
            os.unlink(temp_path)

    # ── Health check ──────────────────────────────────────────────────────────

    async def is_available(self) -> bool:
        """Check if Athenaeum API is reachable."""
        try:
            session = await self._get_session()
            url = f"{self.base_url}/api/libraries/{self.library_id}/documents"
            async with session.get(url) as resp:
                return resp.status == 200
        except Exception:
            logger.debug("Athenaeum is_available check failed", exc_info=True)
            return False
