"""Unit tests for war-room-gh200/router/*.py.

Covers ComplexityScorer, HybridRouter, CostTracker, and RouterCalibration.
No network, database, or file-system I/O required except where tmp_path is used
for calibration save/load tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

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
# Helpers — minimal router.yaml for tests that need config
# ---------------------------------------------------------------------------

_MINIMAL_YAML = """\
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


def _router_from_yaml(yaml_text: str, tmp_path: Path) -> HybridRouter:
    """Write yaml_text to a temp file and build a HybridRouter from it."""
    cfg = tmp_path / "router.yaml"
    cfg.write_text(yaml_text)
    return HybridRouter(config_path=cfg)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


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
    return _router_from_yaml(_MINIMAL_YAML, tmp_path)


# ===========================================================================
# Section 1: ComplexityScorer
# ===========================================================================


class TestComplexityLevelKeywords:
    """Each complexity tier keyword maps to the expected level."""

    def test_trivial_hello_world(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("hello world program in python")
        assert a.level == "trivial"
        assert a.score < 0.20

    def test_trivial_fizzbuzz(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("write a fizzbuzz solution")
        assert a.level == "trivial"

    def test_simple_fibonacci(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("implement fibonacci sequence")
        assert a.level == "simple"

    def test_simple_calculator(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a basic calculator")
        assert a.level == "simple"

    def test_medium_rest_api(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a rest api")
        assert a.level == "medium"
        assert 0.40 <= a.score < 0.60

    def test_medium_crud(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("implement CRUD operations for a todo app")
        assert a.level == "medium"

    def test_complex_jwt_auth(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build an api with jwt authentication")
        assert a.level == "complex"
        assert 0.60 <= a.score < 0.80

    def test_complex_database(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("integrate postgresql database with sqlalchemy")
        assert a.level == "complex"

    def test_novel_machine_learning(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("implement machine learning pipeline")
        assert a.level == "novel"
        assert a.score >= 0.80

    def test_novel_compiler(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a compiler for a simple language")
        assert a.level == "novel"


class TestLanguageModifiers:
    """Language modifiers shift the score in the expected direction."""

    def test_python_reduces_score(self, scorer: ComplexityScorer) -> None:
        base = scorer.assess("build a rest api", language="none")
        python = scorer.assess("build a rest api", language="python")
        assert python.score < base.score

    def test_nodejs_increases_score(self, scorer: ComplexityScorer) -> None:
        base = scorer.assess("build a rest api", language="python")
        node = scorer.assess("build a rest api", language="node.js")
        assert node.score > base.score

    def test_nodejs_alias_increases_score(self, scorer: ComplexityScorer) -> None:
        base = scorer.assess("build a rest api", language="python")
        node = scorer.assess("build a rest api", language="nodejs")
        assert node.score > base.score

    def test_typescript_increases_score(self, scorer: ComplexityScorer) -> None:
        base = scorer.assess("build a rest api", language="python")
        ts = scorer.assess("build a rest api", language="typescript")
        assert ts.score > base.score

    def test_language_modifier_in_signals(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a rest api", language="python")
        assert any("python" in s for s in a.signals)


class TestCalibrationOverride:
    """Calibration data adjusts scores based on historical pass rates."""

    def test_low_pass_rate_increases_score(self) -> None:
        # A "REST API" with a very low historical pass rate should become harder.
        cal_data = {
            "by_goal_type": {
                "REST API": {"pass_rate": 0.10, "avg_score": 0.85, "count": 5}
            }
        }
        scorer = ComplexityScorer(calibration_data=cal_data)
        a = scorer.assess("build a rest api", language="python")
        plain = ComplexityScorer().assess("build a rest api", language="python")
        assert a.score > plain.score

    def test_high_pass_rate_reduces_score(self) -> None:
        # A task historically easy (pass_rate near 1.0) should lower score.
        cal_data = {
            "by_goal_type": {
                "REST API": {"pass_rate": 1.0, "avg_score": 0.20, "count": 5}
            }
        }
        scorer = ComplexityScorer(calibration_data=cal_data)
        a = scorer.assess("build a rest api", language="python")
        plain = ComplexityScorer().assess("build a rest api", language="python")
        assert a.score <= plain.score

    def test_calibration_not_applied_for_fewer_than_3_samples(self) -> None:
        cal_data = {
            "by_goal_type": {
                "REST API": {"pass_rate": 0.10, "avg_score": 0.85, "count": 2}
            }
        }
        scorer = ComplexityScorer(calibration_data=cal_data)
        a = scorer.assess("build a rest api", language="python")
        plain = ComplexityScorer().assess("build a rest api", language="python")
        # Adjustment should not be applied — scores should match
        assert a.score == plain.score

    def test_calibration_sets_historical_pass_rate(self) -> None:
        cal_data = {
            "by_goal_type": {
                "REST API": {"pass_rate": 0.72, "avg_score": 0.85, "count": 10}
            }
        }
        scorer = ComplexityScorer(calibration_data=cal_data)
        a = scorer.assess("build a rest api")
        assert a.historical_pass_rate == pytest.approx(0.72)


class TestComplexityScorerEdgeCases:
    """Edge cases: empty goal, very long goal, mixed case, score clamping."""

    def test_empty_goal_defaults_to_medium(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("")
        # No keyword → defaults to medium
        assert a.level == "medium"

    def test_very_long_goal_does_not_crash(self, scorer: ComplexityScorer) -> None:
        goal = "build a rest api with authentication " * 100
        a = scorer.assess(goal)
        assert 0.0 <= a.score <= 1.0

    def test_mixed_case_keywords_detected(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("Build A REST API With JWT Authentication")
        # novel/complex keywords — should not be trivial
        assert a.level in ("complex", "novel")

    def test_score_clamped_above_zero(self, scorer: ComplexityScorer) -> None:
        # Even with max negative language modifier and trivial keyword,
        # score should stay >= 0.0
        a = scorer.assess("hello world", language="python")
        assert a.score >= 0.0

    def test_score_clamped_below_one(self, scorer: ComplexityScorer) -> None:
        # Maximum complexity + highest language modifier should not exceed 1.0
        a = scorer.assess("build a distributed consensus blockchain compiler")
        assert a.score <= 1.0

    def test_signals_list_non_empty(self, scorer: ComplexityScorer) -> None:
        a = scorer.assess("build a flask app")
        assert len(a.signals) >= 1

    def test_no_keyword_signal_present_for_unknown_goal(
        self, scorer: ComplexityScorer
    ) -> None:
        a = scorer.assess("do something completely unspecified")
        assert any("no keyword match" in s for s in a.signals)

    def test_historical_pass_rate_none_without_calibration(
        self, scorer: ComplexityScorer
    ) -> None:
        a = scorer.assess("build a rest api")
        assert a.historical_pass_rate is None

    def test_score_rounded_to_three_decimal_places(
        self, scorer: ComplexityScorer
    ) -> None:
        a = scorer.assess("build a rest api", language="python")
        # score == round(..., 3) — at most 3 decimal places
        assert a.score == round(a.score, 3)


# ===========================================================================
# Section 2: HybridRouter
# ===========================================================================


class TestHybridRouterInit:
    """Router initialises correctly from config."""

    def test_loads_strategy_from_yaml(self, router: HybridRouter) -> None:
        assert router.strategy == "confidence-first"

    def test_loads_local_models(self, router: HybridRouter) -> None:
        assert len(router.local_models) >= 1

    def test_loads_api_models(self, router: HybridRouter) -> None:
        assert len(router.api_models) >= 1

    def test_missing_config_falls_back_gracefully(self, tmp_path: Path) -> None:
        nonexistent = tmp_path / "does_not_exist.yaml"
        r = HybridRouter(config_path=nonexistent)
        # Should not raise — all-local routing
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        decision = r.route("sapper", a)
        assert decision.provider == "local"

    def test_invalid_strategy_falls_back_to_confidence_first(
        self, tmp_path: Path
    ) -> None:
        bad_yaml = """\
strategy: not-a-valid-strategy
providers:
  local:
    models: []
  api:
    models: []
escalation:
  trigger_threshold: null
"""
        r = _router_from_yaml(bad_yaml, tmp_path)
        assert r.strategy == "confidence-first"

    def test_status_dict_structure(self, router: HybridRouter) -> None:
        s = router.status()
        assert "strategy" in s
        assert "local_models" in s
        assert "api_models" in s
        assert "api_configured" in s


class TestConfidenceFirstStrategy:
    """confidence-first: escalate only when score > per-persona threshold."""

    def test_below_threshold_routes_local(
        self, router: HybridRouter
    ) -> None:
        # sapper default threshold = 0.65; score 0.50 → local
        a = ComplexityAssessment(level="medium", score=0.50, signals=[])
        decision = router.route("sapper", a)
        assert decision.provider == "local"
        assert decision.persona == "sapper"

    def test_above_threshold_routes_api(
        self, router: HybridRouter
    ) -> None:
        # sapper threshold = 0.65; score 0.80 → api
        a = ComplexityAssessment(level="complex", score=0.80, signals=[])
        decision = router.route("sapper", a)
        assert decision.provider == "api"

    def test_exactly_at_threshold_routes_api(
        self, router: HybridRouter
    ) -> None:
        # The condition is >=, so at exactly 0.65 → api
        a = ComplexityAssessment(level="complex", score=0.65, signals=[])
        decision = router.route("sapper", a)
        assert decision.provider == "api"

    def test_rationale_contains_score(
        self, router: HybridRouter
    ) -> None:
        a = ComplexityAssessment(level="medium", score=0.50, signals=[])
        decision = router.route("architect", a)
        assert "0.50" in decision.rationale


class TestBudgetConstraint:
    """Budget exhaustion forces local routing."""

    def test_zero_budget_routes_local(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = router.route("sapper", a, budget_remaining=0.0)
        assert d.provider == "local"

    def test_negative_budget_routes_local(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = router.route("sapper", a, budget_remaining=-1.0)
        assert d.provider == "local"

    def test_positive_budget_allows_api(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = router.route("sapper", a, budget_remaining=10.0)
        assert d.provider == "api"

    def test_budget_exhausted_rationale_mentions_budget(
        self, router: HybridRouter
    ) -> None:
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = router.route("architect", a, budget_remaining=0.0)
        assert "budget" in d.rationale.lower()


class TestRouteMission:
    """route_mission() returns all 4 personas (architect, sapper, auditor, scribe)."""

    def test_returns_all_four_personas(self, router: HybridRouter) -> None:
        decisions = router.route_mission("build a todo app", language="python")
        assert set(decisions.keys()) == {"architect", "sapper", "auditor", "scribe"}

    def test_each_decision_has_correct_persona(
        self, router: HybridRouter
    ) -> None:
        decisions = router.route_mission("build a todo app")
        for persona, d in decisions.items():
            assert d.persona == persona

    def test_each_decision_is_routing_decision(
        self, router: HybridRouter
    ) -> None:
        decisions = router.route_mission("build a todo app")
        for d in decisions.values():
            assert isinstance(d, RoutingDecision)

    def test_each_decision_has_model_id(self, router: HybridRouter) -> None:
        decisions = router.route_mission("build a todo app")
        for d in decisions.values():
            assert d.model_id  # non-empty

    def test_simple_python_task_routes_local_for_non_scribe_personas(
        self, router: HybridRouter
    ) -> None:
        # "hello world" trivial task → local for architect/sapper/auditor; scribe is always API
        decisions = router.route_mission("hello world", language="python")
        for persona, d in decisions.items():
            if persona == "scribe":
                assert d.provider == "api", "scribe is API-only, even for trivial tasks"
            else:
                assert d.provider == "local", f"{persona} should be local for trivial task"


class TestNoApiModels:
    """When no API models are configured, all routing is local (scribe falls back)."""

    def test_all_local_when_no_api_models(self, tmp_path: Path) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        a = ComplexityAssessment(level="novel", score=0.99, signals=[])
        for persona in ("architect", "sapper", "auditor"):
            d = r.route(persona, a)
            assert d.provider == "local", f"{persona} should be local"

    def test_rationale_mentions_no_api_models(self, tmp_path: Path) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        a = ComplexityAssessment(level="novel", score=0.99, signals=[])
        d = r.route("sapper", a)
        assert "no api model" in d.rationale.lower()

    def test_scribe_falls_back_to_local_without_api(self, tmp_path: Path) -> None:
        r = _router_from_yaml(_NO_API_YAML, tmp_path)
        a = ComplexityAssessment(level="trivial", score=0.10, signals=[])
        d = r.route("scribe", a)
        assert d.provider == "local"
        assert "api-only" in d.rationale.lower() or "no api" in d.rationale.lower()


class TestScribeApiOnly:
    """Scribe is API-only — routes to API regardless of task complexity."""

    def test_scribe_routes_api_trivial_task(self, router: HybridRouter) -> None:
        # Even the most trivial task routes scribe to API
        a = ComplexityAssessment(level="trivial", score=0.05, signals=[])
        d = router.route("scribe", a)
        assert d.provider == "api"

    def test_scribe_routes_api_medium_task(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="medium", score=0.50, signals=[])
        d = router.route("scribe", a)
        assert d.provider == "api"

    def test_scribe_routes_api_novel_task(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="novel", score=0.95, signals=[])
        d = router.route("scribe", a)
        assert d.provider == "api"

    def test_scribe_routes_api_always_via_route_mission(
        self, router: HybridRouter
    ) -> None:
        # route_mission() must always return api for scribe, regardless of goal
        for goal in ("hello world", "build a rest api", "implement a compiler"):
            decisions = router.route_mission(goal, language="python")
            assert decisions["scribe"].provider == "api", (
                f"scribe should always route API; got local for goal={goal!r}"
            )

    def test_scribe_persona_in_decision(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="trivial", score=0.05, signals=[])
        d = router.route("scribe", a)
        assert d.persona == "scribe"

    def test_scribe_has_non_empty_model_id(self, router: HybridRouter) -> None:
        a = ComplexityAssessment(level="trivial", score=0.05, signals=[])
        d = router.route("scribe", a)
        assert d.model_id  # non-empty string


class TestCostFirstStrategy:
    """cost-first strategy uses higher thresholds."""

    def test_cost_first_has_higher_sapper_threshold(
        self, tmp_path: Path
    ) -> None:
        r = _router_from_yaml(_COST_FIRST_YAML, tmp_path)
        assert r.strategy == "cost-first"
        # Default cost-first sapper threshold is 0.85, so 0.80 should stay local
        a = ComplexityAssessment(level="complex", score=0.80, signals=[])
        d = r.route("sapper", a)
        assert d.provider == "local"

    def test_cost_first_escalates_at_very_high_score(
        self, tmp_path: Path
    ) -> None:
        r = _router_from_yaml(_COST_FIRST_YAML, tmp_path)
        a = ComplexityAssessment(level="novel", score=0.90, signals=[])
        d = r.route("sapper", a, budget_remaining=100.0)
        assert d.provider == "api"


# ===========================================================================
# Section 3: CostTracker
# ===========================================================================


class TestCostTrackerLocalCalls:
    """Local calls have zero cost."""

    def test_local_call_returns_zero_cost(self, tracker: CostTracker) -> None:
        cost = tracker.record("sapper", "local", "local/qwen-32b", 500, 800)
        assert cost == 0.0

    def test_local_call_counted_in_summary(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 500, 800)
        s = tracker.session_summary()
        assert s["local_calls"] == 1
        assert s["api_calls"] == 0

    def test_local_call_zero_total_cost(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 500, 800)
        s = tracker.session_summary()
        assert s["total_cost"] == 0.0


class TestCostTrackerApiCalls:
    """API calls produce non-zero cost based on token counts."""

    def test_api_call_returns_nonzero_cost(self, tracker: CostTracker) -> None:
        # claude-sonnet-4-6: $0.003/K input + $0.015/K output
        # 1000 input + 1000 output = 0.003 + 0.015 = 0.018
        cost = tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        assert cost == pytest.approx(0.018, rel=1e-4)

    def test_api_call_counted_in_summary(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 500, 800)
        s = tracker.session_summary()
        assert s["api_calls"] == 1
        assert s["local_calls"] == 0

    def test_api_cost_accumulated(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        s = tracker.session_summary()
        assert s["total_cost"] == pytest.approx(0.036, rel=1e-4)

    def test_unknown_model_uses_default_api_rate(self, tracker: CostTracker) -> None:
        cost_known = tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        tracker.reset()
        cost_unknown = tracker.record("sapper", "api", "totally-unknown-model", 1000, 1000)
        # default_api uses same rates as claude-sonnet-4-6
        assert cost_known == pytest.approx(cost_unknown, rel=1e-4)

    def test_gemini_pro_rate_applied(self, tracker: CostTracker) -> None:
        # gemini/gemini-2.5-pro: $0.00125/K input + $0.005/K output
        cost = tracker.record("sapper", "api", "gemini/gemini-2.5-pro", 1000, 1000)
        expected = (1000 / 1000 * 0.00125) + (1000 / 1000 * 0.005)
        assert cost == pytest.approx(expected, rel=1e-4)


class TestMissionCostAggregation:
    """mission_cost() returns only records for the specified mission."""

    def test_mission_cost_isolates_by_id(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000, mission_id="m-001")
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000, mission_id="m-002")
        cost_m1 = tracker.mission_cost("m-001")
        cost_m2 = tracker.mission_cost("m-002")
        assert cost_m1 == pytest.approx(cost_m2, rel=1e-4)
        assert cost_m1 > 0

    def test_mission_cost_returns_zero_for_unknown_mission(
        self, tracker: CostTracker
    ) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000, mission_id="m-001")
        assert tracker.mission_cost("m-999") == 0.0

    def test_mission_cost_sums_multiple_personas(
        self, tracker: CostTracker
    ) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000, mission_id="m-001")
        tracker.record("auditor", "api", "claude-sonnet-4-6", 500, 500, mission_id="m-001")
        cost = tracker.mission_cost("m-001")
        assert cost > 0


class TestSessionSummaryStats:
    """session_summary() returns all expected keys and correct counts."""

    def test_empty_tracker_summary(self, tracker: CostTracker) -> None:
        s = tracker.session_summary()
        assert s["total_calls"] == 0
        assert s["total_cost"] == 0.0
        assert s["local_calls"] == 0
        assert s["api_calls"] == 0
        assert s["savings_pct"] == 0.0

    def test_summary_has_all_required_keys(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 500, 800)
        s = tracker.session_summary()
        required_keys = {
            "total_cost", "local_calls", "api_calls", "cost_by_persona",
            "cost_by_provider", "api_baseline_cost", "savings_pct",
            "total_calls", "total_prompt_tokens", "total_completion_tokens",
        }
        assert required_keys.issubset(s.keys())

    def test_token_counts_accumulated(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 300, 700)
        tracker.record("auditor", "local", "local/qwen-14b", 200, 100)
        s = tracker.session_summary()
        assert s["total_prompt_tokens"] == 500
        assert s["total_completion_tokens"] == 800

    def test_cost_by_persona_aggregated(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        tracker.record("sapper", "local", "local/qwen-32b", 500, 500)
        s = tracker.session_summary()
        # Both sapper calls should appear under "sapper"
        assert "sapper" in s["cost_by_persona"]

    def test_reset_clears_records(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        tracker.reset()
        s = tracker.session_summary()
        assert s["total_calls"] == 0


class TestSavingsPercentage:
    """savings_percentage() and api_baseline_cost() are consistent."""

    def test_all_local_gives_100_percent_savings(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 1000, 1000)
        tracker.record("auditor", "local", "local/qwen-14b", 1000, 1000)
        pct = tracker.savings_percentage()
        assert pct == pytest.approx(100.0, rel=1e-3)

    def test_all_api_gives_zero_savings_for_same_model(
        self, tracker: CostTracker
    ) -> None:
        tracker.record("sapper", "api", "claude-sonnet-4-6", 1000, 1000)
        pct = tracker.savings_percentage()
        # Baseline uses same model → 0% savings
        assert pct == pytest.approx(0.0, abs=0.01)

    def test_mixed_routing_gives_partial_savings(self, tracker: CostTracker) -> None:
        # 1 local + 1 api call — savings should be between 0 and 100
        tracker.record("sapper", "local", "local/qwen-32b", 1000, 1000)
        tracker.record("auditor", "api", "claude-sonnet-4-6", 1000, 1000)
        pct = tracker.savings_percentage()
        assert 0.0 < pct < 100.0

    def test_api_baseline_cost_positive(self, tracker: CostTracker) -> None:
        tracker.record("sapper", "local", "local/qwen-32b", 1000, 1000)
        assert tracker.api_baseline_cost() > 0.0

    def test_savings_zero_when_no_records(self, tracker: CostTracker) -> None:
        assert tracker.savings_percentage() == 0.0


# ===========================================================================
# Section 4: RouterCalibration
# ===========================================================================


class TestCalibrationFromResults:
    """calibrate_from_results() scans evidence files correctly."""

    def _write_evidence(self, tmp_path: Path, name: str, data: dict) -> None:
        ef = tmp_path / name
        ef.write_text(json.dumps(data))

    def test_empty_results_dir_returns_empty_calibration(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = cal.calibrate_from_results(tmp_path)
        assert data["total_missions"] == 0
        assert data["by_complexity"] == {}

    def test_nonexistent_dir_returns_empty_calibration(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        missing = tmp_path / "no_such_dir"
        data = cal.calibrate_from_results(missing)
        assert data["total_missions"] == 0

    def test_single_pass_evidence_counted(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        self._write_evidence(
            tmp_path,
            "evidence_001.json",
            {"task": "Build a Flask REST API", "final_verdict": "PASS",
             "final_score": 0.90, "rounds_taken": 2},
        )
        data = cal.calibrate_from_results(tmp_path)
        assert data["total_missions"] == 1
        assert data["overall_pass_rate"] == pytest.approx(1.0)

    def test_mixed_pass_fail_overall_rate(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        self._write_evidence(
            tmp_path,
            "evidence_001.json",
            {"task": "Build a REST API", "final_verdict": "PASS",
             "final_score": 0.90, "rounds_taken": 2},
        )
        self._write_evidence(
            tmp_path,
            "evidence_002.json",
            {"task": "Build a calculator", "final_verdict": "FAIL",
             "final_score": 0.20, "rounds_taken": 3},
        )
        data = cal.calibrate_from_results(tmp_path)
        assert data["total_missions"] == 2
        assert data["overall_pass_rate"] == pytest.approx(0.5)

    def test_malformed_json_skipped(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        bad = tmp_path / "evidence_bad.json"
        bad.write_text("not valid json {{{")
        self._write_evidence(
            tmp_path,
            "evidence_001.json",
            {"task": "Build a Flask REST API", "final_verdict": "PASS",
             "final_score": 0.90, "rounds_taken": 2},
        )
        data = cal.calibrate_from_results(tmp_path)
        # Bad file silently skipped; 1 valid file parsed
        assert data["total_missions"] == 1

    def test_missing_task_field_skipped(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        self._write_evidence(
            tmp_path,
            "evidence_notask.json",
            {"final_verdict": "PASS", "final_score": 0.80},
        )
        data = cal.calibrate_from_results(tmp_path)
        assert data["total_missions"] == 0


class TestOptimalThreshold:
    """optimal_threshold() returns a float in [0.0, 1.0]."""

    def test_empty_calibration_returns_default(self, cal: RouterCalibration) -> None:
        empty = {"by_complexity": {}, "by_language": {}, "by_goal_type": {},
                 "total_missions": 0, "overall_pass_rate": 0.0}
        threshold = cal.optimal_threshold(empty)
        assert threshold == 0.60

    def test_threshold_in_valid_range(self, cal: RouterCalibration) -> None:
        calibration = {
            "by_complexity": {
                "trivial": {"count": 10, "pass_rate": 0.90, "avg_score": 0.10},
                "simple":  {"count": 15, "pass_rate": 0.80, "avg_score": 0.30},
                "medium":  {"count": 20, "pass_rate": 0.65, "avg_score": 0.50},
                "complex": {"count": 10, "pass_rate": 0.50, "avg_score": 0.70},
                "novel":   {"count": 5,  "pass_rate": 0.30, "avg_score": 0.90},
            },
            "by_language": {},
            "by_goal_type": {},
            "total_missions": 60,
            "overall_pass_rate": 0.70,
        }
        threshold = cal.optimal_threshold(calibration, target_cost_reduction=0.40)
        assert 0.0 <= threshold <= 1.0

    def test_threshold_is_float(self, cal: RouterCalibration) -> None:
        calibration = {
            "by_complexity": {
                "simple": {"count": 30, "pass_rate": 0.80, "avg_score": 0.30},
                "medium": {"count": 20, "pass_rate": 0.60, "avg_score": 0.50},
            },
            "by_language": {},
            "by_goal_type": {},
            "total_missions": 50,
            "overall_pass_rate": 0.70,
        }
        threshold = cal.optimal_threshold(calibration)
        assert isinstance(threshold, float)


class TestCalibrationSaveLoad:
    """save() and load() round-trip calibration data."""

    def test_save_creates_file(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = {"by_complexity": {}, "by_language": {}, "by_goal_type": {},
                 "total_missions": 5, "overall_pass_rate": 0.60}
        out = tmp_path / "calibration.json"
        cal.save(data, out)
        assert out.exists()

    def test_load_returns_saved_data(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        data = {"by_complexity": {"simple": {"count": 5, "pass_rate": 0.8, "avg_score": 0.3}},
                "by_language": {}, "by_goal_type": {}, "total_missions": 5,
                "overall_pass_rate": 0.80}
        out = tmp_path / "calibration.json"
        cal.save(data, out)
        loaded = cal.load(out)
        assert loaded["total_missions"] == 5
        assert loaded["overall_pass_rate"] == pytest.approx(0.80)

    def test_load_missing_file_returns_empty(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        missing = tmp_path / "no_such_file.json"
        data = cal.load(missing)
        assert data["total_missions"] == 0

    def test_load_malformed_json_returns_empty(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        bad = tmp_path / "bad.json"
        bad.write_text("not json {{{")
        data = cal.load(bad)
        assert data["total_missions"] == 0

    def test_save_creates_parent_dirs(
        self, cal: RouterCalibration, tmp_path: Path
    ) -> None:
        deep = tmp_path / "nested" / "dir" / "cal.json"
        data = {"by_complexity": {}, "by_language": {}, "by_goal_type": {},
                 "total_missions": 0, "overall_pass_rate": 0.0}
        cal.save(data, deep)
        assert deep.exists()


# ===========================================================================
# Section 5: Integration tests
# ===========================================================================


class TestFullPipeline:
    """End-to-end: scorer → router → tracker flow."""

    def test_simple_python_all_local_zero_cost(self, tmp_path: Path) -> None:
        tracker = CostTracker()
        r = _router_from_yaml(_MINIMAL_YAML, tmp_path)
        scorer = ComplexityScorer()

        complexity = scorer.assess("hello world", language="python")
        for persona in ("architect", "sapper", "auditor"):
            d = r.route(persona, complexity)
            tracker.record(persona, d.provider, d.model_id, 500, 300, mission_id="m-001")

        assert tracker.session_summary()["total_cost"] == 0.0
        assert tracker.session_summary()["local_calls"] == 3

    def test_novel_nodejs_task_escalates_sapper(self, tmp_path: Path) -> None:
        tracker = CostTracker()
        r = _router_from_yaml(_MINIMAL_YAML, tmp_path)
        scorer = ComplexityScorer()

        # "distributed" + "node.js" = novel score + positive language modifier
        complexity = scorer.assess(
            "build a distributed consensus algorithm", language="node.js"
        )
        assert complexity.score > 0.65  # high enough to trigger API

        sapper_d = r.route("sapper", complexity)
        assert sapper_d.provider == "api"

        # Track the sapper call
        tracker.record("sapper", sapper_d.provider, sapper_d.model_id, 1000, 800,
                       mission_id="m-002")
        assert tracker.session_summary()["api_calls"] == 1

    def test_route_mission_all_four_personas_tracked(self, tmp_path: Path) -> None:
        tracker = CostTracker()
        r = _router_from_yaml(_MINIMAL_YAML, tmp_path)

        decisions = r.route_mission("build a todo app", language="python")
        for persona, d in decisions.items():
            tracker.record(persona, d.provider, d.model_id, 400, 200, mission_id="m-003")

        s = tracker.session_summary()
        assert s["total_calls"] == 4  # architect + sapper + auditor + scribe

    def test_savings_after_mixed_routing(self, tmp_path: Path) -> None:
        tracker = CostTracker()
        r = _router_from_yaml(_MINIMAL_YAML, tmp_path)

        # Route a simple task (local) and a complex task (api for sapper)
        simple = ComplexityAssessment(level="trivial", score=0.10, signals=[])
        novel = ComplexityAssessment(level="novel", score=0.95, signals=[])

        for persona in ("architect", "sapper", "auditor"):
            d_simple = r.route(persona, simple)
            tracker.record(persona, d_simple.provider, d_simple.model_id, 200, 100)

        for persona in ("sapper", "auditor"):
            d_novel = r.route(persona, novel)
            tracker.record(persona, d_novel.provider, d_novel.model_id, 1000, 1000)

        s = tracker.session_summary()
        # Some calls are local, so savings > 0
        assert s["savings_pct"] > 0.0

    def test_cost_first_router_maximises_local_calls(self, tmp_path: Path) -> None:
        r = _router_from_yaml(_COST_FIRST_YAML, tmp_path)
        scorer = ComplexityScorer()

        # "flask app" is medium complexity — should stay local under cost-first
        complexity = scorer.assess("build a flask app", language="python")
        for persona in ("architect", "sapper", "auditor"):
            d = r.route(persona, complexity)
            assert d.provider == "local", (
                f"{persona} should be local for medium task under cost-first strategy"
            )
