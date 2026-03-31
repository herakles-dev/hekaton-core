"""LiteLLM bridge for Hekaton War Room API-escalated inference.

Provides a single async function ``api_completion`` that routes any persona
inference call through LiteLLM when the HybridRouter decides ``provider ==
"api"``.  Works with any LiteLLM-supported backend (Gemini, OpenAI, Anthropic,
Cohere, etc.) — the caller selects the model via ``model_id``.

Primary models for Hekaton:
    gemini/gemini-2.5-pro   — primary quality tier
    gemini/gemini-2.5-flash — budget tier

Required environment variable:
    GEMINI_API_KEY  — set before calling api_completion with a Gemini model

Graceful degradation:
    If litellm is not installed the module still imports successfully; every
    call to ``api_completion`` raises ``LiteLLMUnavailableError`` instead of
    crashing the debate loop.

Usage::

    from router.litellm_bridge import api_completion

    result = await api_completion(
        model_id="gemini/gemini-2.5-flash",
        messages=[
            {"role": "system", "content": "You are the Sapper..."},
            {"role": "user",   "content": "C2 Directive: ..."},
        ],
        max_tokens=1024,
        temperature=0.7,
    )
    print(result["content"])        # LLM text output
    print(result["prompt_tokens"])  # input token count
    print(result["completion_tokens"])  # output token count
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional litellm import — module is still usable without it
# ---------------------------------------------------------------------------

try:
    import litellm
    litellm.drop_params = True          # ignore unsupported params silently
    litellm.set_verbose = False
    _LITELLM_AVAILABLE = True
except ImportError:
    litellm = None  # type: ignore[assignment]
    _LITELLM_AVAILABLE = False


# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------

class LiteLLMUnavailableError(RuntimeError):
    """Raised when litellm is not installed but api_completion is called."""


class APICompletionError(RuntimeError):
    """Raised when the upstream API call fails in a non-retriable way."""


# ---------------------------------------------------------------------------
# Default timeout
# ---------------------------------------------------------------------------

_DEFAULT_TIMEOUT_S: float = 60.0


# ---------------------------------------------------------------------------
# Primary function
# ---------------------------------------------------------------------------

async def api_completion(
    model_id: str,
    messages: list[dict],
    max_tokens: int = 1024,
    temperature: float = 0.7,
    timeout: float = _DEFAULT_TIMEOUT_S,
    persona: str = "unknown",
) -> dict[str, Any]:
    """Call an API model via LiteLLM and return a normalised response dict.

    Args:
        model_id:    LiteLLM model identifier, e.g. "gemini/gemini-2.5-pro"
                     or "openai/gpt-4o".  Must include the provider prefix
                     for non-OpenAI backends.
        messages:    Chat messages in OpenAI format:
                     ``[{"role": "system"|"user"|"assistant", "content": "..."}]``
        max_tokens:  Maximum number of output tokens to request.
        temperature: Sampling temperature (0.0 – 2.0).
        timeout:     Total seconds to wait before raising asyncio.TimeoutError.
        persona:     Persona name for logging ("architect", "sapper", etc.).

    Returns:
        Dict with three keys::

            {
                "content":           str,   # model text output
                "prompt_tokens":     int,   # input tokens consumed
                "completion_tokens": int,   # output tokens generated
            }

    Raises:
        LiteLLMUnavailableError: litellm package not installed.
        asyncio.TimeoutError:    Call exceeded ``timeout`` seconds.
        APICompletionError:      Auth failure, rate limit, or upstream error.
    """
    if not _LITELLM_AVAILABLE:
        raise LiteLLMUnavailableError(
            "litellm is not installed.  Run: pip install litellm"
        )

    t0 = time.perf_counter()

    logger.info(
        "LiteLLMBridge.api_completion: persona=%s model=%s max_tokens=%d",
        persona, model_id, max_tokens,
    )

    try:
        response = await asyncio.wait_for(
            litellm.acompletion(
                model=model_id,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
            ),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        elapsed = (time.perf_counter() - t0) * 1000
        logger.error(
            "LiteLLMBridge: timeout persona=%s model=%s elapsed_ms=%.1f",
            persona, model_id, elapsed,
        )
        raise

    except Exception as exc:
        elapsed = (time.perf_counter() - t0) * 1000
        exc_str = str(exc)

        # Classify the error for clearer logging
        if "auth" in exc_str.lower() or "api_key" in exc_str.lower() or "401" in exc_str:
            logger.error(
                "LiteLLMBridge: auth failure persona=%s model=%s error=%s",
                persona, model_id, exc_str[:200],
            )
            raise APICompletionError(
                f"Authentication failure for model '{model_id}': {exc_str[:200]}"
            ) from exc

        if "rate" in exc_str.lower() or "429" in exc_str:
            logger.warning(
                "LiteLLMBridge: rate limited persona=%s model=%s error=%s",
                persona, model_id, exc_str[:200],
            )
            raise APICompletionError(
                f"Rate limited for model '{model_id}': {exc_str[:200]}"
            ) from exc

        logger.error(
            "LiteLLMBridge: call failed persona=%s model=%s elapsed_ms=%.1f error=%s",
            persona, model_id, elapsed, exc_str[:300],
        )
        raise APICompletionError(
            f"API call failed for model '{model_id}': {exc_str[:300]}"
        ) from exc

    # ── Extract content ──────────────────────────────────────────────────────
    try:
        content: str = response.choices[0].message.content or ""
    except (AttributeError, IndexError, TypeError) as exc:
        raise APICompletionError(
            f"Unexpected response shape from '{model_id}': {exc}"
        ) from exc

    # ── Extract token counts (best-effort — providers vary) ──────────────────
    usage = getattr(response, "usage", None)
    if usage is not None:
        prompt_tokens: int = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens: int = int(getattr(usage, "completion_tokens", 0) or 0)
    else:
        # Fallback: rough character-based estimate (1 token ≈ 4 chars)
        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        prompt_tokens = prompt_chars // 4
        completion_tokens = len(content) // 4

    elapsed_ms = (time.perf_counter() - t0) * 1000

    logger.info(
        "LiteLLMBridge: done persona=%s model=%s "
        "prompt_tokens=%d completion_tokens=%d latency_ms=%.1f",
        persona, model_id, prompt_tokens, completion_tokens, elapsed_ms,
    )

    return {
        "content": content,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }


# ---------------------------------------------------------------------------
# Availability probe
# ---------------------------------------------------------------------------

def is_available() -> bool:
    """Return True if litellm is installed and api_completion can be called."""
    return _LITELLM_AVAILABLE


def check_api_key(model_id: str) -> Optional[str]:
    """Return the relevant API key env var name for a model, or None if unknown.

    Useful for pre-flight validation before a mission starts.

    Examples::

        check_api_key("gemini/gemini-2.5-pro")   # "GEMINI_API_KEY"
        check_api_key("openai/gpt-4o")            # "OPENAI_API_KEY"
        check_api_key("anthropic/claude-3")       # "ANTHROPIC_API_KEY"
    """
    model_lower = model_id.lower()
    if model_lower.startswith("gemini/") or "gemini" in model_lower:
        return "GEMINI_API_KEY"
    if model_lower.startswith("openai/") or model_lower.startswith("gpt-"):
        return "OPENAI_API_KEY"
    if model_lower.startswith("anthropic/") or "claude" in model_lower:
        return "ANTHROPIC_API_KEY"
    if model_lower.startswith("cohere/") or "command" in model_lower:
        return "COHERE_API_KEY"
    if model_lower.startswith("mistral/"):
        return "MISTRAL_API_KEY"
    return None


def validate_env(model_id: str) -> bool:
    """Return True if the required API key env var is set for model_id.

    Does NOT verify the key is valid — only checks presence.
    """
    key_name = check_api_key(model_id)
    if key_name is None:
        return True   # Unknown provider — assume caller handles auth
    return bool(os.environ.get(key_name))
