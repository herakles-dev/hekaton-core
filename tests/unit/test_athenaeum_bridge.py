"""Unit tests for war-room-gh200/workspace/athenaeum_bridge.py.

All HTTP I/O is mocked via unittest.mock — no live Athenaeum required.
The aiohttp=None graceful-degradation path is also exercised.

Test coverage:
    - test_init_default_url: bridge uses default URL from env/constant
    - test_init_custom_url: trailing slash stripped from base_url
    - test_search_returns_results: successful 200 response parsed into SearchResult list
    - test_search_empty_on_non_200: non-200 HTTP status returns []
    - test_search_empty_on_exception: network exception returns []
    - test_search_as_context_formats_output: formatted context string has markers
    - test_search_as_context_empty_when_no_results: returns "" when search gives nothing
    - test_search_as_context_respects_max_chars: truncates at max_chars
    - test_search_cross_library_aggregates: results from multiple libraries merged
    - test_is_available_true: 200 response -> True
    - test_is_available_false_on_error: exception -> False
    - test_ingest_findings_no_findings_returns_false: empty findings skips upload
    - test_ingest_findings_success: upload returns 201 -> True
    - test_ingest_findings_failure_on_exception: upload exception -> False
    - test_aiohttp_none_raises_on_search: RuntimeError raised if aiohttp missing
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from workspace.athenaeum_bridge import AthenaeumBridge, SearchResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(coro):
    return asyncio.run(coro)


def _mock_session_with_response(status: int, json_data: dict | None = None) -> MagicMock:
    """Build a mock aiohttp session whose .get() returns a 200/non-200 response."""
    mock_response = AsyncMock()
    mock_response.status = status
    if json_data is not None:
        mock_response.json = AsyncMock(return_value=json_data)
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=False)

    mock_session = MagicMock()
    mock_session.get = MagicMock(return_value=mock_response)
    mock_session.closed = False
    mock_session.close = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    return mock_session


SAMPLE_RESULTS = [
    {"document_title": "vLLM Architecture", "text": "PagedAttention overview.", "score": 0.92, "document_id": 10},
    {"document_title": "Flask Patterns", "text": "App factory guide.", "score": 0.78, "document_id": 11},
]


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------


class TestAthenaeumBridgeInit:
    def test_default_url_from_env(self):
        bridge = AthenaeumBridge()
        assert bridge.base_url.startswith("http")

    def test_custom_url_strips_trailing_slash(self):
        bridge = AthenaeumBridge(base_url="http://custom:9000/")
        assert not bridge.base_url.endswith("/")
        assert bridge.base_url == "http://custom:9000"

    def test_custom_library_id(self):
        bridge = AthenaeumBridge(library_id=42)
        assert bridge.library_id == 42


# ---------------------------------------------------------------------------
# search()
# ---------------------------------------------------------------------------


class TestSearch:
    def test_returns_search_results_on_200(self):
        bridge = AthenaeumBridge(base_url="http://localhost:8140", library_id=113)
        mock_session = _mock_session_with_response(200, {"results": SAMPLE_RESULTS})

        with patch("workspace.athenaeum_bridge.aiohttp") as mock_aiohttp:
            mock_aiohttp.ClientSession = MagicMock(return_value=mock_session)
            # Inject mock session directly
            bridge._session = mock_session

            results = _run(bridge.search("vLLM PagedAttention", limit=5))

        assert len(results) == 2
        assert isinstance(results[0], SearchResult)
        assert results[0].document_title == "vLLM Architecture"
        assert results[0].score == 0.92

    def test_returns_empty_list_on_non_200(self):
        bridge = AthenaeumBridge()
        mock_session = _mock_session_with_response(404)
        bridge._session = mock_session

        results = _run(bridge.search("query"))
        assert results == []

    def test_returns_empty_list_on_exception(self):
        bridge = AthenaeumBridge()
        mock_session = MagicMock()
        mock_session.get = MagicMock(side_effect=Exception("Network unreachable"))
        mock_session.closed = False
        bridge._session = mock_session

        results = _run(bridge.search("query"))
        assert results == []

    def test_search_result_fields_populated(self):
        bridge = AthenaeumBridge()
        mock_session = _mock_session_with_response(200, {"results": SAMPLE_RESULTS})
        bridge._session = mock_session

        results = _run(bridge.search("test"))
        r = results[0]
        assert r.document_id == 10
        assert r.text == "PagedAttention overview."


# ---------------------------------------------------------------------------
# search_as_context()
# ---------------------------------------------------------------------------


class TestSearchAsContext:
    def test_formats_output_with_markers(self):
        bridge = AthenaeumBridge()
        mock_session = _mock_session_with_response(200, {"results": SAMPLE_RESULTS})
        bridge._session = mock_session

        ctx = _run(bridge.search_as_context("query"))
        assert "PRIOR KNOWLEDGE" in ctx
        assert "END PRIOR KNOWLEDGE" in ctx
        assert "vLLM Architecture" in ctx

    def test_returns_empty_string_when_no_results(self):
        bridge = AthenaeumBridge()
        mock_session = _mock_session_with_response(200, {"results": []})
        bridge._session = mock_session

        ctx = _run(bridge.search_as_context("nothing found query"))
        assert ctx == ""

    def test_respects_max_chars(self):
        # Generate large result set
        big_results = [
            {"document_title": f"Doc {i}", "text": "x" * 500, "score": 0.8, "document_id": i}
            for i in range(20)
        ]
        bridge = AthenaeumBridge()
        mock_session = _mock_session_with_response(200, {"results": big_results})
        bridge._session = mock_session

        ctx = _run(bridge.search_as_context("query", max_chars=200))
        # Context should not significantly exceed max_chars (fixed header/footer lines add ~60 chars)
        assert len(ctx) < 200 + 150


# ---------------------------------------------------------------------------
# search_cross_library()
# ---------------------------------------------------------------------------


class TestSearchCrossLibrary:
    def test_aggregates_across_libraries(self):
        """Results from multiple library IDs are combined and sorted by score."""
        bridge = AthenaeumBridge()

        call_count = [0]

        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        async def json_side_effect():
            idx = call_count[0]
            call_count[0] += 1
            return {
                "results": [
                    {"document_title": f"LibDoc{idx}", "text": "text", "score": 0.9 - idx * 0.1, "document_id": idx}
                ]
            }

        mock_response.json = json_side_effect

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.closed = False
        bridge._session = mock_session

        results = _run(bridge.search_cross_library("query", library_ids=[113, 42, 46]))

        # Should have aggregated results from each library
        assert len(results) > 0
        # Results should be sorted by score (descending)
        scores = [r.score for r in results]
        assert scores == sorted(scores, reverse=True)


# ---------------------------------------------------------------------------
# is_available()
# ---------------------------------------------------------------------------


class TestIsAvailable:
    def test_returns_true_on_200(self):
        bridge = AthenaeumBridge()
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.closed = False
        bridge._session = mock_session

        assert _run(bridge.is_available()) is True

    def test_returns_false_on_exception(self):
        bridge = AthenaeumBridge()
        mock_session = MagicMock()
        mock_session.get = MagicMock(side_effect=Exception("Connection refused"))
        mock_session.closed = False
        bridge._session = mock_session

        assert _run(bridge.is_available()) is False


# ---------------------------------------------------------------------------
# ingest_findings()
# ---------------------------------------------------------------------------


class TestIngestFindings:
    def test_empty_findings_returns_false(self):
        bridge = AthenaeumBridge()
        result = _run(bridge.ingest_findings(
            mission_id="m-001",
            task="Build API",
            findings=[],
        ))
        assert result is False

    def test_successful_upload_returns_true(self):
        bridge = AthenaeumBridge()

        mock_response = AsyncMock()
        mock_response.status = 201
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_form = MagicMock()
        mock_form.add_field = MagicMock()

        mock_session = MagicMock()
        mock_session.post = MagicMock(return_value=mock_response)
        mock_session.closed = False
        bridge._session = mock_session

        with patch("workspace.athenaeum_bridge.aiohttp") as mock_aiohttp:
            mock_aiohttp.FormData = MagicMock(return_value=mock_form)
            result = _run(bridge.ingest_findings(
                mission_id="m-001",
                task="Build API",
                findings=["Finding 1", "Finding 2"],
                verdict="PASS",
                score=0.95,
            ))

        assert result is True

    def test_upload_exception_returns_false(self):
        bridge = AthenaeumBridge()

        mock_session = MagicMock()
        mock_session.post = MagicMock(side_effect=Exception("Upload failed"))
        mock_session.closed = False
        bridge._session = mock_session

        with patch("workspace.athenaeum_bridge.aiohttp") as mock_aiohttp:
            mock_aiohttp.FormData = MagicMock()
            result = _run(bridge.ingest_findings(
                mission_id="m-002",
                task="Task",
                findings=["Finding"],
            ))

        assert result is False


# ---------------------------------------------------------------------------
# aiohttp=None graceful degradation
# ---------------------------------------------------------------------------


class TestAiohttpNone:
    def test_get_session_raises_when_aiohttp_none(self):
        """RuntimeError raised when aiohttp is None and session is needed."""
        bridge = AthenaeumBridge()
        bridge._session = None  # Force session creation attempt

        with patch("workspace.athenaeum_bridge.aiohttp", None):
            with pytest.raises(RuntimeError, match="aiohttp"):
                _run(bridge._get_session())
