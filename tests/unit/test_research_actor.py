"""Unit tests for war-room-gh200/formations/research_actor.py.

Tests cover the pure-Python helpers (_extract_query_terms, _format_research_brief,
_prepend_brief_to_directive) and the async _search_athenaeum function.
The ZMQ-dependent run_research_actor coroutine is tested only for its graceful
no-aiohttp path; the full ZMQ pipeline is exercised by formation integration tests.

All HTTP calls are mocked via unittest.mock — no live Athenaeum connection required.

Test coverage:
    - test_extract_query_terms_basic: meaningful words extracted
    - test_extract_query_terms_strips_stopwords: common words removed
    - test_extract_query_terms_deduplicates: no repeated terms
    - test_extract_query_terms_strips_directive_prefix: "Directive:" prefix removed
    - test_extract_query_terms_max_terms: respects max_terms cap
    - test_extract_query_terms_empty_input: returns empty string safely
    - test_format_research_brief_with_results: structured brief produced
    - test_format_research_brief_empty_results: minimal fallback brief
    - test_format_research_brief_respects_max_chars: output does not overflow
    - test_prepend_brief_to_directive: correct structure in combined message
    - test_search_athenaeum_returns_results: successful HTTP response parsed
    - test_search_athenaeum_http_error: non-200 returns empty list
    - test_search_athenaeum_timeout: asyncio.TimeoutError returns empty list
    - test_search_athenaeum_no_aiohttp: aiohttp=None returns empty list
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# The module lives in war-room-gh200/formations/ which conftest puts on sys.path
# via war-room-gh200/ being added.  We import the public helpers directly.
from formations.research_actor import (
    _BRIEF_MAX_CHARS,
    _extract_query_terms,
    _format_research_brief,
    _prepend_brief_to_directive,
    _search_athenaeum,
)


# ---------------------------------------------------------------------------
# _extract_query_terms
# ---------------------------------------------------------------------------


class TestExtractQueryTerms:
    def test_basic_extraction(self):
        directive = "Build a Flask REST API with JWT authentication"
        result = _extract_query_terms(directive)
        assert "flask" in result
        assert "rest" in result.lower() or "api" in result

    def test_strips_stopwords(self):
        directive = "the and or for in on at to of with that this is are"
        result = _extract_query_terms(directive)
        # All of those are stopwords — result should be empty or nearly so
        assert result == ""

    def test_deduplicates_terms(self):
        directive = "flask flask flask authentication"
        result = _extract_query_terms(directive)
        terms = result.split()
        assert terms.count("flask") == 1

    def test_strips_directive_prefix(self):
        directive = "Directive: implement JWT middleware for protected routes"
        result = _extract_query_terms(directive)
        assert "directive" not in result.lower()
        assert "jwt" in result or "middleware" in result

    def test_max_terms_cap(self):
        directive = "alpha beta gamma delta epsilon zeta eta theta iota kappa"
        result = _extract_query_terms(directive, max_terms=4)
        terms = result.split()
        assert len(terms) <= 4

    def test_empty_input(self):
        result = _extract_query_terms("")
        assert result == ""

    def test_strips_code_blocks(self):
        directive = "```python\nfoo = bar\n``` implement authentication"
        result = _extract_query_terms(directive)
        # Code block content should not dominate; the meaningful word survives
        assert "foo" not in result or "authentication" in result

    def test_min_word_length(self):
        # Words shorter than 3 chars are skipped
        directive = "ab cd ef authentication"
        result = _extract_query_terms(directive)
        assert "ab" not in result.split()
        assert "authentication" in result


# ---------------------------------------------------------------------------
# _format_research_brief
# ---------------------------------------------------------------------------


class TestFormatResearchBrief:
    def _make_results(self, count: int = 2) -> list[dict]:
        return [
            {
                "document_title": f"Doc {i}",
                "text": f"Snippet text number {i} with useful information.",
                "score": 0.9 - i * 0.1,
                "document_id": i,
            }
            for i in range(count)
        ]

    def test_brief_structure_with_results(self):
        results = self._make_results(2)
        brief = _format_research_brief("Build Flask API", results)
        assert "RESEARCH BRIEF" in brief
        assert "TASK: Build Flask API" in brief
        assert "RELEVANT PATTERNS:" in brief
        assert "RECOMMENDED APPROACH:" in brief
        assert "Doc 0" in brief

    def test_empty_results_produces_fallback(self):
        brief = _format_research_brief("Some task", [])
        assert "RESEARCH BRIEF" in brief
        assert "No relevant documentation found" in brief
        assert "RECOMMENDED APPROACH:" in brief

    def test_max_chars_respected(self):
        # Generate a lot of results with long text
        results = [
            {"document_title": "LargeDoc", "text": "x" * 1000, "score": 0.8, "document_id": i}
            for i in range(10)
        ]
        brief = _format_research_brief("task", results, max_chars=500)
        # The findings section should not exceed max_chars by a large margin
        # (the format lines add a small overhead, but the content is bounded)
        assert len(brief) < 500 + 300  # generous overhead for fixed lines

    def test_task_summary_truncated_to_120(self):
        long_task = "A" * 200
        brief = _format_research_brief(long_task, [])
        # Only first 120 chars of task appear
        assert "A" * 121 not in brief

    def test_results_grouped_by_document(self):
        results = [
            {"document_title": "DocA", "text": "First snippet", "score": 0.9, "document_id": 1},
            {"document_title": "DocA", "text": "Second snippet", "score": 0.8, "document_id": 1},
        ]
        brief = _format_research_brief("task", results)
        # Both snippets should appear under DocA
        assert "DocA" in brief
        assert "First snippet" in brief or "Second snippet" in brief


# ---------------------------------------------------------------------------
# _prepend_brief_to_directive
# ---------------------------------------------------------------------------


class TestPrependBriefToDirective:
    def test_combined_message_contains_both(self):
        brief = "RESEARCH BRIEF\n---\nsome findings"
        directive = "Build the API now"
        combined = _prepend_brief_to_directive(brief, directive)
        assert brief in combined
        assert directive in combined

    def test_separator_present(self):
        combined = _prepend_brief_to_directive("brief text", "directive text")
        assert "=== ARCHITECT DIRECTIVE ===" in combined

    def test_order_brief_before_directive(self):
        combined = _prepend_brief_to_directive("BRIEF", "DIRECTIVE")
        assert combined.index("BRIEF") < combined.index("DIRECTIVE")


# ---------------------------------------------------------------------------
# _search_athenaeum (async, HTTP mocked)
# ---------------------------------------------------------------------------


class TestSearchAthenaeum:
    @pytest.fixture
    def mock_results(self):
        return [
            {"document_title": "vLLM Architecture", "text": "PagedAttention...", "score": 0.95, "document_id": 10},
            {"document_title": "Flask Patterns", "text": "App factory...", "score": 0.82, "document_id": 11},
        ]

    def test_returns_results_on_success(self, mock_results):
        """Successful HTTP 200 response is parsed into result list."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"results": mock_results})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("formations.research_actor._aiohttp") as mock_aiohttp:
            mock_aiohttp.ClientTimeout = MagicMock(return_value=object())
            mock_aiohttp.ClientSession = MagicMock(return_value=mock_session)

            results = asyncio.run(
                _search_athenaeum("flask rest api", timeout_s=1.0)
            )

        assert len(results) == 2
        assert results[0]["document_title"] == "vLLM Architecture"

    def test_returns_empty_on_http_error(self):
        """Non-200 HTTP status returns empty list."""
        mock_response = AsyncMock()
        mock_response.status = 503
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("formations.research_actor._aiohttp") as mock_aiohttp:
            mock_aiohttp.ClientTimeout = MagicMock(return_value=object())
            mock_aiohttp.ClientSession = MagicMock(return_value=mock_session)

            results = asyncio.run(
                _search_athenaeum("query", timeout_s=1.0)
            )

        assert results == []

    def test_returns_empty_on_connection_error(self):
        """Connection exceptions return empty list (graceful degradation)."""
        mock_session = MagicMock()
        mock_session.get = MagicMock(side_effect=Exception("Connection refused"))
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("formations.research_actor._aiohttp") as mock_aiohttp:
            mock_aiohttp.ClientTimeout = MagicMock(return_value=object())
            mock_aiohttp.ClientSession = MagicMock(return_value=mock_session)

            results = asyncio.run(
                _search_athenaeum("query", timeout_s=1.0)
            )

        assert results == []

    def test_returns_empty_when_aiohttp_none(self):
        """When aiohttp is not installed (_aiohttp=None), returns empty list."""
        with patch("formations.research_actor._aiohttp", None):
            results = asyncio.run(
                _search_athenaeum("query")
            )
        assert results == []

    def test_url_construction(self, mock_results):
        """Search URL uses base_url + library_id correctly."""
        captured_url = []

        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"results": []})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        def capture_get(url, params=None):
            captured_url.append(url)
            return mock_response

        mock_session = MagicMock()
        mock_session.get = MagicMock(side_effect=capture_get)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("formations.research_actor._aiohttp") as mock_aiohttp:
            mock_aiohttp.ClientTimeout = MagicMock(return_value=object())
            mock_aiohttp.ClientSession = MagicMock(return_value=mock_session)

            asyncio.run(
                _search_athenaeum("query", base_url="http://custom:9999", library_id=42)
            )

        assert len(captured_url) == 1
        assert "http://custom:9999" in captured_url[0]
        assert "/api/libraries/42/search" in captured_url[0]
