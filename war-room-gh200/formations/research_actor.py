"""research_actor.py — Athenaeum-backed research actor for Hekaton formations.

The research node in a precision-swarm topology is NOT a plain LLM actor.
Its core value is programmatic: query Athenaeum before handing context to
Sapper, so Sapper's code generation is grounded in real references rather
than model weights alone.

Flow:
    Architect -> [ZMQ PUSH] -> ResearchActor -> [ZMQ PUSH] -> Sapper
                                     |
                              Athenaeum HTTP search
                              (http://localhost:8140)

Graceful degradation:
    - Athenaeum unreachable / times out (3s budget): pass through original message
    - aiohttp not installed: pass through original message
    - Zero results returned: pass through with a "no documentation found" note

The optional LLM call on port 8060 (researcher persona) is available to
summarise or compress search results before forwarding. It is bypassed when
the result set is small enough to pass raw (fits within 600 tokens) or when
the LLM is unreachable.

Track 3 — Formation D (precision-swarm).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import urllib.parse
from typing import Any, Optional

try:
    import aiohttp as _aiohttp
except ImportError:
    _aiohttp = None  # type: ignore[assignment]

try:
    import zmq
    import zmq.asyncio
except ImportError:
    zmq = None  # type: ignore[assignment]

from .actor import ActorMessage, ActorSpec, InferenceBackend

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ATHENAEUM_URL = "http://localhost:8140"
_LIBRARY_ID = 113
_SEARCH_MODE = "hybrid"
_MAX_RESULTS = 5
_SEARCH_TIMEOUT_S = 3.0   # Hard budget — keep the pipeline fast
_BRIEF_MAX_CHARS = 2400   # Maximum chars of Athenaeum content injected into brief

# Roles that trigger ResearchActor dispatch (matches researcher-qwen4b.yaml)
RESEARCH_ROLES = frozenset({"researcher"})


# ---------------------------------------------------------------------------
# Query-term extraction
# ---------------------------------------------------------------------------

# These stopwords are excluded from the search query to avoid polluting
# Athenaeum with high-frequency words that return irrelevant results.
_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "for", "in", "on", "at", "to",
    "of", "with", "that", "this", "is", "are", "was", "were", "be",
    "been", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "shall", "can", "build", "write",
    "create", "make", "implement", "develop", "add", "get", "set", "use",
    "using", "please", "task", "directive", "produce", "your", "you",
    "now", "then", "also", "just", "it", "its", "any", "all", "i", "we",
})


def _extract_query_terms(directive: str, max_terms: int = 6) -> str:
    """Extract meaningful search terms from a task directive.

    Strategy:
        1. Strip the "Directive:" prefix and punctuation
        2. Split into words, filter stopwords + short tokens
        3. Deduplicate while preserving order
        4. Return at most max_terms joined by spaces

    Args:
        directive: Raw architect directive or task description.
        max_terms: Maximum number of search terms to include.

    Returns:
        Space-separated search query string (URL-safe but not encoded).
    """
    # Remove code blocks — they add noise, not signal
    text = re.sub(r"```.*?```", " ", directive, flags=re.DOTALL)
    # Remove the leading "Directive:" prefix
    text = re.sub(r"^directive\s*[:：]?\s*", "", text, flags=re.IGNORECASE)
    # Strip markdown formatting
    text = re.sub(r"[*_`#>|\[\](){}]", " ", text)
    # Normalise whitespace
    text = text.lower().strip()

    words = text.split()
    seen: set[str] = set()
    terms: list[str] = []
    for word in words:
        # Remove trailing punctuation
        word = word.strip(".,;:!?\"'-")
        if len(word) < 3:
            continue
        if word in _STOPWORDS:
            continue
        if word in seen:
            continue
        seen.add(word)
        terms.append(word)
        if len(terms) >= max_terms:
            break

    return " ".join(terms)


# ---------------------------------------------------------------------------
# Athenaeum search (async HTTP)
# ---------------------------------------------------------------------------


async def _search_athenaeum(
    query: str,
    base_url: str = _ATHENAEUM_URL,
    library_id: int = _LIBRARY_ID,
    limit: int = _MAX_RESULTS,
    mode: str = _SEARCH_MODE,
    timeout_s: float = _SEARCH_TIMEOUT_S,
) -> list[dict]:
    """Query Athenaeum search API programmatically.

    Always calls the search endpoint directly — NEVER the /chat endpoint.
    Handles connection errors and timeouts silently, returning an empty list.

    Args:
        query: Natural-language search query.
        base_url: Athenaeum API root URL.
        library_id: Athenaeum library ID to search.
        limit: Maximum number of results.
        mode: Search mode ("hybrid", "semantic", "keyword").
        timeout_s: HTTP connection + read timeout in seconds.

    Returns:
        List of result dicts with keys: document_title, text, score, document_id.
        Empty list on any error (network, timeout, bad response).
    """
    if _aiohttp is None:
        logger.debug("[research] aiohttp not installed — skipping Athenaeum search")
        return []

    url = f"{base_url.rstrip('/')}/api/libraries/{library_id}/search"
    params = {"q": query, "mode": mode, "limit": str(limit)}

    try:
        timeout = _aiohttp.ClientTimeout(total=timeout_s)
        async with _aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params) as resp:
                if resp.status != 200:
                    logger.debug(
                        "[research] Athenaeum returned HTTP %d for query: %r",
                        resp.status, query,
                    )
                    return []
                data = await resp.json()
                return data.get("results", [])
    except asyncio.TimeoutError:
        logger.debug("[research] Athenaeum search timed out (%.1fs) for query: %r",
                     timeout_s, query)
        return []
    except Exception as exc:  # noqa: BLE001
        logger.debug("[research] Athenaeum search error: %s", exc)
        return []


# ---------------------------------------------------------------------------
# Research brief formatting
# ---------------------------------------------------------------------------


def _format_research_brief(
    task_summary: str,
    results: list[dict],
    max_chars: int = _BRIEF_MAX_CHARS,
) -> str:
    """Format Athenaeum search results as a structured research brief.

    The brief follows the format expected by the researcher.md system prompt,
    so it looks identical whether produced by the programmatic step or the LLM.

    Args:
        task_summary: Short task description (first 120 chars of directive).
        results: Raw result dicts from Athenaeum search.
        max_chars: Maximum total characters for the findings section.

    Returns:
        Formatted markdown brief.  If results is empty, returns a minimal
        "no documentation found" brief.
    """
    lines = [
        "RESEARCH BRIEF",
        "---",
        f"TASK: {task_summary[:120].strip()}",
        "",
    ]

    if not results:
        lines += [
            "RELEVANT PATTERNS:",
            "- No relevant documentation found in Athenaeum library.",
            "",
            "RECOMMENDED APPROACH:",
            "No prior references located. Proceed with standard implementation.",
            "---",
        ]
        return "\n".join(lines)

    # Group results by document for a cleaner brief
    by_doc: dict[str, list[str]] = {}
    for r in results:
        title = r.get("document_title", "Unknown Document")
        text = r.get("text", "").strip()
        score = r.get("score", 0.0)
        if title not in by_doc:
            by_doc[title] = []
        # Prefix each snippet with relevance score
        by_doc[title].append(f"[score {score:.2f}] {text}")

    lines.append("RELEVANT PATTERNS:")
    total_chars = 0
    for doc_title, snippets in by_doc.items():
        for snippet in snippets:
            entry = f"- [{doc_title}] {snippet}"
            if total_chars + len(entry) > max_chars:
                break
            lines.append(entry)
            total_chars += len(entry)

    lines += [
        "",
        "RECOMMENDED APPROACH:",
        "Review the patterns above before coding. "
        "Prefer cited API signatures over training-data defaults.",
        "---",
    ]
    return "\n".join(lines)


def _prepend_brief_to_directive(brief: str, directive: str) -> str:
    """Prepend a research brief to the architect's directive.

    The combined message is what Sapper receives.  The brief is clearly
    delimited so Sapper can distinguish it from the task instructions.

    Args:
        brief: The formatted research brief (markdown).
        directive: Original message content from Architect.

    Returns:
        Combined message: brief + separator + original directive.
    """
    return (
        f"{brief}\n\n"
        "=== ARCHITECT DIRECTIVE ===\n"
        f"{directive}"
    )


# ---------------------------------------------------------------------------
# ResearchActor coroutine
# ---------------------------------------------------------------------------


async def run_research_actor(
    ctx: Any,
    spec: ActorSpec,
    backend: InferenceBackend,
    task: str,
    events: list[dict],
    round_timeout: int,
    athenaeum_url: str = _ATHENAEUM_URL,
    library_id: int = _LIBRARY_ID,
    use_llm: bool = False,
) -> None:
    """Research actor coroutine: Athenaeum search → brief → forward to Sapper.

    This coroutine replaces _run_forward_actor for the "researcher" role.
    It never blocks the pipeline for more than _SEARCH_TIMEOUT_S seconds
    on Athenaeum (hard cap).

    Pipeline position: sits between Architect (entry) and Sapper (loop producer).
    The research node is a forward-only pipeline step — it receives one message,
    enriches it, and sends one message.  No loops.

    Args:
        ctx: ZMQ async context.
        spec: ActorSpec for this node (bind/connect addresses, name, etc.).
        backend: InferenceBackend (optionally used to compress brief via LLM).
        task: Original task string (for event logging).
        events: Shared event list for transcript recording.
        round_timeout: Outer timeout for ZMQ recv (seconds).
        athenaeum_url: Athenaeum API root URL.
        library_id: Athenaeum library to search.
        use_llm: If True, the local researcher LLM (port 8060) is called to
                 synthesize the brief.  If False (default), the brief is
                 generated programmatically — faster and more predictable.
    """
    if zmq is None:
        logger.error("[%s] pyzmq not installed — research actor cannot run", spec.name)
        return

    inbox = ctx.socket(zmq.PULL)
    inbox.setsockopt(zmq.LINGER, 200)
    inbox.bind(spec.bind_address)

    outbox_sockets: list = []
    for addr in spec.connect_addresses:
        sock = ctx.socket(zmq.PUSH)
        sock.setsockopt(zmq.LINGER, 200)
        sock.connect(addr)
        outbox_sockets.append(sock)

    t_start = time.perf_counter()

    try:
        # ── Receive directive from Architect ─────────────────────────────────
        try:
            raw = await asyncio.wait_for(
                inbox.recv_string(),
                timeout=round_timeout + 10,
            )
        except asyncio.TimeoutError:
            logger.error("[%s] ZMQ timeout waiting for architect directive", spec.name)
            events.append({
                "ts": time.perf_counter(),
                "actor": spec.name,
                "kind": "timeout",
                "payload": {"stage": "recv_directive"},
            })
            return

        incoming = ActorMessage.from_json(raw)
        directive_content = incoming.content

        events.append({
            "ts": time.perf_counter(),
            "actor": spec.name,
            "kind": "recv_directive",
            "payload": {
                "sender": incoming.sender,
                "preview": directive_content[:80],
            },
        })
        logger.info("[%s] Received directive from %s (%d chars)",
                    spec.name, incoming.sender, len(directive_content))

        # ── Extract search terms ──────────────────────────────────────────────
        query = _extract_query_terms(directive_content)
        if not query:
            # Fallback: use first 60 chars of the task string itself
            query = _extract_query_terms(task) or task[:60]

        logger.info("[%s] Athenaeum query: %r", spec.name, query)

        # ── Query Athenaeum (hard 3-second budget) ────────────────────────────
        t_search_start = time.perf_counter()
        results = await _search_athenaeum(
            query=query,
            base_url=athenaeum_url,
            library_id=library_id,
        )
        search_ms = (time.perf_counter() - t_search_start) * 1000

        events.append({
            "ts": time.perf_counter(),
            "actor": spec.name,
            "kind": "athenaeum_search",
            "payload": {
                "query": query,
                "results_count": len(results),
                "search_ms": round(search_ms, 1),
                "available": len(results) > 0,
            },
        })
        logger.info("[%s] Athenaeum search: %d results in %.0fms",
                    spec.name, len(results), search_ms)

        # ── Build research brief ──────────────────────────────────────────────
        task_summary = task[:120]
        brief = _format_research_brief(task_summary, results)

        # Optional: pass the brief through the local LLM for synthesis.
        # Only done when explicitly requested (use_llm=True) and the brief
        # contains actual findings — synthesising an empty brief adds no value.
        if use_llm and results:
            llm_prompt = (
                f"You are a research assistant. Below are raw search results from "
                f"the Athenaeum documentation library.\n\n"
                f"{brief}\n\n"
                f"Task: {task_summary}\n\n"
                f"Synthesise these results into a concise research brief following "
                f"the standard format: RELEVANT PATTERNS, API REFERENCES, "
                f"KNOWN PITFALLS, RECOMMENDED APPROACH. Maximum 800 tokens."
            )
            try:
                synthesised = await asyncio.wait_for(
                    backend.generate(spec.name, spec.system_prompt, llm_prompt),
                    timeout=min(round_timeout, 60),
                )
                brief = synthesised
                events.append({
                    "ts": time.perf_counter(),
                    "actor": spec.name,
                    "kind": "llm_synthesis",
                    "payload": {"chars": len(brief)},
                })
                logger.info("[%s] LLM synthesis complete (%d chars)", spec.name, len(brief))
            except asyncio.TimeoutError:
                logger.warning("[%s] LLM synthesis timeout — using raw brief", spec.name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[%s] LLM synthesis failed (%s) — using raw brief",
                               spec.name, exc)

        # ── Gemini context primer (round 1 only) ─────────────────────────────
        # A quick Gemini Flash call gives Sapper exact import statements and
        # known gotchas for the task language/stack before round 1 starts.
        # Gracefully skipped when GEMINI_API_KEY is absent or Gemini fails.
        if os.environ.get("GEMINI_API_KEY"):
            # Infer language from task text; fall back to "python" if unrecognised.
            _task_lower = task.lower()
            if any(kw in _task_lower for kw in ("node", "nodejs", "npm", "javascript", "typescript", "express", "jest")):
                _primer_language = "nodejs"
            elif any(kw in _task_lower for kw in ("rust", "cargo", "tokio", "actix")):
                _primer_language = "rust"
            elif any(kw in _task_lower for kw in ("golang", "go module", "go test")):
                _primer_language = "go"
            else:
                _primer_language = "python"
            try:
                from .mid_debate_research import research_via_gemini as _rg
                _primer_query = (
                    f"I'm building a {_primer_language} project: {task[:200]}. "
                    f"What are the key patterns, imports, and gotchas I should know? "
                    f"List the exact import statements and setup code needed. Be concise."
                )
                _primer = await _rg(_primer_query)
                if _primer:
                    brief += f"\n\n--- GEMINI PRIMER ---\n{_primer}"
                    events.append({
                        "ts": time.perf_counter(),
                        "actor": spec.name,
                        "kind": "gemini_primer",
                        "payload": {"chars": len(_primer)},
                    })
                    logger.info("[%s] Gemini primer injected (%d chars)", spec.name, len(_primer))
            except Exception as _primer_exc:  # noqa: BLE001
                logger.debug("[%s] Gemini primer skipped: %s", spec.name, _primer_exc)

        # ── Prepend brief to directive ────────────────────────────────────────
        augmented_content = _prepend_brief_to_directive(brief, directive_content)

        out_msg = ActorMessage(
            sender=spec.name,
            content=augmented_content,
            round_num=incoming.round_num,
            message_type="research_brief",
            metadata={
                "athenaeum_query": query,
                "athenaeum_results": len(results),
                "search_ms": round(search_ms, 1),
                "athenaeum_available": len(results) > 0,
            },
        )

        # ── Forward to Sapper ─────────────────────────────────────────────────
        for sock in outbox_sockets:
            await sock.send_string(out_msg.to_json())

        total_ms = (time.perf_counter() - t_start) * 1000
        events.append({
            "ts": time.perf_counter(),
            "actor": spec.name,
            "kind": "brief_forwarded",
            "payload": {
                "augmented_chars": len(augmented_content),
                "athenaeum_results": len(results),
                "total_ms": round(total_ms, 1),
            },
        })
        logger.info(
            "[%s] Research brief forwarded to Sapper: %d Athenaeum results, "
            "augmented message %d chars, total %.0fms",
            spec.name, len(results), len(augmented_content), total_ms,
        )

    finally:
        inbox.close()
        for sock in outbox_sockets:
            sock.close()
