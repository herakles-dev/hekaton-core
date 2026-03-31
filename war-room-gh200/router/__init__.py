"""Hekaton hybrid LLM router — Gate G8 implementation.

Provides complexity-based routing between local GH200 models and API models
to achieve >=40% cost reduction vs all-API while maintaining PASS rate quality.

Public API::

    from war_room_gh200.router import (
        HybridRouter,
        ComplexityScorer,
        CostTracker,
        RouterCalibration,
        ComplexityAssessment,
        RoutingDecision,
    )

Quick start::

    scorer = ComplexityScorer()
    router = HybridRouter()   # auto-loads config/router.yaml

    # Route a single mission
    decisions = router.route_mission(
        goal="Build a Flask REST API with JWT auth",
        language="python",
    )
    for persona, decision in decisions.items():
        print(f"{persona}: {decision.provider} -> {decision.model_id}")

    # Track costs
    tracker = CostTracker()
    tracker.record("sapper", "api", "claude-sonnet-4-6", 500, 800)
    summary = tracker.session_summary()
    print(f"Savings: {summary['savings_pct']:.1f}%")

    # Calibrate from results
    cal = RouterCalibration()
    data = cal.calibrate_from_results(Path("results/"))
    threshold = cal.optimal_threshold(data, target_cost_reduction=0.40)
"""

from .calibration import RouterCalibration
from .complexity_scorer import ComplexityAssessment, ComplexityScorer
from .cost_tracker import CostTracker
from .router import HybridRouter, RoutingDecision

__all__ = [
    "HybridRouter",
    "ComplexityScorer",
    "CostTracker",
    "RouterCalibration",
    "ComplexityAssessment",
    "RoutingDecision",
]
