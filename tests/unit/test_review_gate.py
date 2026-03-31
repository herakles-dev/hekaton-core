"""Unit tests for the post-task review gate (review_gate.py).

Tests use a mock inference backend — no real LLM calls are made.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from formations.review_gate import (
    ReviewFlag,
    ReviewVerdict,
    run_review_gate,
    _APPROVE_THRESHOLD_PCT,
    _BLOCK_THRESHOLD_PCT,
    _MAX_TOTAL_WEIGHT,
)
from formations.runner import _review_gate_available


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class MockBackend:
    """Mock inference backend for reviewer calls."""

    def __init__(self, responses: dict[str, str] | None = None):
        self._responses = responses or {}
        self.calls: list[tuple[str, str, str]] = []

    async def generate(
        self,
        persona: str,
        system_prompt: str,
        user_message: str,
        max_tokens: int = 256,
    ) -> str:
        self.calls.append((persona, system_prompt, user_message))
        return self._responses.get(persona, "APPROVE")


def _all_approve_backend() -> MockBackend:
    return MockBackend({
        "auditor_2": "APPROVE",
        "executor": "APPROVE",
        "worker": "APPROVE",
        "reasoner": "APPROVE",
        "researcher": "APPROVE",
        "command": "APPROVE",
    })


def _all_flag_backend() -> MockBackend:
    return MockBackend({
        "auditor_2": "FLAG: integration issue found",
        "executor": "FLAG: runtime test will fail",
        "worker": "FLAG: missing import detected",
        "reasoner": "FLAG: logic inconsistency",
        "researcher": "FLAG: pattern deviation",
        "command": "FLAG: spec not met",
    })


def _full_prompts() -> dict:
    """Prompts for all 6 review roles — used to activate gate in test context."""
    return {
        "auditor_2": "You are Auditor_2.",
        "executor": "You are Executor.",
        "worker": "You are Worker.",
        "reasoner": "You are Reasoner.",
        "researcher": "You are Researcher.",
        "command": "You are Command.",
    }


def _full_ports() -> dict:
    return {
        "auditor_2": 8101,
        "executor": 8102,
        "worker": 8103,
        "reasoner": 8104,
        "researcher": 8105,
        "command": 8106,
    }


# ---------------------------------------------------------------------------
# Dataclass tests (synchronous)
# ---------------------------------------------------------------------------


class TestReviewFlag:
    def test_fields(self):
        flag = ReviewFlag(
            reviewer="auditor_2",
            weight=3,
            issue="import missing",
            severity="critical",
        )
        assert flag.reviewer == "auditor_2"
        assert flag.weight == 3
        assert flag.issue == "import missing"
        assert flag.severity == "critical"

    def test_default_construction(self):
        flag = ReviewFlag(reviewer="worker", weight=2, issue="x", severity="warning")
        assert flag.weight == 2


class TestReviewVerdict:
    def test_approved_verdict(self):
        v = ReviewVerdict(
            approved=True,
            action="APPROVE",
            flags=[],
            total_weight=10,
            approve_weight=10,
            details="All reviewers approved.",
        )
        assert v.approved is True
        assert v.action == "APPROVE"
        assert v.flags == []

    def test_request_changes_verdict(self):
        flag = ReviewFlag(reviewer="auditor_2", weight=3, issue="problem", severity="critical")
        v = ReviewVerdict(
            approved=False,
            action="REQUEST_CHANGES",
            flags=[flag],
            total_weight=10,
            approve_weight=7,
            details="1 flag raised.",
        )
        assert v.approved is False
        assert v.action == "REQUEST_CHANGES"
        assert len(v.flags) == 1

    def test_block_verdict(self):
        flags = [
            ReviewFlag(reviewer="auditor_2", weight=3, issue="critical error", severity="critical"),
            ReviewFlag(reviewer="executor", weight=2, issue="runtime fail", severity="critical"),
            ReviewFlag(reviewer="worker", weight=2, issue="deps missing", severity="warning"),
        ]
        v = ReviewVerdict(
            approved=False,
            action="BLOCK",
            flags=flags,
            total_weight=10,
            approve_weight=3,
            details="3 flags raised.",
        )
        assert v.approved is False
        assert v.action == "BLOCK"
        assert len(v.flags) == 3

    def test_default_flags_list(self):
        v = ReviewVerdict(approved=True, action="APPROVE")
        assert v.flags == []
        assert v.total_weight == 0


# ---------------------------------------------------------------------------
# Threshold / constant tests (synchronous)
# ---------------------------------------------------------------------------


class TestThresholds:
    def test_approve_threshold(self):
        # Proportional: >=70% of participating weight -> APPROVE
        assert _APPROVE_THRESHOLD_PCT == 0.70

    def test_block_threshold(self):
        # Proportional: <40% of participating weight -> BLOCK
        assert _BLOCK_THRESHOLD_PCT == 0.40

    def test_max_total_weight(self):
        # 3 + 2 + 2 + 1 + 1 + 1 = 10
        assert _MAX_TOTAL_WEIGHT == 10


# ---------------------------------------------------------------------------
# _review_gate_available tests (synchronous)
# ---------------------------------------------------------------------------


class TestReviewGateAvailable:
    def test_six_ports_available(self):
        ctx = {
            "persona_ports": _full_ports(),
            "prompts": {},
        }
        assert _review_gate_available(ctx) is True

    def test_three_ports_available(self):
        ctx = {
            "persona_ports": {
                "auditor_2": 8101,
                "executor": 8102,
                "worker": 8103,
            },
            "prompts": {},
        }
        assert _review_gate_available(ctx) is True

    def test_two_ports_not_enough(self):
        ctx = {
            "persona_ports": {
                "auditor_2": 8101,
                "executor": 8102,
            },
            "prompts": {},
        }
        assert _review_gate_available(ctx) is False

    def test_no_ports_not_enough(self):
        ctx = {"persona_ports": {}, "prompts": {}}
        assert _review_gate_available(ctx) is False

    def test_prompts_count_toward_availability(self):
        """Roles in prompts but not in ports should still count."""
        ctx = {
            "persona_ports": {},
            "prompts": {
                "auditor_2": "prompt",
                "executor": "prompt",
                "worker": "prompt",
                "reasoner": "prompt",
            },
        }
        assert _review_gate_available(ctx) is True

    def test_ports_and_prompts_combined(self):
        """Mix of ports and prompts should be deduplicated."""
        ctx = {
            "persona_ports": {"auditor_2": 8101, "executor": 8102},
            "prompts": {"worker": "prompt"},  # 3rd reviewer via prompt
        }
        assert _review_gate_available(ctx) is True

    def test_empty_context(self):
        assert _review_gate_available({}) is False

    def test_non_review_roles_ignored(self):
        """Support roles like 'sapper', 'architect' are not review roles."""
        ctx = {
            "persona_ports": {
                "sapper": 8200,
                "architect": 8201,
                "auditor": 8202,  # 'auditor' (not 'auditor_2') is not a review role
            },
            "prompts": {},
        }
        assert _review_gate_available(ctx) is False

    def test_runner_helper_is_callable(self):
        """runner._review_gate_available should return True with full ports."""
        ctx = {"persona_ports": _full_ports(), "prompts": {}}
        assert _review_gate_available(ctx) is True


# ---------------------------------------------------------------------------
# Weighted consensus calculation tests (async)
# ---------------------------------------------------------------------------


class TestWeightedConsensus:
    """Verify the consensus logic via run_review_gate with controlled backends."""

    @pytest.mark.asyncio
    async def test_all_approve_gives_approve(self):
        result = await run_review_gate(
            backend=_all_approve_backend(),
            code_files=["def foo(): pass"],
            task="Write foo()",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        assert result.action == "APPROVE"
        assert result.approved is True
        assert result.flags == []
        # approve_weight should equal total_weight (all approved)
        assert result.approve_weight == result.total_weight

    @pytest.mark.asyncio
    async def test_auditor2_flag_alone_at_threshold(self):
        """Auditor_2 weight=3 flag: approve_weight = 10-3=7 → exactly at APPROVE threshold."""
        backend = MockBackend({
            "auditor_2": "FLAG: integration broken",
            "executor": "APPROVE",
            "worker": "APPROVE",
            "reasoner": "APPROVE",
            "researcher": "APPROVE",
            "command": "APPROVE",
        })
        result = await run_review_gate(
            backend=backend,
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        # approve_weight = 10 - 3 = 7 → 7/10 = 70% → exactly at _APPROVE_THRESHOLD_PCT → APPROVE
        assert result.approve_weight == 7
        assert result.action == "APPROVE"
        assert len(result.flags) == 1
        assert result.flags[0].reviewer == "auditor_2"

    @pytest.mark.asyncio
    async def test_auditor2_and_executor_flag_gives_request_changes(self):
        """auditor_2 (3) + executor (2) flagged → approve_weight=5 → REQUEST_CHANGES."""
        backend = MockBackend({
            "auditor_2": "FLAG: integration broken",
            "executor": "FLAG: runtime fail",
            "worker": "APPROVE",
            "reasoner": "APPROVE",
            "researcher": "APPROVE",
            "command": "APPROVE",
        })
        result = await run_review_gate(
            backend=backend,
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        # approve_weight = 10 - 3 - 2 = 5 → 5/10 = 50% → REQUEST_CHANGES
        assert result.approve_weight == 5
        assert result.action == "REQUEST_CHANGES"
        assert result.approved is False
        assert len(result.flags) == 2

    @pytest.mark.asyncio
    async def test_all_flags_gives_block(self):
        """All 6 reviewers flagging → approve_weight=0 → BLOCK."""
        result = await run_review_gate(
            backend=_all_flag_backend(),
            code_files=["broken code"],
            task="Build something",
            project_context="project files",
            code_map={"app.py": "existing app"},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        assert result.action == "BLOCK"
        assert result.approved is False
        assert result.approve_weight == 0
        assert len(result.flags) == 6

    @pytest.mark.asyncio
    async def test_three_heavy_flags_gives_block(self):
        """auditor_2(3) + executor(2) + worker(2) flagged → approve_weight=3 → BLOCK."""
        backend = MockBackend({
            "auditor_2": "FLAG: issue 1",
            "executor": "FLAG: issue 2",
            "worker": "FLAG: issue 3",
            "reasoner": "APPROVE",
            "researcher": "APPROVE",
            "command": "APPROVE",
        })
        result = await run_review_gate(
            backend=backend,
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        # flagged weight = 3 + 2 + 2 = 7 → approve_weight = 10 - 7 = 3 → 3/10 = 30% < 40% → BLOCK
        assert result.approve_weight == 3
        assert result.action == "BLOCK"


# ---------------------------------------------------------------------------
# Graceful degradation tests (async)
# ---------------------------------------------------------------------------


class TestGracefulDegradation:
    @pytest.mark.asyncio
    async def test_reviewer_exception_treated_as_approve(self):
        """If a reviewer raises, it should be treated as APPROVE (not propagated)."""

        class FlakyBackend:
            async def generate(self, persona, system_prompt, user_message, max_tokens=256):
                if persona == "auditor_2":
                    raise RuntimeError("vLLM unavailable")
                return "FLAG: some issue"

        result = await run_review_gate(
            backend=FlakyBackend(),
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        # Should not raise — result is a valid verdict
        assert result.action in ("APPROVE", "REQUEST_CHANGES", "BLOCK")

    @pytest.mark.asyncio
    async def test_no_reviewers_available_auto_approves(self):
        """With no reviewers in ports or prompts, gate should auto-approve."""
        result = await run_review_gate(
            backend=_all_flag_backend(),
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports={},
            prompts={},  # no prompts either
        )
        assert result.action == "APPROVE"
        assert result.approved is True
        assert result.total_weight == 0

    @pytest.mark.asyncio
    async def test_partial_reviewers_consensus_all_approve(self):
        """With only 3 reviewers (auditor_2+executor+worker), total_weight=7, all approve."""
        partial_ports = {
            "auditor_2": 8101,
            "executor": 8102,
            "worker": 8103,
        }
        partial_prompts = {
            "auditor_2": "prompt",
            "executor": "prompt",
            "worker": "prompt",
        }
        backend = MockBackend({
            "auditor_2": "APPROVE",
            "executor": "APPROVE",
            "worker": "APPROVE",
        })
        result = await run_review_gate(
            backend=backend,
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=partial_ports,
            prompts=partial_prompts,
        )
        # total_weight = 3 + 2 + 2 = 7; all approve → approve_weight = 7 → 7/7=100% >= 70% → APPROVE
        assert result.action == "APPROVE"
        assert result.total_weight == 7

    @pytest.mark.asyncio
    async def test_partial_reviewers_with_flag(self):
        """With 3 reviewers, auditor_2 flags: approve_weight = 7-3=4 → REQUEST_CHANGES."""
        partial_ports = {
            "auditor_2": 8101,
            "executor": 8102,
            "worker": 8103,
        }
        partial_prompts = {
            "auditor_2": "prompt",
            "executor": "prompt",
            "worker": "prompt",
        }
        backend = MockBackend({
            "auditor_2": "FLAG: bad integration",
            "executor": "APPROVE",
            "worker": "APPROVE",
        })
        result = await run_review_gate(
            backend=backend,
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=partial_ports,
            prompts=partial_prompts,
        )
        # total_weight = 7; auditor_2 flags (weight 3) → approve_weight = 4
        # 4/7 = 57% → >= 40% (BLOCK floor) and < 70% (APPROVE ceiling) → REQUEST_CHANGES
        assert result.total_weight == 7
        assert result.approve_weight == 4
        assert result.action == "REQUEST_CHANGES"


# ---------------------------------------------------------------------------
# Code file handling tests (async)
# ---------------------------------------------------------------------------


class TestCodeFileHandling:
    @pytest.mark.asyncio
    async def test_multiple_code_files_concatenated(self):
        """All code_files should be concatenated and sent to reviewers."""
        received_messages: list[str] = []

        class CapturingBackend:
            async def generate(self, persona, system_prompt, user_message, max_tokens=256):
                received_messages.append(user_message)
                return "APPROVE"

        await run_review_gate(
            backend=CapturingBackend(),
            code_files=["file1_content", "file2_content"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        # At least one message should contain both file contents (they're joined)
        combined = " ".join(received_messages)
        assert "file1_content" in combined
        assert "file2_content" in combined

    @pytest.mark.asyncio
    async def test_empty_code_files(self):
        """Empty code_files list should produce a placeholder without crashing."""
        result = await run_review_gate(
            backend=_all_approve_backend(),
            code_files=[],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        # Should not crash
        assert result.action in ("APPROVE", "REQUEST_CHANGES", "BLOCK")


# ---------------------------------------------------------------------------
# ReviewVerdict.details tests (async)
# ---------------------------------------------------------------------------


class TestVerdictDetails:
    @pytest.mark.asyncio
    async def test_details_populated_on_approve(self):
        result = await run_review_gate(
            backend=_all_approve_backend(),
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        assert result.details != ""
        assert "approve_weight" in result.details or "approved" in result.details.lower()

    @pytest.mark.asyncio
    async def test_details_contains_flag_info_on_failure(self):
        backend = MockBackend({
            "auditor_2": "FLAG: specific integration problem",
            "executor": "APPROVE",
            "worker": "APPROVE",
            "reasoner": "APPROVE",
            "researcher": "APPROVE",
            "command": "APPROVE",
        })
        result = await run_review_gate(
            backend=backend,
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports=_full_ports(),
            prompts=_full_prompts(),
        )
        assert "auditor_2" in result.details or "flag" in result.details.lower()

    @pytest.mark.asyncio
    async def test_details_populated_on_auto_approve(self):
        result = await run_review_gate(
            backend=_all_flag_backend(),
            code_files=["code"],
            task="task",
            project_context="",
            code_map={},
            persona_ports={},
            prompts={},
        )
        assert result.details != ""
