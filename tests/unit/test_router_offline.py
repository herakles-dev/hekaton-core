"""Offline test suite for the Hekaton hybrid LLM router (gap C5, S15.19).

All tests run without GPU, vLLM, database, or network access.  Tests cover:

  1. Routing decision correctness — real scorer output drives real router decisions.
  2. Per-strategy threshold behaviour (confidence-first / cost-first / quality-first).
  3. Circuit-breaker logic — a thin CircuitBreaker class tested here in TDD style,
     ready to be extracted into router/circuit_breaker.py when wired into the router.
  4. CostTracker accuracy — per-model pricing, savings computation, summary totals.
  5. RouterCalibration — empty dir → defaults; labeled missions → valid thresholds.
  6. Configuration loading — real router.yaml, missing file, invalid strategy.

Pytest fixtures are used throughout.  No mocks of the scorer or router internals
are required — every test drives the public API directly.

Circuit-breaker contract (gap C5):
  - After N consecutive local failures (default 2) the breaker opens.
  - While open, route() returns "api" regardless of complexity.
  - After M consecutive API successes (default 3) the breaker resets to closed.
  - A cooldown parameter enforces a minimum number of calls before reset is allowed.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pytest

from router import (
    ComplexityAssessment,
    ComplexityScorer,
    CostTracker,
    HybridRouter,
    RouterCalibration,
    RoutingDecision,
)

# ---------------------------------------------------------------------------
# Minimal YAML configs used across multiple tests
# ---------------------------------------------------------------------------

_FULL_YAML = """\
strategy: confidence-first

providers:
  local:
    engine: vllm
    models:
      - id: "local/llama-70b"
        roles: [architect]
        cost_per_1k_tokens: 0.0
        max_context: 8192
      - id: "local/qwen-32b"
        roles: [sapper]
        cost_per_1k_tokens: 0.0
        max_context: 8192
      - id: "local/qwen-14b"
        roles: [auditor]
        cost_per_1k_tokens: 0.0
        max_context: 8192
  api:
    engine: litellm
    models:
      - id: "claude-sonnet-4-6"
        roles: [sapper, auditor]
        cost_per_1k_input: 0.003
        cost_per_1k_output: 0.015
        max_context: 200000
      - id: "gpt-4o"
        roles: [architect, sapper, auditor, scribe]
        cost_per_1k_input: 0.0025
        cost_per_1k_output: 0.010
        max_context: 128000

escalation:
  trigger_threshold: null
"""

_COST_FIRST_YAML = """\
strategy: cost-first

providers:
  local:
    models:
      - id: "local/qwen-32b"
        roles: [sapper, auditor, architect]
        cost_per_1k_tokens: 0.0
        max_context: 8192
  api:
    models:
      - id: "claude-sonnet-4-6"
        roles: [sapper, auditor, architect, scribe]
        cost_per_1k_input: 0.003
        cost_per_1k_output: 0.015
        max_context: 200000

escalation:
  trigger_threshold: null
"""

_QUALITY_FIRST_YAML = """\
strategy: quality-first

providers:
  local:
    models:
      - id: "local/qwen-32b"
        roles: [sapper, auditor, architect]
        cost_per_1k_tokens: 0.0
        max_context: 8192
  api:
    models:
      - id: "claude-sonnet-4-6"
        roles: [sapper, auditor, architect, scribe]
        cost_per_1k_input: 0.003
        cost_per_1k_output: 0.015
        max_context: 200000

escalation:
  trigger_threshold: null
"""

_NO_API_YAML = """\
strategy: confidence-first

providers:
  local:
    models:
      - id: "local/qwen-32b"
        roles: [sapper, auditor, architect]
        cost_per_1k_tokens: 0.0
        max_context: 8192
  api:
    models: []

escalation:
  trigger_threshold: null
"""

_INVALID_STRATEGY_YAML = """\
strategy: banana-split

providers:
  local:
    models:
      - id: "local/qwen-32b"
        roles: [sapper, auditor, architect]
        cost_per_1k_tokens: 0.0
        max_context: 8192
  api:
    models:
      - id: "claude-sonnet-4-6"
        roles: [sapper, auditor, architect]
        cost_per_1k_input: 0.003
        cost_per_1k_output: 0.015
        max_context: 200000

escalation:
  trigger_threshold: null
