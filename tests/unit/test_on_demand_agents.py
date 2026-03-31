"""Unit tests for on-demand support agent dispatcher.

Tests trigger conditions, ConsultResult dataclass, graceful degradation when
a persona port is missing, and prompt construction for each consultant.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from formations.on_demand import (
    ConsultResult,
    should_consult_command,
    should_consult_reasoner,
    should_consult_worker,
    should_consult_executor,
    consult_command,
    consult_reasoner,
    consult_worker,
    consult_executor,
)


# ---------------------------------------------------------------------------
# ConsultResult dataclass
# ---------------------------------------------------------------------------


class TestConsultResult:
    def test_fields_stored(self):
        r = ConsultResult(
            agent="worker",
            advisory="DEPENDENCY ADVISORY:\npandas needed",
            triggered_by="dependency_analysis",
            tokens_used=42,
        )
        assert r.agent == "worker"
        assert r.advisory == "DEPENDENCY ADVISORY:\npandas needed"
        assert r.triggered_by == "dependency_analysis"
        assert r.tokens_used == 42

    def test_tokens_used_defaults_zero(self):
        r = ConsultResult(agent="x", advisory="", triggered_by="test")
        assert r.tokens_used == 0

    def test_empty_advisory_is_falsy(self):
        r = ConsultResult(agent="command", advisory="", triggered_by="multi_task")
        assert not r.advisory

    def test_non_empty_advisory_is_truthy(self):
        r = ConsultResult(agent="command", advisory="TASK 1: SIMPLE - easy", triggered_by="x")
        assert r.advisory


# ---------------------------------------------------------------------------
# Trigger: should_consult_command
# ---------------------------------------------------------------------------


class TestShouldConsultCommand:
    def test_two_tasks_no_trigger(self):
        assert should_consult_command(task_count=2) is False

    def test_three_tasks_triggers(self):
        assert should_consult_command(task_count=3) is True

    def test_five_tasks_triggers(self):
        assert should_consult_command(task_count=5) is True

    def test_zero_tasks_no_trigger(self):
        assert should_consult_command(task_count=0) is False

    def test_extra_kwargs_ignored(self):
        # should not raise
        assert should_consult_command(task_count=3, irrelevant="ignored") is True


# ---------------------------------------------------------------------------
# Trigger: should_consult_reasoner
# ---------------------------------------------------------------------------


class TestShouldConsultReasoner:
    def test_high_score_no_trigger(self):
        assert should_consult_reasoner("logic error in loop", score=0.7) is False

    def test_score_exactly_06_no_trigger(self):
        assert should_consult_reasoner("algorithm is wrong", score=0.6) is False

    def test_low_score_logic_keyword_triggers(self):
        assert should_consult_reasoner("logic error in loop", score=0.4) is True

    def test_low_score_algorithm_keyword_triggers(self):
        assert should_consult_reasoner("algorithm is wrong", score=0.3) is True

    def test_low_score_approach_keyword_triggers(self):
        assert should_consult_reasoner("approach is flawed", score=0.1) is True

    def test_low_score_design_keyword_triggers(self):
        assert should_consult_reasoner("design is incorrect", score=0.0) is True

    def test_low_score_architecture_keyword_triggers(self):
        assert should_consult_reasoner("architecture needs fixing", score=0.2) is True

    def test_low_score_wrong_pattern_triggers(self):
        assert should_consult_reasoner("wrong pattern used here", score=0.1) is True

    def test_low_score_restructure_triggers(self):
        assert should_consult_reasoner("please restructure this code", score=0.0) is True

    def test_low_score_rethink_triggers(self):
        assert should_consult_reasoner("rethink your approach", score=0.2) is True

    def test_low_score_no_logic_keyword_no_trigger(self):
        # Score is low but feedback doesn't mention logic/algorithm issues
        assert should_consult_reasoner("missing semicolon on line 42", score=0.2) is False

    def test_keyword_case_insensitive(self):
        assert should_consult_reasoner("LOGIC ERROR detected", score=0.0) is True

    def test_extra_kwargs_ignored(self):
        assert should_consult_reasoner("logic error", score=0.1, extra="noop") is True


# ---------------------------------------------------------------------------
# Trigger: should_consult_worker
# ---------------------------------------------------------------------------


class TestShouldConsultWorker:
    def test_round_1_with_import_keyword_triggers(self):
        assert should_consult_worker("This task needs to import utils", round_n=1) is True

    def test_round_1_depends_on_triggers(self):
        assert should_consult_worker("This depends on the auth module", round_n=1) is True

    def test_round_1_integrat_triggers(self):
        assert should_consult_worker("Integration with existing service", round_n=1) is True

    def test_round_1_existing_triggers(self):
        assert should_consult_worker("Extend the existing User class", round_n=1) is True

    def test_round_1_multiple_files_triggers(self):
        assert should_consult_worker("Create multiple files for the API", round_n=1) is True

    def test_round_1_cross_module_triggers(self):
        assert should_consult_worker("cross-module communication required", round_n=1) is True

    def test_round_1_shared_triggers(self):
        assert should_consult_worker("shared state between components", round_n=1) is True

    def test_round_2_no_trigger(self):
        # Only fires on round 1
        assert should_consult_worker("This needs to import utils", round_n=2) is False

    def test_round_3_no_trigger(self):
        assert should_consult_worker("shared state between components", round_n=3) is False

    def test_round_1_simple_task_no_trigger(self):
        assert should_consult_worker("Write a hello world function", round_n=1) is False

    def test_keyword_case_insensitive(self):
        assert should_consult_worker("IMPORT pandas as pd", round_n=1) is True

    def test_extra_kwargs_ignored(self):
        assert should_consult_worker("import something", round_n=1, extra="noop") is True


# ---------------------------------------------------------------------------
# Trigger: should_consult_executor
# ---------------------------------------------------------------------------


class TestShouldConsultExecutor:
    def test_exit_code_zero_no_trigger(self):
        assert should_consult_executor(exit_code=0, test_output="All tests passed") is False

    def test_assertion_error_no_trigger(self):
        assert should_consult_executor(exit_code=1, test_output="AssertionError: 1 != 2") is False

    def test_assert_equal_no_trigger(self):
        assert should_consult_executor(exit_code=1, test_output="assertEqual failed") is False

    def test_assert_keyword_no_trigger(self):
        assert should_consult_executor(exit_code=1, test_output="assert x == y failed") is False

    def test_expected_keyword_no_trigger(self):
        assert should_consult_executor(exit_code=1, test_output="expected 5 but got 3") is False

    def test_got_keyword_no_trigger(self):
        assert should_consult_executor(exit_code=1, test_output="expected True, got False") is False

    def test_sigkill_triggers(self):
        assert should_consult_executor(exit_code=137, test_output="SIGKILL received") is True

    def test_segfault_triggers(self):
        assert should_consult_executor(exit_code=139, test_output="Segmentation fault (core dumped)") is True

    def test_timed_out_triggers(self):
        assert should_consult_executor(exit_code=1, test_output="Process timed out after 30s") is True

    def test_module_not_found_triggers(self):
        assert should_consult_executor(exit_code=1, test_output="Cannot find module 'express'") is True

    def test_module_not_found_error_triggers(self):
        assert should_consult_executor(exit_code=1, test_output="ModuleNotFoundError: No module named 'pandas'") is True

    def test_syntax_error_triggers(self):
        assert should_consult_executor(exit_code=1, test_output="SyntaxError: invalid syntax") is True

    def test_indentation_error_triggers(self):
        assert should_consult_executor(exit_code=1, test_output="IndentationError: unexpected indent") is True

    def test_no_tests_ran_triggers(self):
        assert should_consult_executor(exit_code=5, test_output="no tests ran") is True

    def test_extra_kwargs_ignored(self):
        assert should_consult_executor(exit_code=1, test_output="SyntaxError: bad", extra="noop") is True


# ---------------------------------------------------------------------------
# Helper: async backend mock
# ---------------------------------------------------------------------------


def _make_mock_backend(response: str = "mock response") -> AsyncMock:
    backend = AsyncMock()
    backend.generate = AsyncMock(return_value=response)
    return backend


def _run(coro):
    """Run a coroutine synchronously."""
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# consult_command
# ---------------------------------------------------------------------------


class TestConsultCommand:
    def test_missing_port_returns_empty_advisory(self):
        backend = _make_mock_backend("TASK 1: SIMPLE")
        result = _run(consult_command(
            backend,
            task_plan="plan text",
            persona_ports={},  # no "command" port
            system_prompt="You are Command",
        ))
        assert result.agent == "command"
        assert result.advisory == ""
        assert result.triggered_by == "multi_task"
        backend.generate.assert_not_called()

    def test_with_port_calls_backend(self):
        backend = _make_mock_backend("TASK 1: SIMPLE - easy\nTASK 2: COMPLEX - hard")
        result = _run(consult_command(
            backend,
            task_plan="plan with two tasks",
            persona_ports={"command": 8010},
            system_prompt="You are Command",
        ))
        assert result.agent == "command"
        assert result.advisory == "TASK 1: SIMPLE - easy\nTASK 2: COMPLEX - hard"
        assert result.triggered_by == "multi_task_routing"
        backend.generate.assert_called_once()

    def test_prompt_contains_task_plan(self):
        backend = _make_mock_backend("TASK 1: SIMPLE")
        _run(consult_command(
            backend,
            task_plan="MY SPECIAL PLAN",
            persona_ports={"command": 8010},
            system_prompt="You are Command",
        ))
        call_args = backend.generate.call_args
        # second positional arg is system_prompt, third is user_message
        user_message = call_args[0][2] if call_args[0] else call_args[1].get("user_message", "")
        assert "MY SPECIAL PLAN" in user_message

    def test_backend_exception_returns_empty_advisory(self):
        backend = AsyncMock()
        backend.generate = AsyncMock(side_effect=RuntimeError("vLLM down"))
        result = _run(consult_command(
            backend,
            task_plan="plan",
            persona_ports={"command": 8010},
            system_prompt="You are Command",
        ))
        assert result.advisory == ""
        assert result.agent == "command"


# ---------------------------------------------------------------------------
# consult_reasoner
# ---------------------------------------------------------------------------


class TestConsultReasoner:
    def test_missing_port_returns_empty_advisory(self):
        backend = _make_mock_backend("Use a dict instead of a list")
        result = _run(consult_reasoner(
            backend,
            task="Sort elements",
            auditor_feedback="algorithm is wrong",
            existing_code="def sort(x): return x",
            persona_ports={},
            system_prompt="You are Reasoner",
        ))
        assert result.agent == "reasoner"
        assert result.advisory == ""
        assert result.triggered_by == "logic_error"
        backend.generate.assert_not_called()

    def test_with_port_returns_advisory_with_prefix(self):
        backend = _make_mock_backend("Use binary search instead of linear scan")
        result = _run(consult_reasoner(
            backend,
            task="Implement search",
            auditor_feedback="algorithm is wrong",
            existing_code="def search(lst, x): return x in lst",
            persona_ports={"reasoner": 8011},
            system_prompt="You are Reasoner",
        ))
        assert result.agent == "reasoner"
        assert result.advisory.startswith("REASONING ADVISORY:")
        assert "Use binary search" in result.advisory
        assert result.triggered_by == "logic_error"

    def test_existing_code_truncated_to_3000(self):
        backend = _make_mock_backend("advice")
        long_code = "x = 1\n" * 1000  # way more than 3000 chars
        _run(consult_reasoner(
            backend,
            task="task",
            auditor_feedback="logic error",
            existing_code=long_code,
            persona_ports={"reasoner": 8011},
            system_prompt="sys",
        ))
        call_args = backend.generate.call_args
        user_message = call_args[0][2] if call_args[0] else call_args[1].get("user_message", "")
        # The truncated code block should not exceed 3000 chars of code content
        assert len(user_message) < len(long_code)

    def test_backend_exception_returns_empty_advisory(self):
        backend = AsyncMock()
        backend.generate = AsyncMock(side_effect=ValueError("bad request"))
        result = _run(consult_reasoner(
            backend,
            task="task",
            auditor_feedback="logic",
            existing_code="code",
            persona_ports={"reasoner": 8011},
            system_prompt="sys",
        ))
        assert result.advisory == ""


# ---------------------------------------------------------------------------
# consult_worker
# ---------------------------------------------------------------------------


class TestConsultWorker:
    def test_missing_port_returns_empty_advisory(self):
        backend = _make_mock_backend("Need: pandas, numpy")
        result = _run(consult_worker(
            backend,
            task="Process data",
            existing_files=["main.py", "utils.py"],
            persona_ports={},
            system_prompt="You are Worker",
        ))
        assert result.agent == "worker"
        assert result.advisory == ""
        assert result.triggered_by == "dependency_analysis"
        backend.generate.assert_not_called()

    def test_with_port_returns_advisory_with_prefix(self):
        backend = _make_mock_backend("Import from utils.py; need pandas")
        result = _run(consult_worker(
            backend,
            task="Process data",
            existing_files=["main.py", "utils.py"],
            persona_ports={"worker": 8012},
            system_prompt="You are Worker",
        ))
        assert result.agent == "worker"
        assert result.advisory.startswith("DEPENDENCY ADVISORY:")
        assert "Import from utils.py" in result.advisory
        assert result.triggered_by == "dependency_analysis"

    def test_empty_file_list_shows_none(self):
        backend = _make_mock_backend("No dependencies")
        _run(consult_worker(
            backend,
            task="New task",
            existing_files=[],
            persona_ports={"worker": 8012},
            system_prompt="sys",
        ))
        call_args = backend.generate.call_args
        user_message = call_args[0][2] if call_args[0] else call_args[1].get("user_message", "")
        assert "none" in user_message

    def test_file_list_included_in_prompt(self):
        backend = _make_mock_backend("ok")
        _run(consult_worker(
            backend,
            task="task",
            existing_files=["app.py", "models.py"],
            persona_ports={"worker": 8012},
            system_prompt="sys",
        ))
        call_args = backend.generate.call_args
        user_message = call_args[0][2] if call_args[0] else call_args[1].get("user_message", "")
        assert "app.py" in user_message
        assert "models.py" in user_message

    def test_backend_exception_returns_empty_advisory(self):
        backend = AsyncMock()
        backend.generate = AsyncMock(side_effect=ConnectionError("port closed"))
        result = _run(consult_worker(
            backend,
            task="task",
            existing_files=[],
            persona_ports={"worker": 8012},
            system_prompt="sys",
        ))
        assert result.advisory == ""


# ---------------------------------------------------------------------------
# consult_executor
# ---------------------------------------------------------------------------


class TestConsultExecutor:
    def test_missing_port_returns_empty_advisory(self):
        backend = _make_mock_backend("Missing package: pandas")
        result = _run(consult_executor(
            backend,
            test_output="ModuleNotFoundError: pandas",
            test_command="pytest tests/",
            files={"app.py": ""},
            persona_ports={},
            system_prompt="You are Executor",
        ))
        assert result.agent == "executor"
        assert result.advisory == ""
        assert result.triggered_by == "unclear_failure"
        backend.generate.assert_not_called()

    def test_with_port_returns_advisory_with_prefix(self):
        backend = _make_mock_backend("Install pandas: pip install pandas")
        result = _run(consult_executor(
            backend,
            test_output="ModuleNotFoundError: No module named 'pandas'",
            test_command="pytest tests/",
            files={"app.py": ""},
            persona_ports={"executor": 8013},
            system_prompt="You are Executor",
        ))
        assert result.agent == "executor"
        assert result.advisory.startswith("EXECUTOR ADVISORY:")
        assert "Install pandas" in result.advisory
        assert result.triggered_by == "unclear_test_failure"

    def test_test_output_truncated_to_2000(self):
        backend = _make_mock_backend("advice")
        long_output = "error line\n" * 500  # > 2000 chars
        _run(consult_executor(
            backend,
            test_output=long_output,
            test_command="pytest",
            files={},
            persona_ports={"executor": 8013},
            system_prompt="sys",
        ))
        call_args = backend.generate.call_args
        user_message = call_args[0][2] if call_args[0] else call_args[1].get("user_message", "")
        # user_message length must be less than the untruncated output length
        assert len(user_message) < len(long_output)

    def test_file_dict_included_in_prompt(self):
        backend = _make_mock_backend("ok")
        _run(consult_executor(
            backend,
            test_output="SyntaxError: bad syntax",
            test_command="pytest",
            files={"app.py": "code", "test_app.py": "tests"},
            persona_ports={"executor": 8013},
            system_prompt="sys",
        ))
        call_args = backend.generate.call_args
        user_message = call_args[0][2] if call_args[0] else call_args[1].get("user_message", "")
        assert "app.py" in user_message

    def test_backend_exception_returns_empty_advisory(self):
        backend = AsyncMock()
        backend.generate = AsyncMock(side_effect=TimeoutError("slow"))
        result = _run(consult_executor(
            backend,
            test_output="SyntaxError",
            test_command="pytest",
            files={},
            persona_ports={"executor": 8013},
            system_prompt="sys",
        ))
        assert result.advisory == ""

    def test_persona_called_as_executor(self):
        """generate() must be called with 'executor' as the persona name."""
        backend = _make_mock_backend("diagnosis")
        _run(consult_executor(
            backend,
            test_output="SyntaxError",
            test_command="pytest",
            files={},
            persona_ports={"executor": 8013},
            system_prompt="sys",
        ))
        call_args = backend.generate.call_args
        persona_arg = call_args[0][0] if call_args[0] else call_args[1].get("persona", "")
        assert persona_arg == "executor"
