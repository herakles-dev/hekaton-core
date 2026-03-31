"""Unit tests for the hybrid router integration in project_runner.py.

Verifies that:
  - Routing decisions are computed before each mission/task starts.
  - Cost summary is printed after all missions complete.
  - --no-router path skips the router entirely.
  - Graceful degradation when HybridRouter init fails.

No network, vLLM, ZMQ, or database I/O is required.  All heavy
dependencies (run_debate, VLLMBackend, workspace, executor) are mocked.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch, call

import pytest


# ---------------------------------------------------------------------------
# Helpers — build minimal mock objects
# ---------------------------------------------------------------------------

def _make_routing_decisions(provider: str = "local") -> dict:
    """Return a realistic routing-decisions dict including scribe (API-only)."""
    from router import RoutingDecision
    # Scribe is always API-only regardless of provider arg for other personas
    personas = ("architect", "sapper", "auditor", "scribe")
    model_ids = {
        "local": {
            "architect": "ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4",
            "sapper": "Qwen/Qwen2.5-Coder-32B-Instruct-AWQ",
            "auditor": "Qwen/Qwen2.5-Coder-14B-Instruct-AWQ",
            "scribe": "gemini/gemini-2.5-flash",  # scribe is always API
        },
        "api": {
            "architect": "gemini/gemini-2.5-pro",
            "sapper": "gemini/gemini-2.5-pro",
            "auditor": "gemini/gemini-2.5-flash",
            "scribe": "gemini/gemini-2.5-flash",
        },
    }
    decisions = {}
    for p in personas:
        # Scribe is always API-only — override provider arg
        effective_provider = "api" if p == "scribe" else provider
        decisions[p] = RoutingDecision(
            provider=effective_provider,
            model_id=model_ids["api"][p] if p == "scribe" else model_ids[provider][p],
            persona=p,
            rationale="test",
            estimated_cost=0.0,
        )
    return decisions


def _make_sitrep(verdict: str = "PASS", rounds: int = 2) -> SimpleNamespace:
    """Return a minimal Sitrep-like object."""
    return SimpleNamespace(
        final_verdict=verdict,
        final_score=1.0 if verdict == "PASS" else 0.2,
        rounds_taken=rounds,
        total_ms=500.0,
        approved_artifact="print('hello')",
    )


# ---------------------------------------------------------------------------
# Core test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def mock_run_debate(monkeypatch):
    """Replace run_debate with an async mock that returns a passing sitrep."""
    import project_runner as pr

    sitrep = _make_sitrep("PASS", rounds=2)
    mock = AsyncMock(return_value=sitrep)
    monkeypatch.setattr(pr, "run_debate", mock)
    return mock


@pytest.fixture()
def mock_vllm(monkeypatch):
    """Replace VLLMBackend with a lightweight mock."""
    import project_runner as pr

    inst = MagicMock()
    inst.generate = AsyncMock(return_value=(
        "PROJECT: Test Project\n"
        "TASKS:\n"
        "1. Write a hello-world script\n"
        "TEST_COMMAND: python -m pytest tests/ -v\n"
        "LANGUAGE: python\n"
    ))
    inst.close = AsyncMock()
    monkeypatch.setattr(pr, "VLLMBackend", MagicMock(return_value=inst))
    return inst


@pytest.fixture()
def mock_logger(monkeypatch):
    """Replace DebateLogger with a no-op."""
    import project_runner as pr

    inst = MagicMock()
    inst.close = MagicMock()
    monkeypatch.setattr(pr, "DebateLogger", MagicMock(return_value=inst))
    return inst


@pytest.fixture()
def mock_router(monkeypatch):
    """Inject a predictable HybridRouter mock that routes all personas local."""
    import project_runner as pr

    decisions = _make_routing_decisions("local")
    router_inst = MagicMock()
    router_inst.route_mission = MagicMock(return_value=decisions)
    router_inst.status = MagicMock(return_value={
        "strategy": "confidence-first",
        "local_models": [1, 2, 3],  # 3 models → len = 3
        "api_configured": False,
    })

    monkeypatch.setattr(pr, "HAS_ROUTER", True)
    monkeypatch.setattr(pr, "HybridRouter", MagicMock(return_value=router_inst))
    return router_inst


@pytest.fixture()
def mock_cost_tracker(monkeypatch):
    """Inject a CostTracker mock with a predictable session_summary."""
    import project_runner as pr

    tracker_inst = MagicMock()
    tracker_inst.record = MagicMock(return_value=0.0)
    tracker_inst.session_summary = MagicMock(return_value={
        "total_calls": 4,
        "local_calls": 3,
        "api_calls": 1,   # scribe always goes to API
        "total_cost": 0.0,
        "api_baseline_cost": 0.05,
        "savings_pct": 75.0,
        "total_prompt_tokens": 16000,
        "total_completion_tokens": 8000,
        "cost_by_persona": {},
        "cost_by_provider": {"local": 0.0, "api": 0.0},
    })

    monkeypatch.setattr(pr, "CostTracker", MagicMock(return_value=tracker_inst))
    return tracker_inst


# ---------------------------------------------------------------------------
# Disable optional subsystems so tests stay unit-level
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def disable_optional_subsystems(monkeypatch):
    """Disable executor, workspace, athenaeum — not under test here."""
    import project_runner as pr
    monkeypatch.setattr(pr, "HAS_EXECUTOR", False)
    monkeypatch.setattr(pr, "HAS_WORKSPACE", False)
    monkeypatch.setattr(pr, "HAS_ATHENAEUM", False)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestRouterCalledBeforeMission:
    """route_mission() must be called before run_debate() for each task."""

    @pytest.mark.asyncio
    async def test_route_mission_called_once_per_task(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """With one task in the decomposition, route_mission is called exactly once."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        assert mock_router.route_mission.call_count == 1
        # run_debate is also called exactly once
        assert mock_run_debate.call_count == 1

    @pytest.mark.asyncio
    async def test_route_mission_called_before_debate(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """route_mission must be invoked before run_debate in the call order."""
        import project_runner as pr

        call_order: list[str] = []

        mock_router.route_mission.side_effect = (
            lambda *a, **kw: call_order.append("route_mission") or _make_routing_decisions("local")
        )
        mock_run_debate.side_effect = (
            lambda *a, **kw: call_order.append("run_debate")
        )
        # run_debate is async — restore AsyncMock behaviour
        async def debate_side_effect(*a, **kw):
            call_order.append("run_debate")
            return _make_sitrep("PASS")
        mock_run_debate.side_effect = debate_side_effect

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        assert call_order.index("route_mission") < call_order.index("run_debate"), (
            f"route_mission must precede run_debate; order was: {call_order}"
        )

    @pytest.mark.asyncio
    async def test_route_mission_receives_task_and_language(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """route_mission is called with the individual task description and language."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        args, kwargs = mock_router.route_mission.call_args
        # First positional arg is the task description, language is keyword
        assert "hello-world" in args[0].lower() or "hello" in args[0].lower()
        assert kwargs.get("language") == "python" or (args[1] if len(args) > 1 else None) == "python"


class TestCostSummaryPrinted:
    """session_summary() must be called and its output printed after all missions."""

    @pytest.mark.asyncio
    async def test_session_summary_called(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """session_summary() is called exactly once after the project loop finishes."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        assert mock_cost_tracker.session_summary.call_count == 1

    @pytest.mark.asyncio
    async def test_cost_summary_in_stdout(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker,
        tmp_path, capsys
    ):
        """Cost summary section appears in stdout output."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        captured = capsys.readouterr().out
        assert "ROUTING COST SUMMARY" in captured
        assert "Savings" in captured

    @pytest.mark.asyncio
    async def test_cost_tracker_record_called_per_persona(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """CostTracker.record is called once per persona per task."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        # 4 personas (architect, sapper, auditor, scribe), 1 task → exactly 4 record() calls
        assert mock_cost_tracker.record.call_count == 4

        recorded_personas = {c.kwargs["persona"] for c in mock_cost_tracker.record.call_args_list}
        assert recorded_personas == {"architect", "sapper", "auditor", "scribe"}


class TestNoRouterFlag:
    """--no-router / use_router=False must bypass the router entirely."""

    @pytest.mark.asyncio
    async def test_router_not_instantiated_when_disabled(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """HybridRouter() constructor must not be called when use_router=False."""
        import project_runner as pr

        pr.HybridRouter.reset_mock()

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=False,
        )

        pr.HybridRouter.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_router_skips_cost_summary(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker,
        tmp_path, capsys
    ):
        """When router is disabled, no cost summary section is printed."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=False,
        )

        captured = capsys.readouterr().out
        assert "ROUTING COST SUMMARY" not in captured

    @pytest.mark.asyncio
    async def test_no_router_run_debate_still_called(
        self, mock_run_debate, mock_vllm, mock_logger, mock_router, mock_cost_tracker, tmp_path
    ):
        """Disabling the router must not break the debate loop execution."""
        import project_runner as pr

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=False,
        )

        assert mock_run_debate.call_count >= 1


class TestRouterInitFailure:
    """When HybridRouter raises at init, the runner proceeds with all-local."""

    @pytest.mark.asyncio
    async def test_router_init_failure_continues(
        self, mock_run_debate, mock_vllm, mock_logger, mock_cost_tracker,
        monkeypatch, tmp_path
    ):
        """If HybridRouter() raises, run_project proceeds and still calls run_debate."""
        import project_runner as pr

        monkeypatch.setattr(pr, "HAS_ROUTER", True)
        monkeypatch.setattr(pr, "HybridRouter", MagicMock(side_effect=RuntimeError("no config")))

        result = await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        # Debate loop must still run
        assert mock_run_debate.call_count >= 1

    @pytest.mark.asyncio
    async def test_router_init_failure_warns(
        self, mock_run_debate, mock_vllm, mock_logger, mock_cost_tracker,
        monkeypatch, tmp_path, capsys
    ):
        """If HybridRouter() raises, a warning is printed to stdout."""
        import project_runner as pr

        monkeypatch.setattr(pr, "HAS_ROUTER", True)
        monkeypatch.setattr(pr, "HybridRouter", MagicMock(side_effect=RuntimeError("no config")))

        await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        captured = capsys.readouterr().out
        assert "init failed" in captured or "all-local" in captured


class TestRouterUnavailable:
    """When router package is not installed (HAS_ROUTER=False), run gracefully."""

    @pytest.mark.asyncio
    async def test_has_router_false_skips_routing(
        self, mock_run_debate, mock_vllm, mock_logger,
        monkeypatch, tmp_path
    ):
        """With HAS_ROUTER=False, run_debate still executes and no routing is attempted."""
        import project_runner as pr

        monkeypatch.setattr(pr, "HAS_ROUTER", False)

        result = await pr.run_project(
            goal="Write a hello-world script",
            vllm_host="localhost",
            language="python",
            output_dir=str(tmp_path),
            use_router=True,
        )

        assert mock_run_debate.call_count >= 1
        assert result.task_count >= 1
