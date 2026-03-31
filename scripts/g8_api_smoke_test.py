#!/usr/bin/env python3
"""G8 API smoke test — validate Anthropic and Gemini keys via LiteLLM.

Tests two cheap models only:
  - claude-haiku-4-5-20251001  (ANTHROPIC_API_KEY)
  - gemini/gemini-2.5-flash    (GEMINI_API_KEY)

Usage:
    cp .env.example .env && source .env  # see .env.example

Exit 0 on full success, 1 if any model fails.
"""
from __future__ import annotations

import os
import sys
import time

try:
    import litellm
except ImportError:
    print("ERROR: litellm not installed. Run: pip install litellm")
    sys.exit(1)

# Suppress litellm verbose output
litellm.set_verbose = False

PROMPT = "Say hello in exactly 5 words."

MODELS = [
    {
        "id": "claude-haiku-4-5-20251001",
        # Standard name; also check the Hercules-specific alias used in
        # .env file (ANTHROPIC_API_KEY).
        "env_key": "ANTHROPIC_API_KEY",
        "env_key_aliases": ["CLAUDE_AHK_ANTHROPIC_API_KEY"],
        "description": "Anthropic Claude Haiku (budget)",
    },
    {
        "id": "gemini/gemini-2.5-flash",
        "env_key": "GEMINI_API_KEY",
        "env_key_aliases": [],
        "description": "Google Gemini 2.5 Flash (budget)",
    },
]


def check_key(env_var: str, aliases: list[str] | None = None) -> tuple[str, str] | tuple[None, None]:
    """Return (resolved_env_var_name, key_value) or (None, None) if not found.

    Checks env_var first, then falls through aliases in order. When a key is
    found via an alias it is also set under the canonical name so LiteLLM's
    env-var lookup finds it.
    """
    for name in [env_var] + (aliases or []):
        val = os.environ.get(name, "").strip()
        if val:
            if name != env_var:
                # Publish under the canonical name LiteLLM expects.
                os.environ[env_var] = val
            return name, val
    return None, None


def test_model(model: dict) -> bool:
    """Run a single completion test. Returns True on success."""
    model_id = model["id"]
    env_key = model["env_key"]
    description = model["description"]

    print(f"\n--- {description} ---")
    print(f"  Model : {model_id}")

    aliases = model.get("env_key_aliases", [])
    resolved_name, key = check_key(env_key, aliases)
    if not key:
        checked = [env_key] + aliases
        print(f"  FAIL  : none of {checked} set or non-empty in environment")
        return False

    print(f"  Key   : {resolved_name}={key[:8]}...{key[-4:]}")

    start = time.time()
    try:
        response = litellm.completion(
            model=model_id,
            messages=[{"role": "user", "content": PROMPT}],
            max_tokens=32,
            temperature=0.0,
        )
        latency = time.time() - start

        choice = response.choices[0]
        text = choice.message.content or ""
        usage = response.usage

        prompt_tokens = getattr(usage, "prompt_tokens", 0)
        completion_tokens = getattr(usage, "completion_tokens", 0)

        print(f"  OK    : latency={latency:.2f}s")
        print(f"  Text  : {text.strip()!r}")
        print(f"  Tokens: {prompt_tokens} in / {completion_tokens} out")
        return True

    except Exception as exc:
        latency = time.time() - start
        print(f"  FAIL  : {type(exc).__name__}: {exc}")
        print(f"  Time  : {latency:.2f}s")
        return False


def main() -> int:
    print("=" * 60)
    print("Hekaton G8 API Smoke Test")
    print(f"Prompt: {PROMPT!r}")
    print("=" * 60)

    results: list[tuple[str, bool]] = []
    for model in MODELS:
        ok = test_model(model)
        results.append((model["id"], ok))

    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    all_pass = True
    for model_id, ok in results:
        status = "PASS" if ok else "FAIL"
        if not ok:
            all_pass = False
        print(f"  {status}  {model_id}")

    print()
    if all_pass:
        print("All models passed. G8 API keys validated.")
        return 0
    else:
        print("One or more models failed. Check keys and connectivity.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
