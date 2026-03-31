"""Unit tests for speculative dual-Sapper execution.

Tests cover:
  - Both Sappers produce valid output → best structural score wins
  - Only primary produces output → primary wins
  - Only secondary produces output → secondary wins
  - Both fail to produce valid output → fall back to primary
  - Primary raises exception → secondary wins
  - Round 1 path: speculative_sapper raises ValueError (caller guards)
  - No Sapper_2 port: sapper_2_available() returns False

Mock VLLMBackend.generate is used throughout — no real LLM calls.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

import pytest

from speculative_sapper import (
    _structural_score,
    sapper_2_available,
    speculative_sapper,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

SAPPER_PASS_MULTI = (
    "VERDICT: PASS\n"
    "--- path: app.py ---\n"
    "from flask import Flask\n"
    "app = Flask(__name__)\n"
    "--- path: tests/test_app.py ---\n"
    "def test_home(): assert True\n"
    "--- end files ---\n"
    "TEST: python -m pytest tests/ -v\n"
)

SAPPER_PASS_SINGLE = (
    "VERDICT: PASS\n"
    "ARTIFACT:\n"
    "def solve(): return 42\n"
)

SAPPER_FAIL_SINGLE = (
    "VERDICT: FAIL\n"
    "ARTIFACT:\n"
    "def bad(): pass\n"
)

SAPPER_EMPTY = ""


class MockBackend:
    """Configurable async generate mock."""

    def __init__(self, responses: dict):
        self._responses = responses

    async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
        result = self._responses.get(persona, "")
        if isinstance(result, Exception):
            raise result
        return result


def _make_conversation(rounds: int = 1) -> list:
    conv = ["Build a Flask REST API with tests"]
    for i in range(rounds):
        conv.append(f"Reviewer FAIL (round {i + 1}): missing error handling")
    return conv


# ---------------------------------------------------------------------------
# _structural_score tests  (sync — no event loop needed)
# ---------------------------------------------------------------------------


class TestStructuralScore:
    def test_empty_parsed(self):
        parsed = {"files": {}, "artifact": "", "verdict": "UNKNOWN"}
        assert _structural_score(parsed) == 0

    def test_one_file_no_tests(self):
        parsed = {"files": {"app.py": "code"}, "verdict": "FAIL"}
        assert _structural_score(parsed) == 1

    def test_one_file_plus_test_file(self):
        parsed = {
            "files": {"app.py": "code", "tests/test_app.py": "test"},
            "verdict": "PASS",
        }
        # 2 files + 2 for test file + 1 for PASS verdict = 5
        assert _structural_score(parsed) == 5

    def test_pass_verdict_bonus(self):
        parsed = {"files": {"main.py": "x"}, "verdict": "PASS"}
        assert _structural_score(parsed) == 2  # 1 file + 1 PASS bonus

    def test_revised_verdict_bonus(self):
        parsed = {"files": {"main.py": "x"}, "verdict": "REVISED"}
        assert _structural_score(parsed) == 2

    def test_fail_verdict_no_bonus(self):
        parsed = {"files": {"main.py": "x"}, "verdict": "FAIL"}
        assert _structural_score(parsed) == 1

    def test_test_file_name_matching(self):
        # Any filename containing "test" (case-insensitive via lower()) gets +2
        parsed = {"files": {"TEST_utils.py": "x"}, "verdict": "FAIL"}
        assert _structural_score(parsed) == 3  # 1 file + 2 test bonus


# ---------------------------------------------------------------------------
# sapper_2_available tests  (sync — no event loop needed)
# ---------------------------------------------------------------------------


class TestSapper2Available:
    def test_none_ctx(self):
        assert sapper_2_available(None) is False

    def test_empty_ctx(self):
        assert sapper_2_available({}) is False

    def test_sapper_2_in_ports(self):
        ctx = {"persona_ports": {"sapper_2": 8001}}
        assert sapper_2_available(ctx) is True

    def test_sapper_2_in_prompts_only(self):
        # Unit tests set only prompts — should still activate
        ctx = {"prompts": {"sapper_2": "You are Sapper_2"}}
        assert sapper_2_available(ctx) is True

    def test_sapper_1_only_not_enough(self):
        ctx = {"persona_ports": {"sapper": 8000}}
        assert sapper_2_available(ctx) is False

    def test_other_agents_present_but_no_sapper_2(self):
        ctx = {
            "persona_ports": {"worker": 8002, "reasoner": 8003},
            "prompts": {"architect": "plan"},
        }
        assert sapper_2_available(ctx) is False

    def test_sapper_2_in_both_ports_and_prompts(self):
        ctx = {
            "persona_ports": {"sapper_2": 8001},
            "prompts": {"sapper_2": "You are Sapper_2"},
        }
        assert sapper_2_available(ctx) is True


# ---------------------------------------------------------------------------
# speculative_sapper core tests  (async)
# ---------------------------------------------------------------------------


class TestSpeculativeSapper:
    """Test the speculative_sapper() coroutine directly."""

    @pytest.mark.asyncio
    async def test_raises_on_round_1(self):
        """Round 1 is invalid — failure context does not exist yet."""
        backend = MockBackend({"sapper": SAPPER_PASS_SINGLE, "sapper_2": SAPPER_PASS_SINGLE})
        with pytest.raises(ValueError, match="round 1"):
            await speculative_sapper(
                backend=backend,
                task="task",
                conversation=["task"],
                primary_persona="sapper",
                primary_system_prompt="",
                secondary_persona="sapper_2",
                secondary_system_prompt="",
                round_n=1,
                round_timeout=5,
                events=[],
            )

    @pytest.mark.asyncio
    async def test_both_produce_output_best_wins(self):
        """When both Sappers produce valid output, higher structural score wins."""
        # Primary: single artifact (low score)
        # Secondary: multi-file with test (higher score)
        backend = MockBackend({
            "sapper": SAPPER_PASS_SINGLE,
            "sapper_2": SAPPER_PASS_MULTI,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        # Secondary has higher structural score (multi-file + test + PASS)
        assert "app.py" in parsed.get("files", {}), (
            f"Expected multi-file output from sapper_2, got files={parsed.get('files')}"
        )
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 2
        assert event["winner"] == "sapper_2"

    @pytest.mark.asyncio
    async def test_only_primary_produces_output(self):
        """When only primary produces valid output, primary wins."""
        backend = MockBackend({
            "sapper": SAPPER_PASS_SINGLE,
            "sapper_2": SAPPER_EMPTY,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert parsed["verdict"] == "PASS"
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 1
        assert event["winner"] == "sapper"

    @pytest.mark.asyncio
    async def test_only_secondary_produces_output(self):
        """When only secondary produces valid output, secondary wins."""
        backend = MockBackend({
            "sapper": SAPPER_EMPTY,
            "sapper_2": SAPPER_PASS_MULTI,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert "app.py" in parsed.get("files", {}), (
            f"Expected sapper_2 multi-file output, got {parsed.get('files')}"
        )
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 1
        assert event["winner"] == "sapper_2"

    @pytest.mark.asyncio
    async def test_both_fail_to_produce_output(self):
        """When both return empty/unparseable strings, fall back to primary raw."""
        backend = MockBackend({
            "sapper": SAPPER_EMPTY,
            "sapper_2": SAPPER_EMPTY,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 0
        assert event["winner"] == "none"
        # Parsed result should be a valid dict (even if verdict=UNKNOWN)
        assert isinstance(parsed, dict)
        assert "verdict" in parsed

    @pytest.mark.asyncio
    async def test_primary_exception_secondary_wins(self):
        """When primary raises, secondary result is used."""
        backend = MockBackend({
            "sapper": RuntimeError("vLLM OOM"),
            "sapper_2": SAPPER_PASS_MULTI,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert "app.py" in parsed.get("files", {}), (
            f"Expected sapper_2 output when primary raises, got {parsed.get('files')}"
        )
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 1
        assert event["winner"] == "sapper_2"
        assert event["primary_ok"] is False
        assert event["secondary_ok"] is True

    @pytest.mark.asyncio
    async def test_secondary_exception_primary_wins(self):
        """When secondary raises, primary result is used."""
        backend = MockBackend({
            "sapper": SAPPER_PASS_SINGLE,
            "sapper_2": ValueError("bad response"),
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert parsed["verdict"] == "PASS"
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["primary_ok"] is True
        assert event["secondary_ok"] is False
        assert event["winner"] == "sapper"

    @pytest.mark.asyncio
    async def test_both_exceptions_returns_empty_parsed(self):
        """When both raise, return empty parsed with parse_failed=True."""
        backend = MockBackend({
            "sapper": RuntimeError("primary OOM"),
            "sapper_2": RuntimeError("secondary OOM"),
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 0
        assert event["winner"] == "none"
        assert parsed.get("parse_failed") is True
        assert raw == ""

    @pytest.mark.asyncio
    async def test_round_3_works(self):
        """Speculative sapper is valid for any round >= 2."""
        backend = MockBackend({
            "sapper": SAPPER_PASS_SINGLE,
            "sapper_2": SAPPER_EMPTY,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=2),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=3,
            round_timeout=5,
            events=events,
        )
        assert parsed["verdict"] == "PASS"

    @pytest.mark.asyncio
    async def test_reasoning_advisory_hint_injected(self):
        """When REASONING ADVISORY appears in conversation, secondary gets the HINT."""
        conversation = [
            "Build API",
            "REASONING ADVISORY: try async pattern",
            "Reviewer FAIL (round 1): logic error",
        ]

        captured_secondary_msg: list = []

        class CapturingBackend:
            async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
                if persona == "sapper_2":
                    captured_secondary_msg.append(user_message)
                return SAPPER_PASS_SINGLE

        events: list = []
        await speculative_sapper(
            backend=CapturingBackend(),
            task="Build API",
            conversation=conversation,
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert captured_secondary_msg, "Secondary should have been called"
        assert "fundamentally different" in captured_secondary_msg[0].lower(), (
            f"Hint not injected: {captured_secondary_msg[0][:200]}"
        )

    @pytest.mark.asyncio
    async def test_no_hint_without_reasoning_advisory(self):
        """Without REASONING ADVISORY in conversation, secondary does not get hint."""
        conversation = [
            "Build API",
            "Reviewer FAIL (round 1): missing test",
        ]

        captured_secondary_msg: list = []

        class CapturingBackend:
            async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
                if persona == "sapper_2":
                    captured_secondary_msg.append(user_message)
                return SAPPER_PASS_SINGLE

        events: list = []
        await speculative_sapper(
            backend=CapturingBackend(),
            task="Build API",
            conversation=conversation,
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert captured_secondary_msg
        assert "fundamentally different" not in captured_secondary_msg[0].lower()

    @pytest.mark.asyncio
    async def test_event_structure(self):
        """speculative_sapper event has required fields."""
        backend = MockBackend({
            "sapper": SAPPER_PASS_SINGLE,
            "sapper_2": SAPPER_PASS_MULTI,
        })
        events: list = []
        await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        required_fields = {"ts", "kind", "round", "candidates", "winner",
                           "elapsed_ms", "primary_ok", "secondary_ok"}
        assert required_fields.issubset(event.keys()), (
            f"Missing fields: {required_fields - event.keys()}"
        )

    @pytest.mark.asyncio
    async def test_secondary_system_prompt_used(self):
        """Secondary Sapper receives its own system_prompt, not the primary's."""
        captured_prompts: dict = {}

        class CapturingBackend:
            async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
                captured_prompts[persona] = system_prompt
                return SAPPER_PASS_SINGLE

        events: list = []
        await speculative_sapper(
            backend=CapturingBackend(),
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="PRIMARY PROMPT",
            secondary_persona="sapper_2",
            secondary_system_prompt="SECONDARY PROMPT",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        assert captured_prompts.get("sapper") == "PRIMARY PROMPT"
        assert captured_prompts.get("sapper_2") == "SECONDARY PROMPT"

    @pytest.mark.asyncio
    async def test_parallel_execution_timing(self):
        """Both backends are called truly in parallel (not sequentially)."""
        DELAY = 0.05  # 50ms each

        class SlowBackend:
            async def generate(self, persona: str, system_prompt: str, user_message: str) -> str:
                await asyncio.sleep(DELAY)
                return SAPPER_PASS_SINGLE

        events: list = []
        t0 = time.perf_counter()
        await speculative_sapper(
            backend=SlowBackend(),
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        elapsed = time.perf_counter() - t0
        # Sequential would take ~100ms, parallel should be ~50ms. Allow 90ms margin.
        assert elapsed < DELAY * 1.9, (
            f"Calls appear sequential (elapsed={elapsed:.3f}s > {DELAY * 1.9:.3f}s)"
        )


# ---------------------------------------------------------------------------
# Integration: sapper_2_available + speculative_sapper together
# ---------------------------------------------------------------------------


class TestSpeculativeSapperIntegration:
    @pytest.mark.asyncio
    async def test_round_1_skips_speculation_via_available_check(self):
        """Caller logic: round_n < 2 → speculative_sapper raises ValueError."""
        ctx = {"prompts": {"sapper_2": "secondary prompt"}}
        assert sapper_2_available(ctx) is True
        # But speculative_sapper raises ValueError for round_n=1 — caller must guard.
        backend = MockBackend({"sapper": SAPPER_PASS_SINGLE, "sapper_2": SAPPER_PASS_SINGLE})
        with pytest.raises(ValueError):
            await speculative_sapper(
                backend=backend,
                task="t",
                conversation=["t"],
                primary_persona="sapper",
                primary_system_prompt="",
                secondary_persona="sapper_2",
                secondary_system_prompt="",
                round_n=1,
                round_timeout=5,
                events=[],
            )

    def test_without_sapper_2_port_returns_false(self):
        """sapper_2_available() is the caller-side gate for round 2+ check."""
        ctx = {"persona_ports": {"sapper": 8000, "worker": 8002}}
        assert sapper_2_available(ctx) is False

    @pytest.mark.asyncio
    async def test_full_speculative_path_primary_wins_single_file(self):
        """End-to-end: primary PASS single-file beats secondary FAIL."""
        backend = MockBackend({
            "sapper": SAPPER_PASS_SINGLE,
            "sapper_2": SAPPER_FAIL_SINGLE,
        })
        events: list = []
        parsed, raw = await speculative_sapper(
            backend=backend,
            task="task",
            conversation=_make_conversation(rounds=1),
            primary_persona="sapper",
            primary_system_prompt="",
            secondary_persona="sapper_2",
            secondary_system_prompt="",
            round_n=2,
            round_timeout=5,
            events=events,
        )
        # Both candidates have artifact; primary wins: PASS verdict (+1 bonus) vs FAIL (0)
        event = next(e for e in events if e["kind"] == "speculative_sapper")
        assert event["candidates"] == 2
        assert parsed["verdict"] == "PASS"
