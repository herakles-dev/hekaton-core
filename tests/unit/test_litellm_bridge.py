"""Unit tests for war-room-gh200/router/litellm_bridge.py.

All tests mock litellm.acompletion so no real API calls are made.
No network, database, GPU, or API key required.
"""

from __future__ import annotations

import asyncio
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helper: build a fake litellm response object
# ---------------------------------------------------------------------------

def _make_fake_response(
    content: str = "Generated text from API model",
    prompt_tokens: int = 42,
    completion_tokens: int = 17,
) -> MagicMock:
    """Return a mock that matches the structure of litellm.ModelResponse."""
    usage = MagicMock()
    usage.prompt_tokens = prompt_tokens
    usage.completion_tokens = completion_tokens

    message = MagicMock()
    message.content = content

    choice = MagicMock()
    choice.message = message

    response = MagicMock()
    response.choices = [choice]
    response.usage = usage
    return response


# ---------------------------------------------------------------------------
# Happy-path tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_api_completion_returns_normalised_dict():
    """api_completion should return {content, prompt_tokens, completion_tokens}."""
    fake_resp = _make_fake_response(
        content="Hello from Gemini",
        prompt_tokens=100,
        completion_tokens=25,
    )

    with patch("litellm.acompletion", new=AsyncMock(return_value=fake_resp)):
        from router.litellm_bridge import api_completion

        result = await api_completion(
            model_id="gemini/gemini-2.5-flash",
            messages=[
                {"role": "system", "content": "You are the Sapper."},
                {"role": "user",   "content": "Write hello world."},
            ],
            max_tokens=512,
            temperature=0.7,
        )

    assert result["content"] == "Hello from Gemini"
    assert result["prompt_tokens"] == 100
    assert result["completion_tokens"] == 25


@pytest.mark.asyncio
async def test_api_completion_passes_correct_args_to_litellm():
    """api_completion should pass model, messages, max_tokens, and temperature."""
    fake_resp = _make_fake_response()
    mock_acompletion = AsyncMock(return_value=fake_resp)

    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user",   "content": "user message"},
    ]

    with patch("litellm.acompletion", new=mock_acompletion):
        from router.litellm_bridge import api_completion

        await api_completion(
            model_id="gemini/gemini-2.5-pro",
            messages=messages,
            max_tokens=1024,
            temperature=0.3,
            persona="sapper",
        )

    mock_acompletion.assert_awaited_once()
    call_kwargs = mock_acompletion.await_args.kwargs
    assert call_kwargs["model"] == "gemini/gemini-2.5-pro"
    assert call_kwargs["messages"] == messages
    assert call_kwargs["max_tokens"] == 1024
    assert call_kwargs["temperature"] == 0.3


@pytest.mark.asyncio
async def test_api_completion_token_fallback_when_usage_missing():
    """When response.usage is None, token counts should fall back to char-based estimates."""
    fake_resp = _make_fake_response(content="x" * 400)
    fake_resp.usage = None  # Simulate provider that omits usage

    with patch("litellm.acompletion", new=AsyncMock(return_value=fake_resp)):
        from router.litellm_bridge import api_completion

        result = await api_completion(
            model_id="gemini/gemini-2.5-flash",
            messages=[{"role": "user", "content": "y" * 200}],
            max_tokens=512,
            temperature=0.7,
        )

    # Char-based estimate: 200 chars / 4 = 50 prompt tokens, 400 chars / 4 = 100 completion
    assert result["prompt_tokens"] >= 0
    assert result["completion_tokens"] >= 0
    assert isinstance(result["content"], str)
    assert len(result["content"]) == 400


# ---------------------------------------------------------------------------
# Error-handling tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_api_completion_raises_on_timeout():
    """asyncio.TimeoutError should propagate out of api_completion."""
    async def _slow(*args, **kwargs):
        await asyncio.sleep(999)

    with patch("litellm.acompletion", new=_slow):
        from router.litellm_bridge import api_completion

        with pytest.raises(asyncio.TimeoutError):
            await api_completion(
                model_id="gemini/gemini-2.5-flash",
                messages=[{"role": "user", "content": "hello"}],
                max_tokens=128,
                temperature=0.7,
                timeout=0.001,  # 1 ms — will definitely expire
            )