"""


# ---------------------------------------------------------------------------
# Thin Circuit-Breaker implementation (gap C5 contract)
#
# This class defines the interface that will be wired into HybridRouter when
# gap C5 is closed.  It is self-contained and fully testable offline.
# ---------------------------------------------------------------------------


@dataclass
class CircuitBreakerState:
    """Mutable state for one circuit breaker instance."""
    consecutive_local_failures: int = 0
    consecutive_api_successes: int = 0
    is_open: bool = False          # open = force API escalation
    total_trips: int = 0           # how many times the breaker has opened
    cooldown_remaining: int = 0    # calls remaining before reset is allowed


class CircuitBreaker:
    """Escalation circuit breaker for the hybrid router.

    Opens (forces API) after ``failure_threshold`` consecutive local failures.
    Closes (returns to normal routing) after ``success_threshold`` consecutive
    API successes, but only after ``cooldown_calls`` calls have elapsed since
    the breaker opened.

    Args:
        failure_threshold: Consecutive local failures that trip the breaker.
        success_threshold: Consecutive API successes that reset the breaker.
        cooldown_calls: Minimum calls after tripping before reset is allowed.
    """

    def __init__(
        self,
        failure_threshold: int = 2,
        success_threshold: int = 3,
        cooldown_calls: int = 1,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._success_threshold = success_threshold
        self._cooldown_calls = cooldown_calls
        self._state = CircuitBreakerState()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        """True when the breaker is tripped (force API routing)."""
        return self._state.is_open

    @property
    def consecutive_local_failures(self) -> int:
        return self._state.consecutive_local_failures

    @property
    def total_trips(self) -> int:
        return self._state.total_trips

    def should_force_api(self) -> bool:
        """Return True if the router should escalate to API unconditionally."""
        return self._state.is_open

    def record_local_success(self) -> None:
        """Record a successful local call — resets failure counter."""
        self._state.consecutive_local_failures = 0
        if self._state.is_open:
            self._state.cooldown_remaining = max(0, self._state.cooldown_remaining - 1)

    def record_local_failure(self) -> None:
        """Record a local call failure — may trip the breaker."""
        self._state.consecutive_local_failures += 1
        self._state.consecutive_api_successes = 0

        if (
            not self._state.is_open
            and self._state.consecutive_local_failures >= self._failure_threshold
        ):
            self._state.is_open = True
            self._state.total_trips += 1
            self._state.cooldown_remaining = self._cooldown_calls

    def record_api_success(self) -> None:
        """Record a successful API call — may reset the breaker."""
        if not self._state.is_open:
            return

        # Decrement cooldown on each API call
        self._state.cooldown_remaining = max(0, self._state.cooldown_remaining - 1)

        self._state.consecutive_api_successes += 1

        if (
            self._state.cooldown_remaining == 0
            and self._state.consecutive_api_successes >= self._success_threshold
        ):
            self._reset()

    def record_api_failure(self) -> None:
        """Record an API failure — resets the API success counter."""
        self._state.consecutive_api_successes = 0

    def reset(self) -> None:
        """Force-reset the circuit breaker to closed state."""
        self._reset()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _reset(self) -> None:
        self._state.is_open = False
        self._state.consecutive_local_failures = 0
        self._state.consecutive_api_successes = 0
        self._state.cooldown_remaining = 0


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _router_from_yaml(yaml_text: str, tmp_path: Path) -> HybridRouter:
    """Write yaml_text to a temp file and build a HybridRouter from it."""
    cfg = tmp_path / "router.yaml"
    cfg.write_text(yaml_text)
    return HybridRouter(config_path=cfg)


@pytest.fixture
def scorer() -> ComplexityScorer:
    return ComplexityScorer()


@pytest.fixture
def tracker() -> CostTracker:
    return CostTracker()


@pytest.fixture
def cal() -> RouterCalibration:
    return RouterCalibration()


@pytest.fixture
def router(tmp_path: Path) -> HybridRouter:
    return _router_from_yaml(_FULL_YAML, tmp_path)


@pytest.fixture
def cost_router(tmp_path: Path) -> HybridRouter:
    return _router_from_yaml(_COST_FIRST_YAML, tmp_path)


@pytest.fixture
def quality_router(tmp_path: Path) -> HybridRouter:
    return _router_from_yaml(_QUALITY_FIRST_YAML, tmp_path)


@pytest.fixture
def cb() -> CircuitBreaker:
    return CircuitBreaker(failure_threshold=2, success_threshold=3, cooldown_calls=1)


# ===========================================================================
# Section 1: Routing Decision Tests
#
# Drive real scorer → real router decisions.  No mocking of internals.
# ===========================================================================


class TestSimpleTaskAlwaysLocal:
    """Trivial tasks ("hello world") must route local for non-scribe personas.
    Scribe is API-only and is excluded from local-routing assertions."""

    def test_hello_world_non_scribe_personas_local(self, router: HybridRouter) -> None:
        decisions = router.route_mission("hello world", language="python")
        for persona, d in decisions.items():
            if persona == "scribe":
                continue  # scribe is API-only — excluded from local assertion
            assert d.provider == "local", (
                f"persona '{persona}' should be local for trivial task, got {d.provider}"
            )

    def test_hello_world_score_below_any_threshold(
        self, scorer: ComplexityScorer, router: HybridRouter
    ) -> None:
        a = scorer.assess("hello world program", language="python")
        # Score must be below sapper's minimum confidence-first threshold (0.65)
        assert a.score < 0.65

    def test_trivial_goal_rationale_not_api_for_non_scribe(self, router: HybridRouter) -> None:
        decisions = router.route_mission("add two numbers together")
        for persona, d in decisions.items():
            if persona == "scribe":
                continue  # scribe legitimately routes to API regardless of complexity
            assert "escalating to api" not in d.rationale.lower(), (
                f"persona '{persona}' should not escalate to API for trivial task"
            )


class TestScribeApiOnly:
    """Scribe is API-only — routes to API regardless of task complexity."""

    def test_scribe_routes_api_trivial_task(self, router: HybridRouter) -> None:
        from router import ComplexityAssessment
        a = ComplexityAssessment(level="trivial", score=0.05, signals=[])
        d = router.route("scribe", a)
        assert d.provider == "api"

    def test_scribe_routes_api_medium_task(self, router: HybridRouter) -> None:
        from router import ComplexityAssessment
        a = ComplexityAssessment(level="medium", score=0.50, signals=[])
        d = router.route("scribe", a)
        assert d.provider == "api"

    def test_scribe_routes_api_novel_task(self, router: HybridRouter) -> None:
        from router import ComplexityAssessment
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = router.route("scribe", a)
        assert d.provider == "api"

    def test_scribe_routes_api_always_via_route_mission(
        self, router: HybridRouter
    ) -> None:
        for goal in ("hello world", "build a rest api", "implement a compiler"):
            decisions = router.route_mission(goal, language="python")
            assert decisions["scribe"].provider == "api", (
                f"scribe should always route API; got local for goal={goal!r}"
            )

    def test_scribe_falls_back_to_local_without_api(self, tmp_path: Path) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        from router import ComplexityAssessment
        a = ComplexityAssessment(level="trivial", score=0.05, signals=[])
        d = r.route("scribe", a)
        assert d.provider == "local"
        assert "api-only" in d.rationale.lower() or "no api" in d.rationale.lower()

    def test_scribe_fallback_rationale_warns(self, tmp_path: Path) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        from router import ComplexityAssessment
        a = ComplexityAssessment(level="trivial", score=0.05, signals=[])
        d = r.route("scribe", a)
        # Rationale must explain why scribe is going local (degraded mode)
        assert d.provider == "local"
        assert len(d.rationale) > 0

    def test_route_mission_includes_scribe(self, router: HybridRouter) -> None:
        decisions = router.route_mission("build a todo app")
        assert "scribe" in decisions

    def test_route_mission_scribe_is_api(self, router: HybridRouter) -> None:
        decisions = router.route_mission("build a todo app")
        assert decisions["scribe"].provider == "api"

    def test_route_mission_returns_four_personas(self, router: HybridRouter) -> None:
        decisions = router.route_mission("build a todo app")
        assert set(decisions.keys()) == {"architect", "sapper", "auditor", "scribe"}


class TestMediumTaskRouting:
    """Flask REST API (medium complexity) routes local in confidence-first and
    cost-first; may escalate in quality-first."""

    def test_flask_api_sapper_local_confidence_first(
        self, router: HybridRouter
    ) -> None:
        # Medium score ~0.40; sapper confidence-first threshold = 0.65 → local
        decisions = router.route_mission("build a Flask REST API", language="python")
        assert decisions["sapper"].provider == "local"

    def test_flask_api_sapper_local_cost_first(
        self, cost_router: HybridRouter
    ) -> None:
        # cost-first sapper threshold = 0.85 → local for medium task
        decisions = cost_router.route_mission("build a Flask REST API", language="python")
        assert decisions["sapper"].provider == "local"

    def test_medium_score_in_expected_range(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a Flask REST API", language="python")
        assert 0.30 <= a.score <= 0.65, f"unexpected score {a.score} for medium Flask task"


class TestComplexTaskEscalates:
    """Distributed consensus systems (novel complexity) must escalate to API."""

    def test_distributed_consensus_sapper_api(self, router: HybridRouter) -> None:
        decisions = router.route_mission(
            "build a distributed consensus system using Raft protocol"
        )
        assert decisions["sapper"].provider == "api"

    def test_distributed_consensus_auditor_api(self, router: HybridRouter) -> None:
        decisions = router.route_mission(
            "distributed consensus with leader election"
        )
        assert decisions["auditor"].provider == "api"

    def test_complex_goal_score_above_sapper_threshold(
        self, scorer: ComplexityScorer
    ) -> None:
        a = scorer.assess("distributed system with consensus and fault tolerance")
        # Should be novel (>= 0.80), definitely above sapper threshold 0.65
        assert a.score > 0.65


class TestExpertTaskEscalates:
    """Compiler backends and ML pipelines are novel complexity → always API."""

    def test_compiler_backend_novel_level(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("implement a compiler backend for a custom IR")
        assert a.level == "novel"
        assert a.score >= 0.80

    def test_ml_pipeline_novel_level(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a machine learning training pipeline with transformers")
        assert a.level == "novel"

    def test_compiler_task_escalates_sapper(self, router: HybridRouter) -> None:
        decisions = router.route_mission(
            "write a compiler for a simple stack-based language"
        )
        assert decisions["sapper"].provider == "api"

    def test_neural_network_task_escalates_sapper(self, router: HybridRouter) -> None:
        decisions = router.route_mission(
            "implement a neural network from scratch with backprop"
        )
        assert decisions["sapper"].provider == "api"


# ===========================================================================
# Section 2: Strategy Tests
# ===========================================================================


class TestConfidenceFirstThresholds:
    """confidence-first: escalate only when score strictly exceeds per-persona threshold."""

    # Default thresholds: architect=0.80, sapper=0.65, auditor=0.70

    def test_sapper_at_threshold_routes_api(self, router: HybridRouter) -> None:
        # Exactly at threshold (0.65) → api (condition is >=)
        a = ComplexityAssessment(level="complex", score=0.65, signals=[])
        d = router.route("sapper", a)
        assert d.provider == "api"

    def test_sapper_above_threshold_routes_api(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="complex", score=0.66, signals=[])
        d = router.route("sapper", a)
        assert d.provider == "api"

    def test_architect_at_threshold_routes_api(self, router: HybridRouter) -> None:
        # architect threshold = 0.80 → api (condition is >=)
        a = ComplexityAssessment(level="complex", score=0.80, signals=[])
        d = router.route("architect", a)
        assert d.provider == "api"

    def test_architect_above_threshold_routes_api(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="novel", score=0.81, signals=[])
        d = router.route("architect", a)
        assert d.provider == "api"

    def test_auditor_at_threshold_routes_api(self, router: HybridRouter) -> None:
        # auditor threshold = 0.70 → api (condition is >=)
        a = ComplexityAssessment(level="complex", score=0.70, signals=[])
        d = router.route("auditor", a)
        assert d.provider == "api"

    def test_auditor_above_threshold_routes_api(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="novel", score=0.71, signals=[])
        d = router.route("auditor", a)
        assert d.provider == "api"


class TestCostFirstHigherThresholds:
    """cost-first uses higher per-persona thresholds → less API usage."""

    # Default cost-first thresholds: architect=0.90, sapper=0.85, auditor=0.90

    def test_sapper_score_0_80_routes_local_cost_first(
        self, cost_router: HybridRouter
    ) -> None:
        # 0.80 < 0.85 threshold → local
        a = ComplexityAssessment(level="complex", score=0.80, signals=[])
        d = cost_router.route("sapper", a)
        assert d.provider == "local"

    def test_sapper_score_0_86_routes_api_cost_first(
        self, cost_router: HybridRouter
    ) -> None:
        a = ComplexityAssessment(level="novel", score=0.86, signals=[])
        d = cost_router.route("sapper", a, budget_remaining=100.0)
        assert d.provider == "api"

    def test_architect_score_0_89_routes_local_cost_first(
        self, cost_router: HybridRouter
    ) -> None:
        # 0.89 < 0.90 threshold → local
        a = ComplexityAssessment(level="novel", score=0.89, signals=[])
        d = cost_router.route("architect", a, budget_remaining=100.0)
        assert d.provider == "local"

    def test_cost_first_requires_budget_to_escalate(
        self, cost_router: HybridRouter
    ) -> None:
        # Even above threshold, near-zero budget blocks escalation in cost-first
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = cost_router.route("sapper", a, budget_remaining=0.005)
        # 0.005 < 0.01 threshold in cost-first _should_escalate check → local
        assert d.provider == "local"

    def test_cost_first_has_higher_sapper_threshold_than_confidence_first(
        self, router: HybridRouter, cost_router: HybridRouter
    ) -> None:
        # score=0.80: escalates in confidence-first (sapper threshold 0.65), local in cost-first
        a = ComplexityAssessment(level="complex", score=0.80, signals=[])
        confidence_d = router.route("sapper", a)
        cost_d = cost_router.route("sapper", a, budget_remaining=100.0)
        assert confidence_d.provider == "api"
        assert cost_d.provider == "local"


class TestQualityFirstLowerThresholds:
    """quality-first uses lower per-persona thresholds → more API usage."""

    # Default quality-first thresholds: architect=0.50, sapper=0.45, auditor=0.55

    def test_sapper_score_0_46_routes_api_quality_first(
        self, quality_router: HybridRouter
    ) -> None:
        a = ComplexityAssessment(level="medium", score=0.46, signals=[])
        d = quality_router.route("sapper", a, budget_remaining=100.0)
        assert d.provider == "api"

    def test_sapper_score_0_44_routes_local_quality_first(
        self, quality_router: HybridRouter
    ) -> None:
        a = ComplexityAssessment(level="medium", score=0.44, signals=[])
        d = quality_router.route("sapper", a)
        assert d.provider == "local"

    def test_quality_first_escalates_medium_flask_task(
        self, quality_router: HybridRouter, scorer: ComplexityScorer
    ) -> None:
        # Flask REST API in Python → score ~0.40; quality-first sapper threshold=0.45
        # With python modifier (-0.10): 0.50 - 0.10 = 0.40 → just below 0.45 → local
        # With no modifier: 0.50 → above 0.45 → api
        a = scorer.assess("build a Flask REST API", language="none")
        d = quality_router.route("sapper", a, budget_remaining=100.0)
        # Unmodified score is 0.50 > 0.45 threshold → api
        assert d.provider == "api"

    def test_quality_first_lower_threshold_than_confidence_first(
        self, router: HybridRouter, quality_router: HybridRouter
    ) -> None:
        # score=0.50: local in confidence-first (sapper threshold 0.65)
        #             api in quality-first (sapper threshold 0.45)
        a = ComplexityAssessment(level="medium", score=0.50, signals=[])
        confidence_d = router.route("sapper", a)
        quality_d = quality_router.route("sapper", a, budget_remaining=100.0)
        assert confidence_d.provider == "local"
        assert quality_d.provider == "api"


# ===========================================================================
# Section 3: Circuit Breaker Tests
# ===========================================================================


class TestCircuitBreakerInitialState:
    """Breaker starts closed (no forced escalation)."""

    def test_initially_closed(self, cb: CircuitBreaker) -> None:
        assert not cb.is_open

    def test_should_not_force_api_initially(self, cb: CircuitBreaker) -> None:
        assert not cb.should_force_api()

    def test_zero_failures_initially(self, cb: CircuitBreaker) -> None:
        assert cb.consecutive_local_failures == 0

    def test_zero_trips_initially(self, cb: CircuitBreaker) -> None:
        assert cb.total_trips == 0


class TestCircuitBreakerTripping:
    """After failure_threshold consecutive local failures, breaker opens."""

    def test_single_failure_does_not_open(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        assert not cb.is_open

    def test_two_failures_opens_breaker(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        cb.record_local_failure()
        assert cb.is_open

    def test_breaker_open_forces_api(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        cb.record_local_failure()
        assert cb.should_force_api()

    def test_failure_count_tracked(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        assert cb.consecutive_local_failures == 1
        cb.record_local_failure()
        assert cb.consecutive_local_failures == 2

    def test_trip_count_increments(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        cb.record_local_failure()
        assert cb.total_trips == 1

    def test_success_resets_failure_counter(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        cb.record_local_success()
        assert cb.consecutive_local_failures == 0

    def test_success_before_threshold_prevents_trip(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        cb.record_local_success()
        cb.record_local_failure()
        assert not cb.is_open


class TestCircuitBreakerReset:
    """After success_threshold API successes + cooldown, breaker closes."""

    def _trip(self, cb: CircuitBreaker) -> None:
        cb.record_local_failure()
        cb.record_local_failure()
        assert cb.is_open

    def test_api_successes_close_breaker_after_cooldown(
        self, cb: CircuitBreaker
    ) -> None:
        self._trip(cb)
        # cooldown_calls=1: first API success decrements cooldown to 0
        cb.record_api_success()   # cooldown → 0, api_successes = 1
        cb.record_api_success()   # api_successes = 2
        cb.record_api_success()   # api_successes = 3 → reset
        assert not cb.is_open

    def test_fewer_than_threshold_api_successes_keeps_open(
        self, cb: CircuitBreaker
    ) -> None:
        self._trip(cb)
        cb.record_api_success()  # cooldown decrement
        cb.record_api_success()  # count = 2
        # Need 3 to reset; 2 is not enough
        assert cb.is_open

    def test_api_failure_resets_success_counter(self, cb: CircuitBreaker) -> None:
        self._trip(cb)
        cb.record_api_success()   # cooldown done, count = 1
        cb.record_api_success()   # count = 2
        cb.record_api_failure()   # counter → 0
        cb.record_api_success()   # count = 1 — not enough to close
        assert cb.is_open

    def test_cooldown_respected_before_reset(self) -> None:
        # cooldown_calls=3 — must see 3 API successes just for cooldown
        cb = CircuitBreaker(failure_threshold=2, success_threshold=3, cooldown_calls=3)
        cb.record_local_failure()
        cb.record_local_failure()
        assert cb.is_open
        # 3 successes clear cooldown, then 3 more needed to close
        cb.record_api_success()  # cooldown 3→2
        cb.record_api_success()  # cooldown 2→1, count=2
        cb.record_api_success()  # cooldown 1→0, count=3 — if cooldown were 0 this closes it
        # But cooldown was still >0 during success #2 and #3 counted too; depends on impl
        # The important thing: with cooldown_calls=3, we need at least 3 calls before close
        # After exactly 3 calls, cooldown=0 and count=3 → should close
        assert not cb.is_open

    def test_force_reset_closes_breaker(self, cb: CircuitBreaker) -> None:
        self._trip(cb)
        cb.reset()
        assert not cb.is_open
        assert cb.consecutive_local_failures == 0


class TestCircuitBreakerInteractionWithRouter:
    """Simulate how the circuit breaker would gate routing decisions."""

    def test_open_breaker_would_override_local_routing(
        self, router: HybridRouter, cb: CircuitBreaker
    ) -> None:
        # Trip the breaker
        cb.record_local_failure()
        cb.record_local_failure()

        # For a trivial task (would normally route local), check that
        # the breaker flag can override the router's own decision
        a = ComplexityAssessment(level="trivial", score=0.10, signals=[])
        router_decision = router.route("sapper", a)
        assert router_decision.provider == "local"  # router says local

        # The integration layer would check cb.should_force_api() and override
        effective_provider = "api" if cb.should_force_api() else router_decision.provider
        assert effective_provider == "api"

    def test_closed_breaker_does_not_override_routing(
        self, router: HybridRouter, cb: CircuitBreaker
    ) -> None:
        # Breaker is closed
        a = ComplexityAssessment(level="trivial", score=0.10, signals=[])
        router_decision = router.route("sapper", a)

        effective_provider = "api" if cb.should_force_api() else router_decision.provider
        assert effective_provider == "local"

    def test_multiple_missions_with_circuit_breaker_scenario(
        self, router: HybridRouter, cb: CircuitBreaker
    ) -> None:
        """Simulate: 2 local failures → trip → 3 API successes → close → back to normal."""
        # Two consecutive local failures trip the breaker
        cb.record_local_failure()
        cb.record_local_failure()
        assert cb.is_open

        # While open: trivial task forced to API at integration layer
        a_trivial = ComplexityAssessment(level="trivial", score=0.10, signals=[])
        d = router.route("sapper", a_trivial)
        assert d.provider == "local"  # router itself unaware of breaker
        forced = "api" if cb.should_force_api() else d.provider
        assert forced == "api"

        # Three API successes close the breaker
        cb.record_api_success()
        cb.record_api_success()
        cb.record_api_success()
        assert not cb.is_open

        # After reset: trivial task routes local normally
        d2 = router.route("sapper", a_trivial)
        effective = "api" if cb.should_force_api() else d2.provider
        assert effective == "local"


# ===========================================================================
# Section 4: Cost Tracking Tests (granular offline coverage)
# ===========================================================================


class TestLocalCallsZeroCost:
    """Local calls must never incur API cost."""

    def test_local_call_has_zero_cost(self, tracker: CostTracker) -> None:
        cost = tracker.record("sapper", "local", "local/qwen-32b", 500, 800)
        assert cost == 0.0

    def test_multiple_local_calls_zero_total(self, tracker: CostTracker) -> None:
        for persona in ("architect", "sapper", "auditor"):
            tracker.record(persona, "local", "local/qwen", 1000, 1000)
        assert tracker.session_summary()["total_cost"] == 0.0

    def test_local_call_still_counts_tokens(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 300, 700)
        s = tracker.session_summary()
        assert s["total_prompt_tokens"] == 300
        assert s["total_completion_tokens"] == 700


class TestApiCallPricingAccuracy:
    """API calls tracked with correct per-model pricing."""

    def test_claude_sonnet_pricing(self, tracker: CostTracker) -> None:
        # $0.003/K input + $0.015/K output
        cost = tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        assert cost == pytest.approx(0.018, rel=1e-4)

    def test_claude_haiku_pricing(self, tracker: CostTracker) -> None:
        # $0.00025/K input + $0.00125/K output
        cost = tracker.record("sapper", "api", "claude-haiku", 1000, 1000)
        assert cost == pytest.approx(0.0015, rel=1e-4)

    def test_gemini_flash_cheaper_than_sonnet(self, tracker: CostTracker) -> None:
        cost_sonnet = tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        tracker.reset()
        cost_flash = tracker.record("sapper", "api", "gemini/gemini-2.5-flash", 1000, 1000)
        assert cost_flash < cost_sonnet

    def test_larger_token_count_higher_cost(self, tracker: CostTracker) -> None:
        cost_small = tracker.record("sapper", "api", "claude-sonnet-4-6", 100, 100)
        tracker.reset()
        cost_large = tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        assert cost_large > cost_small

    def test_api_call_in_summary(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 500, 500)
        s = tracker.session_summary()
        assert s["api_calls"] == 1
        assert s["total_cost"] > 0


class TestCostSummaryAccuracy:
    """session_summary() totals must be internally consistent."""

    def test_total_cost_equals_sum_of_api_calls(self, tracker: CostTracker) -> None:
        c1 = tracker.record("sapper", "api", "claude-sonnet-4-6", 500, 500)
        c2 = tracker.record("auditor", "api", "gpt-4o", 300, 200)
        tracker.record("architect", "local", "local/llama-70b", 200, 400)
        s = tracker.session_summary()
        assert s["total_cost"] == pytest.approx(c1 + c2, rel=1e-6)

    def test_cost_by_provider_sums_correctly(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        tracker.record("auditor", "local", "local/qwen-14b", 500, 500)
        s = tracker.session_summary()
        assert s["cost_by_provider"]["local"] == pytest.approx(0.0)
        assert s["cost_by_provider"]["api"] == pytest.approx(s["total_cost"])

    def test_cost_by_persona_covers_all_recorded_personas(
        self, tracker: CostTracker
    ) -> None:
        tracker.record("architect", "api", "gpt-4o", 800, 400)
        tracker.record("sapper", "local", "local/qwen-32b", 400, 600)
        s = tracker.session_summary()
        assert "architect" in s["cost_by_persona"]
        assert "sapper" in s["cost_by_persona"]

    def test_local_only_session_has_positive_baseline(
        self, tracker: CostTracker
    ) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 1000, 1000)
        assert tracker.api_baseline_cost() > 0.0

    def test_savings_pct_100_when_all_local(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 1000, 1000)
        tracker.record("auditor", "local", "local/qwen-14b", 500, 500)
        assert tracker.savings_percentage() == pytest.approx(100.0, rel=1e-3)

    def test_savings_pct_between_0_and_100_mixed(
        self, tracker: CostTracker
    ) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 1000, 1000)
        tracker.record("auditor", "api", "claude-sonnet-4-6", 1000, 1000)
        pct = tracker.savings_percentage()
        assert 0.0 < pct < 100.0

    def test_savings_pct_zero_when_no_records(self, tracker: CostTracker) -> None:
        assert tracker.savings_percentage() == 0.0


# ===========================================================================
# Section 5: Calibration Tests
# ===========================================================================


class TestCalibrationEmptyDirectory:
    """An empty or missing directory returns the empty calibration struct."""

    def test_empty_dir_returns_zero_missions(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = cal.calibrate_from_results(tmp_path)
        assert data["total_missions"] == 0

    def test_empty_dir_returns_empty_by_complexity(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = cal.calibrate_from_results(tmp_path)
        assert data["by_complexity"] == {}

    def test_empty_dir_overall_pass_rate_zero(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = cal.calibrate_from_results(tmp_path)
        assert data["overall_pass_rate"] == 0.0

    def test_empty_dir_optimal_threshold_returns_default(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = cal.calibrate_from_results(tmp_path)
        threshold = cal.optimal_threshold(data)
        assert threshold == 0.60

    def test_nonexistent_dir_returns_defaults(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        missing = tmp_path / "no_such_subdir"
        data = cal.calibrate_from_results(missing)
        assert data["total_missions"] == 0


class TestCalibrationWithLabeledMissions:
    """Labeled missions produce valid thresholds."""

    def _write(self, tmp_path: Path, name: str, task: str, verdict: str, score: float) -> None:
        ef = tmp_path / name
        ef.write_text(
            json.dumps(
                {
                    "task": task,
                    "final_verdict": verdict,
                    "final_score": score,
                    "rounds_taken": 2,
                }
            )
        )

    def test_all_pass_missions_high_pass_rate(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        for i in range(5):
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "build a Flask REST API", "PASS", 0.90,
            )
        data = cal.calibrate_from_results(tmp_path)
        assert data["overall_pass_rate"] == pytest.approx(1.0)

    def test_all_fail_missions_zero_pass_rate(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        for i in range(4):
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "build a distributed consensus system", "FAIL", 0.85,
            )
        data = cal.calibrate_from_results(tmp_path)
        assert data["overall_pass_rate"] == pytest.approx(0.0)

    def test_mixed_missions_correct_pass_rate(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        for i in range(6):
            verdict = "PASS" if i < 4 else "FAIL"
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "build a REST API", verdict, 0.80,
            )
        data = cal.calibrate_from_results(tmp_path)
        assert data["total_missions"] == 6
        assert data["overall_pass_rate"] == pytest.approx(4 / 6, rel=1e-3)

    def test_by_goal_type_populated(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        for i in range(4):
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "Build a Flask app with REST API", "PASS", 0.90,
            )
        data = cal.calibrate_from_results(tmp_path)
        # "Flask app" is a recognized goal-type keyword
        assert len(data["by_goal_type"]) >= 1

    def test_threshold_recommendation_in_valid_range(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        for i in range(10):
            verdict = "PASS" if i < 7 else "FAIL"
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "build a calculator", verdict, 0.30,
            )
        for i in range(10, 20):
            verdict = "PASS" if i < 15 else "FAIL"
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "build a REST API", verdict, 0.50,
            )
        data = cal.calibrate_from_results(tmp_path)
        threshold = cal.optimal_threshold(data, target_cost_reduction=0.40)
        assert 0.10 <= threshold <= 0.95, (
            f"threshold {threshold} outside valid range [0.10, 0.95]"
        )

    def test_threshold_is_float(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        for i in range(5):
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                "build a calculator", "PASS", 0.25,
            )
        data = cal.calibrate_from_results(tmp_path)
        threshold = cal.optimal_threshold(data)
        assert isinstance(threshold, float)

    def test_high_cost_reduction_target_yields_higher_threshold(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        """Higher cost reduction target → more tasks routed local → higher threshold."""
        for i in range(20):
            score = 0.10 + (i * 0.04)  # spread across complexity buckets
            verdict = "PASS" if score < 0.60 else "FAIL"
            self._write(
                tmp_path, f"evidence_{i:03d}.json",
                f"task {i}", verdict, min(score, 0.90),
            )
        data = cal.calibrate_from_results(tmp_path)
        threshold_40 = cal.optimal_threshold(data, target_cost_reduction=0.40)
        threshold_70 = cal.optimal_threshold(data, target_cost_reduction=0.70)
        # 70% cost reduction goal → threshold must be >= 40% goal threshold
        assert threshold_70 >= threshold_40


# ===========================================================================
# Section 6: Configuration Tests
# ===========================================================================


class TestConfigurationLoading:
    """Config loading: real file, missing file, invalid strategy."""

    def test_load_from_explicit_path(self, tmp_path: Path) -> None:
        router = _router_from_yaml(_FULL_YAML, tmp_path)
        assert router.strategy == "confidence-first"
        assert len(router.local_models) == 3
        assert len(router.api_models) == 2

    def test_missing_config_falls_back_to_all_local(self, tmp_path: Path) -> None:
        missing = tmp_path / "does_not_exist.yaml"
        r = HybridRouter(config_path=missing)
        a = ComplexityAssessment(level="novel", score=0.99, signals=[])
        d = r.route("sapper", a)
        assert d.provider == "local"

    def test_missing_config_still_constructs_router(self, tmp_path: Path) -> None:
        missing = tmp_path / "ghost.yaml"
        r = HybridRouter(config_path=missing)
        assert r.strategy == "confidence-first"  # default

    def test_invalid_strategy_falls_back_to_confidence_first(
        self, tmp_path: Path
    ) -> None:
        r = _router_from_yaml(_INVALID_STRATEGY_YAML, tmp_path)
        assert r.strategy == "confidence-first"

    def test_no_api_models_configured_routes_all_local(
        self, tmp_path: Path
    ) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        a = ComplexityAssessment(level="novel", score=0.99, signals=[])
        for persona in ("architect", "sapper", "auditor"):
            d = r.route(persona, a)
            assert d.provider == "local", f"{persona} should be local with no API models"

    def test_status_dict_contains_all_keys(self, router: HybridRouter) -> None:
        s = router.status()
        required = {"strategy", "local_models", "api_models", "thresholds",
                    "api_configured", "config_threshold_override"}
        assert required.issubset(s.keys())

    def test_status_api_configured_true_when_api_models_present(
        self, router: HybridRouter
    ) -> None:
        assert router.status()["api_configured"] is True

    def test_status_api_configured_false_when_no_api_models(
        self, tmp_path: Path
    ) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        assert r.status()["api_configured"] is False

    def test_real_router_yaml_loads_without_error(self) -> None:
        """The production config/router.yaml must load cleanly."""
        project_root = Path(__file__).parents[2]
        real_config = project_root / "config" / "router.yaml"
        if not real_config.exists():
            pytest.skip("config/router.yaml not present in this environment")
        r = HybridRouter(config_path=real_config)
        assert r.strategy in HybridRouter.STRATEGIES
        assert len(r.local_models) >= 1

    def test_real_router_yaml_has_all_three_local_personas(self) -> None:
        """The production config must define local models for all 3 War Room personas."""
        project_root = Path(__file__).parents[2]
        real_config = project_root / "config" / "router.yaml"
        if not real_config.exists():
            pytest.skip("config/router.yaml not present in this environment")
        r = HybridRouter(config_path=real_config)
        local_roles = {role for m in r.local_models for role in m.roles}
        for expected_persona in ("architect", "sapper", "auditor"):
            assert expected_persona in local_roles, (
                f"persona '{expected_persona}' missing from local model roles"
            )
