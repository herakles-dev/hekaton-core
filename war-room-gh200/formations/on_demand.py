"""On-demand support agent dispatcher.

Calls support layer agents (Command, Worker, Reasoner, Executor) via
VLLMBackend when specific trigger conditions are met during the debate loop.
These agents are NOT in the ZMQ topology -- they're HTTP-called consultants.
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class ConsultResult:
    """Result from an on-demand agent consultation."""

    agent: str           # which agent was consulted
    advisory: str        # the advisory text to inject into Sapper context
    triggered_by: str    # what condition triggered the consultation
    tokens_used: int = 0


# ── Trigger Detection ────────────────────────────────────────────────────────


def should_consult_command(task_count: int, **kwargs) -> bool:
    """Command agent activates for multi-task projects (3+ tasks)."""
    return task_count >= 3


def should_consult_reasoner(auditor_feedback: str, score: float, **kwargs) -> bool:
    """Reasoner activates when Auditor flags logic/algorithm errors."""
    if score >= 0.6:
        return False  # not bad enough to need reasoning help
    logic_keywords = [
        "logic", "algorithm", "approach", "design", "architecture",
        "wrong pattern", "restructure", "rethink",
    ]
    feedback_lower = auditor_feedback.lower()
    return any(kw in feedback_lower for kw in logic_keywords)


def should_consult_worker(task_description: str, round_n: int, **kwargs) -> bool:
    """Worker activates on round 1 for tasks with complex dependencies."""
    if round_n != 1:
        return False  # only pre-Sapper on first round
    complexity_keywords = [
        "import", "depends on", "integrat", "existing",
        "multiple files", "cross-module", "shared",
    ]
    return any(kw in task_description.lower() for kw in complexity_keywords)


def should_consult_executor(exit_code: int, test_output: str, **kwargs) -> bool:
    """Executor activates when tests fail with unclear errors (not simple assertions)."""
    if exit_code == 0:
        return False  # tests passed, no help needed
    # Simple assertion failures don't need executor help.
    # Use word-boundary patterns to avoid false matches (e.g. "unexpected" ≠ "expected").
    import re as _re
    simple_patterns = [
        r"AssertionError",
        r"assertEqual",
        r"\bassert\b",
        r"\bexpected\b",
        r"\bgot\b",
    ]
    if any(_re.search(p, test_output) for p in simple_patterns):
        return False  # Sapper can fix these from Auditor feedback alone
    # Unclear errors need executor analysis
    unclear_patterns = [
        "SIGKILL", "Segmentation", "core dumped", "timed out",
        "Cannot find module", "ModuleNotFoundError",
        "SyntaxError", "IndentationError", "no tests ran",
    ]
    return any(p in test_output for p in unclear_patterns)


# ── Agent Calling ─────────────────────────────────────────────────────────────


async def consult_command(
    backend: Any,
    task_plan: str,
    persona_ports: dict,
    system_prompt: str,
) -> ConsultResult:
    """Ask Command to route tasks to primary vs secondary lane."""
    port = persona_ports.get("command")
    if not port:
        logger.debug("consult_command: no port for 'command', skipping")
        return ConsultResult(agent="command", advisory="", triggered_by="multi_task")

    user_msg = (
        f"The Architect produced this project plan:\n\n{task_plan}\n\n"
        "Classify each task as SIMPLE (can be handled by a 7B model) or "
        "COMPLEX (needs 14B model). Output format:\n"
        "TASK 1: SIMPLE|COMPLEX - reason\n"
        "TASK 2: SIMPLE|COMPLEX - reason\n..."
    )

    try:
        response = await backend.generate(
            "command",
            system_prompt,
            user_msg,
        )
    except Exception as exc:
        logger.warning("consult_command: generate failed (%s)", exc)
        return ConsultResult(agent="command", advisory="", triggered_by="multi_task")

    return ConsultResult(
        agent="command",
        advisory=response,
        triggered_by="multi_task_routing",
    )


async def consult_reasoner(
    backend: Any,
    task: str,
    auditor_feedback: str,
    existing_code: str,
    persona_ports: dict,
    system_prompt: str,
) -> ConsultResult:
    """Ask Reasoner to analyze a logic error and recommend approach."""
    port = persona_ports.get("reasoner")
    if not port:
        logger.debug("consult_reasoner: no port for 'reasoner', skipping")
        return ConsultResult(agent="reasoner", advisory="", triggered_by="logic_error")

    user_msg = (
        f"TASK: {task}\n\n"
        f"AUDITOR FEEDBACK: {auditor_feedback}\n\n"
        f"CURRENT CODE:\n{existing_code[:3000]}\n\n"
        "Analyze the logic error. What is the correct approach? "
        "Be specific -- name the function and the fix."
    )

    try:
        response = await backend.generate(
            "reasoner",
            system_prompt,
            user_msg,
        )
    except Exception as exc:
        logger.warning("consult_reasoner: generate failed (%s)", exc)
        return ConsultResult(agent="reasoner", advisory="", triggered_by="logic_error")

    return ConsultResult(
        agent="reasoner",
        advisory=f"REASONING ADVISORY:\n{response}",
        triggered_by="logic_error",
    )


async def consult_worker(
    backend: Any,
    task: str,
    existing_files: list,
    persona_ports: dict,
    system_prompt: str,
) -> ConsultResult:
    """Ask Worker for dependency analysis before Sapper starts."""
    port = persona_ports.get("worker")
    if not port:
        logger.debug("consult_worker: no port for 'worker', skipping")
        return ConsultResult(agent="worker", advisory="", triggered_by="dependency_analysis")

    files_str = ", ".join(existing_files) if existing_files else "none"
    user_msg = (
        f"TASK: {task}\n\n"
        f"EXISTING PROJECT FILES: {files_str}\n\n"
        "Analyze what imports and dependencies this task needs. "
        "List: (1) which existing files to import from, "
        "(2) which packages are needed (from pre-installed list only), "
        "(3) any integration points with existing code."
    )

    try:
        response = await backend.generate(
            "worker",
            system_prompt,
            user_msg,
        )
    except Exception as exc:
        logger.warning("consult_worker: generate failed (%s)", exc)
        return ConsultResult(agent="worker", advisory="", triggered_by="dependency_analysis")

    return ConsultResult(
        agent="worker",
        advisory=f"DEPENDENCY ADVISORY:\n{response}",
        triggered_by="dependency_analysis",
    )


async def consult_executor(
    backend: Any,
    test_output: str,
    test_command: str,
    files: dict,
    persona_ports: dict,
    system_prompt: str,
) -> ConsultResult:
    """Ask Executor to analyze unclear test failures."""
    port = persona_ports.get("executor")
    if not port:
        logger.debug("consult_executor: no port for 'executor', skipping")
        return ConsultResult(agent="executor", advisory="", triggered_by="unclear_failure")

    # Truncate test output to fit context
    truncated_output = test_output[:2000] if len(test_output) > 2000 else test_output
    file_list = ", ".join(files.keys()) if files else "none"

    user_msg = (
        f"TEST COMMAND: {test_command}\n\n"
        f"TEST OUTPUT (exit code != 0):\n{truncated_output}\n\n"
        f"PROJECT FILES: {file_list}\n\n"
        "Diagnose this test failure. Is it: "
        "(a) a missing package, (b) a configuration error, "
        "(c) a code bug, or (d) a test environment issue? "
        "Provide a specific fix recommendation."
    )

    try:
        response = await backend.generate(
            "executor",
            system_prompt,
            user_msg,
        )
    except Exception as exc:
        logger.warning("consult_executor: generate failed (%s)", exc)
        return ConsultResult(agent="executor", advisory="", triggered_by="unclear_failure")

    return ConsultResult(
        agent="executor",
        advisory=f"EXECUTOR ADVISORY:\n{response}",
        triggered_by="unclear_test_failure",
    )