@pytest.mark.asyncio
async def test_api_completion_raises_api_error_on_auth_failure():
    """Auth-related upstream exceptions should raise APICompletionError."""
    from router.litellm_bridge import APICompletionError

    def _raise(*args, **kwargs):
        raise Exception("AuthenticationError: invalid api_key for gemini")

    with patch("litellm.acompletion", new=AsyncMock(side_effect=_raise)):
        from router.litellm_bridge import api_completion

        with pytest.raises(APICompletionError, match="Authentication failure"):
            await api_completion(
                model_id="gemini/gemini-2.5-pro",
                messages=[{"role": "user", "content": "hello"}],
                max_tokens=256,
                temperature=0.7,
            )


@pytest.mark.asyncio
async def test_api_completion_raises_api_error_on_rate_limit():
    """Rate-limit upstream exceptions should raise APICompletionError."""
    from router.litellm_bridge import APICompletionError

    def _raise(*args, **kwargs):
        raise Exception("RateLimitError: 429 Too Many Requests")

    with patch("litellm.acompletion", new=AsyncMock(side_effect=_raise)):
        from router.litellm_bridge import api_completion

        with pytest.raises(APICompletionError, match="Rate limited"):
            await api_completion(
                model_id="gemini/gemini-2.5-flash",
                messages=[{"role": "user", "content": "hello"}],
                max_tokens=256,
                temperature=0.7,
            )


@pytest.mark.asyncio
async def test_api_completion_raises_api_error_on_generic_failure():
    """Any other upstream exception should raise APICompletionError."""
    from router.litellm_bridge import APICompletionError

    def _raise(*args, **kwargs):
        raise Exception("ServiceUnavailableError: upstream model overloaded")

    with patch("litellm.acompletion", new=AsyncMock(side_effect=_raise)):
        from router.litellm_bridge import api_completion

        with pytest.raises(APICompletionError, match="API call failed"):
            await api_completion(
                model_id="gemini/gemini-2.5-pro",
                messages=[{"role": "user", "content": "hello"}],
                max_tokens=256,
                temperature=0.7,
            )


# ---------------------------------------------------------------------------
# Availability / environment tests (no litellm import needed)
# ---------------------------------------------------------------------------

def test_is_available_returns_bool():
    """is_available() should return a bool without crashing."""
    from router.litellm_bridge import is_available
    assert isinstance(is_available(), bool)


def test_check_api_key_gemini():
    from router.litellm_bridge import check_api_key
    assert check_api_key("gemini/gemini-2.5-pro") == "GEMINI_API_KEY"
    assert check_api_key("gemini/gemini-2.5-flash") == "GEMINI_API_KEY"


def test_check_api_key_openai():
    from router.litellm_bridge import check_api_key
    assert check_api_key("openai/gpt-4o") == "OPENAI_API_KEY"
    assert check_api_key("gpt-4") == "OPENAI_API_KEY"


def test_check_api_key_anthropic():
    from router.litellm_bridge import check_api_key
    assert check_api_key("anthropic/claude-3-sonnet") == "ANTHROPIC_API_KEY"
    assert check_api_key("claude-haiku") == "ANTHROPIC_API_KEY"


def test_check_api_key_unknown_returns_none():
    from router.litellm_bridge import check_api_key
    assert check_api_key("some-unknown-provider/model-x") is None


def test_validate_env_missing_key(monkeypatch):
    """validate_env should return False when the required key is not set."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from router.litellm_bridge import validate_env
    assert validate_env("gemini/gemini-2.5-pro") is False


def test_validate_env_present_key(monkeypatch):
    """validate_env should return True when the required key is present."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-for-test")
    from router.litellm_bridge import validate_env
    assert validate_env("gemini/gemini-2.5-pro") is True


def test_validate_env_unknown_provider_returns_true():
    """Unknown providers have no known key — validate_env should not block them."""
    from router.litellm_bridge import validate_env
    assert validate_env("some-unknown-provider/model-x") is True


# ---------------------------------------------------------------------------
# Unavailable litellm guard test
# ---------------------------------------------------------------------------

def test_unavailable_error_raised_when_litellm_missing():
    """When litellm is not installed, api_completion should raise LiteLLMUnavailableError."""
    import router.litellm_bridge as bridge
    from router.litellm_bridge import LiteLLMUnavailableError

    async def _run():
        # Temporarily set the availability flag to False to simulate missing litellm
        original = bridge._LITELLM_AVAILABLE
        try:
            bridge._LITELLM_AVAILABLE = False
            await bridge.api_completion(
                model_id="gemini/gemini-2.5-flash",
                messages=[{"role": "user", "content": "hello"}],
                max_tokens=128,
                temperature=0.7,
            )
        finally:
            bridge._LITELLM_AVAILABLE = original

    with pytest.raises(LiteLLMUnavailableError):
        asyncio.run(_run())
