"""Integration tests for the G8 routing chain.

Validates the full chain: router -> scorer -> cost_tracker -> (optional) litellm_bridge.

Test matrix:
    Test 1 — Router + Scorer + Decision chain (no API calls, no vLLM)
    Test 2 — CostTracker recording and session_summary accuracy
    Test 3 — LiteLLM bridge with a real Gemini call (skipped when key absent)
    Test 4 — Full chain mock (no API, no vLLM) via unittest.mock

All tests work on Hetzner (no GH200, no vLLM) and on the GH200 node.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from router import HybridRouter, CostTracker, RoutingDecision, ComplexityScorer

# Config path -- always use the real project config/router.yaml
_HEKATON_ROOT = Path(__file__).parents[2]
_ROUTER_CONFIG = _HEKATON_ROOT / "config" / "router.yaml"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_router(config_path: Path = _ROUTER_CONFIG) -> HybridRouter:
    """Build a HybridRouter with the real project config."""
    return HybridRouter(config_path=config_path)


# ---------------------------------------------------------------------------
# Test 1: Router + Scorer + Decision chain (no API calls)
# ---------------------------------------------------------------------------

class TestRouterDecisionChain:
    """Verify the scorer->router->decision pipeline with no network traffic."""

    def test_simple_python_task_all_local(self):
        """Simple Python task should stay local for architect/sapper/auditor.
        Scribe is API-only and always routes to API regardless of complexity."""
        router = _make_router()
        decisions = router.route_mission(
            goal="Write a function that prints hello world",
            language="python",
        )

        assert set(decisions.keys()) == {"architect", "sapper", "auditor", "scribe"}

        for persona, decision in decisions.items():
            assert isinstance(decision, RoutingDecision)
            assert decision.persona == persona
            assert decision.model_id, f"model_id is empty for {persona}"

            if persona == "scribe":
                # Scribe is API-only — always routes to API
                assert decision.provider == "api", (
                    f"Expected API routing for scribe (API-only persona), "
                    f"got provider={decision.provider!r} rationale={decision.rationale!r}"
                )
            else:
                assert decision.provider == "local", (
                    f"Expected local routing for persona={persona} on trivial task, "
                    f"got provider={decision.provider!r} rationale={decision.rationale!r}"
                )
                # Local model_id must correspond to a local HF repo
                assert "/" in decision.model_id or decision.model_id.startswith("local"), (
                    f"Unexpected model_id format for {persona}: {decision.model_id!r}"
                )

    def test_complex_js_auth_task_sapper_escalates_to_api(self):
        """Complex JS + auth task: sapper should escalate to API (Gemini).

        The keyword 'authentication' is in _COMPLEX_KEYWORDS (score=0.70) and
        'javascript' adds +0.10 = 0.80. With confidence-first strategy and
        sapper threshold of 0.65, sapper must escalate.

        Note: router.yaml has trigger_threshold override of 0.50 in the
        escalation section, which is picked up by _config_threshold. This
        means sapper (0.80 score) is well above any threshold, ensuring
        escalation when API models are present.
        """
        router = _make_router()
        decisions = router.route_mission(
            goal="Build a REST API with authentication and JWT tokens",
            language="javascript",
        )

        assert "sapper" in decisions
        sapper = decisions["sapper"]

        # Sapper must escalate given complex+auth+js score
        assert sapper.provider == "api", (
            f"Expected sapper to route API for complex JS+auth task, "
            f"got provider={sapper.provider!r} rationale={sapper.rationale!r}"
        )
        # Must use a Gemini model (Anthropic models are disabled: enabled: false in config)
        assert "gemini" in sapper.model_id.lower(), (
            f"Expected Gemini model for sapper API route, got {sapper.model_id!r}"
        )

    def test_router_status_reflects_config(self):
        """status() dict should match router.yaml structure."""
        router = _make_router()
        status = router.status()

        assert "strategy" in status
        assert status["strategy"] == "confidence-first"

        assert "local_models" in status
        assert len(status["local_models"]) == 3  # Architect, Sapper, Auditor

        assert "api_models" in status
        # Disabled Anthropic models are filtered out by _parse_models (enabled: false)
        # Enabled Gemini models: gemini-2.5-pro + gemini-2.5-flash = 2
        assert len(status["api_models"]) == 2, (
            f"Expected 2 enabled API models (2 Gemini), got {len(status['api_models'])}: "
            f"{[m['id'] for m in status['api_models']]}"
        )

        assert status["api_configured"] is True

    def test_cost_tracker_empty_at_start(self):
        """A fresh CostTracker should report zero costs and calls."""
        tracker = CostTracker()
        summary = tracker.session_summary()

        assert summary["total_calls"] == 0
        assert summary["local_calls"] == 0
        assert summary["api_calls"] == 0
        assert summary["total_cost"] == 0.0
        assert summary["api_baseline_cost"] == 0.0
        assert summary["savings_pct"] == 0.0
        assert summary["total_prompt_tokens"] == 0
        assert summary["total_completion_tokens"] == 0

    def test_complexity_scorer_trivial(self):
        """A trivial goal should score below 0.40 (simple or trivial level)."""
        scorer = ComplexityScorer()
        assessment = scorer.assess("print hello world", language="python")
        assert assessment.score < 0.40, f"Expected trivial/simple score, got {assessment.score}"
        assert assessment.level in ("trivial", "simple")

    def test_complexity_scorer_novel_task(self):
        """A goal with 'compiler' + 'rust' should score high (complex or novel)."""
        scorer = ComplexityScorer()
        assessment = scorer.assess(
            "Write a self-hosting compiler from scratch", language="rust"
        )
        assert assessment.score >= 0.70, f"Expected complex/novel score, got {assessment.score}"
        assert assessment.level in ("complex", "novel")
        assert len(assessment.signals) > 0

    def test_scribe_always_api(self):
        """Scribe is API-only: even a trivial task routes scribe to API."""
        router = _make_router()
        for goal in ("print hello world", "add two numbers", "build a compiler"):
            decisions = router.route_mission(goal=goal, language="python")
            assert "scribe" in decisions, "route_mission must include scribe"
            scribe_decision = decisions["scribe"]
            assert scribe_decision.provider == "api", (
                f"scribe must always route to API; got provider={scribe_decision.provider!r} "
                f"for goal={goal!r} rationale={scribe_decision.rationale!r}"
            )
            assert scribe_decision.model_id, "scribe model_id must be non-empty"
            assert scribe_decision.persona == "scribe"


# ---------------------------------------------------------------------------
# Test 2: CostTracker recording and session_summary
# ---------------------------------------------------------------------------

class TestCostTrackerRecording:
    """Verify cost accounting accuracy with mixed local and API calls."""

    def test_local_calls_cost_zero(self):
        """Local calls should never add to actual cost."""
        tracker = CostTracker()
        tracker.record(
            persona="architect",
            provider="local",
            model_id="ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4",
            prompt_tokens=4000,
            completion_tokens=1000,
        )
        summary = tracker.session_summary()
        assert summary["total_cost"] == 0.0
        assert summary["local_calls"] == 1
        assert summary["api_calls"] == 0
        assert summary["total_prompt_tokens"] == 4000
        assert summary["total_completion_tokens"] == 1000

    def test_api_calls_accrue_cost(self):
        """API calls should produce a positive cost."""
        tracker = CostTracker()
        tracker.record(
            persona="sapper",
            provider="api",
            model_id="gemini/gemini-2.5-flash",
            prompt_tokens=4000,
            completion_tokens=2000,
        )
        summary = tracker.session_summary()
        assert summary["api_calls"] == 1
        assert summary["total_cost"] > 0.0

    def test_savings_pct_positive_when_mixing_local_and_api(self):
        """When most calls are local, savings_pct vs all-API baseline must be > 0."""
        tracker = CostTracker()

        # 2 local calls
        for persona in ["architect", "auditor"]:
            tracker.record(
                persona=persona,
                provider="local",
                model_id="local-model",
                prompt_tokens=4000,
                completion_tokens=2000,
            )

        # 1 API call (sapper escalated)
        tracker.record(
            persona="sapper",
            provider="api",
            model_id="gemini/gemini-2.5-flash",
            prompt_tokens=4000,
            completion_tokens=2000,
        )

        summary = tracker.session_summary()
        assert summary["total_calls"] == 3
        assert summary["local_calls"] == 2
        assert summary["api_calls"] == 1
        assert summary["savings_pct"] > 0.0, (
            f"Expected positive savings when 2/3 calls are local, "
            f"got savings_pct={summary['savings_pct']}"
        )
        # 2 local calls = $0 actual vs significant baseline; savings should be high
        assert summary["savings_pct"] > 50.0, (
            f"Expected >50% savings with 2/3 local calls, got {summary['savings_pct']:.1f}%"
        )

    def test_session_summary_keys_complete(self):
        """session_summary() must always return all documented keys."""
        tracker = CostTracker()
        tracker.record("sapper", "local", "local-model", 100, 200)
        summary = tracker.session_summary()

        required_keys = {
            "total_cost", "local_calls", "api_calls", "cost_by_persona",
            "cost_by_provider", "api_baseline_cost", "savings_pct",
            "total_calls", "total_prompt_tokens", "total_completion_tokens",
        }
        missing = required_keys - set(summary.keys())
        assert not missing, f"session_summary() is missing keys: {missing}"

    def test_mission_cost_isolation(self):
        """mission_cost() returns only costs for the specified mission_id."""
        tracker = CostTracker()

        # Two missions, one API call each
        tracker.record("sapper", "api", "gemini/gemini-2.5-flash",
                       1000, 500, mission_id="mission-A")
        tracker.record("sapper", "api", "gemini/gemini-2.5-flash",
                       2000, 1000, mission_id="mission-B")

        cost_a = tracker.mission_cost("mission-A")
        cost_b = tracker.mission_cost("mission-B")

        assert cost_a > 0.0
        assert cost_b > 0.0
        assert cost_b > cost_a  # mission-B has more tokens
        # Total must equal sum of the two
        total = sum(r.cost_usd for r in tracker._records)
        assert abs((cost_a + cost_b) - total) < 1e-9

    def test_cost_tracker_reset(self):
        """reset() clears all records."""
        tracker = CostTracker()
        tracker.record("sapper", "api", "gemini/gemini-2.5-flash", 1000, 500)
        assert tracker.session_summary()["total_calls"] == 1

        tracker.reset()
        summary = tracker.session_summary()
        assert summary["total_calls"] == 0
        assert summary["total_cost"] == 0.0


# ---------------------------------------------------------------------------
# Test 3: LiteLLM bridge with a real Gemini call (requires GEMINI_API_KEY)
# ---------------------------------------------------------------------------

_HAS_GEMINI_KEY = bool(os.environ.get("GEMINI_API_KEY"))

@pytest.mark.skipif(
    not _HAS_GEMINI_KEY,
    reason="GEMINI_API_KEY not set — skipping live API test",
)
class TestLiteLLMBridgeLive:
    """Live Gemini call through LiteLLM bridge (skipped when key absent)."""

    def test_api_completion_returns_content(self):
        """api_completion() should return a dict with content and token counts."""
        from router.litellm_bridge import api_completion

        messages = [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user",   "content": "Reply with exactly one word: OK"},
        ]

        t0 = time.perf_counter()
        result = asyncio.run(
            api_completion(
                model_id="gemini/gemini-2.5-flash",
                messages=messages,
                max_tokens=16,
                temperature=0.0,
                persona="sapper",
            )
        )
        elapsed = time.perf_counter() - t0

        assert isinstance(result, dict), f"Expected dict, got {type(result)}"
        assert "content" in result, f"Missing 'content' key: {result.keys()}"
        assert "prompt_tokens" in result, f"Missing 'prompt_tokens': {result.keys()}"
        assert "completion_tokens" in result, f"Missing 'completion_tokens': {result.keys()}"

        assert isinstance(result["content"], str)
        assert len(result["content"]) > 0, "content must be non-empty"

        assert isinstance(result["prompt_tokens"], int)
        assert result["prompt_tokens"] > 0, "prompt_tokens must be positive"

        assert isinstance(result["completion_tokens"], int)
        assert result["completion_tokens"] > 0, "completion_tokens must be positive"

        assert elapsed < 30.0, (
            f"api_completion took {elapsed:.1f}s — expected under 30s"
        )

    def test_api_completion_is_available(self):
        """is_available() returns True when litellm is installed."""
        from router.litellm_bridge import is_available
        assert is_available() is True

    def test_validate_env_with_real_key(self):
        """validate_env() returns True when GEMINI_API_KEY is set."""
        from router.litellm_bridge import validate_env
        assert validate_env("gemini/gemini-2.5-flash") is True
        assert validate_env("gemini/gemini-2.5-pro") is True


# ---------------------------------------------------------------------------
# Test 4: Full chain mock (no API, no vLLM)
# ---------------------------------------------------------------------------

class TestFullChainMock:
    """End-to-end routing chain with all network calls mocked out."""

    def _make_mock_sitrep(self) -> Any:
        """Create a minimal fake Sitrep object that project_runner expects."""
        sitrep = MagicMock()
        sitrep.final_verdict = "PASS"
        sitrep.final_score = 0.95
        sitrep.rounds_taken = 2
        sitrep.total_ms = 1200.0
        sitrep.approved_artifact = "def hello():\n    return 'hello'"
        return sitrep

    def test_routing_decision_passed_through_cost_tracker(self):
        """Router decisions are correctly fed into CostTracker.record()."""
        router = _make_router()
        tracker = CostTracker()

        # Use a complex JS+auth task — should escalate sapper
        decisions = router.route_mission(
            goal="Build REST API with authentication and JWT in javascript",
            language="javascript",
        )

        # Simulate what project_runner.py does: record each persona's usage
        rounds_taken = 2
        prompt_tokens = 4000
        completion_tokens = 2000
        for persona, decision in decisions.items():
            tracker.record(
                persona=persona,
                provider=decision.provider,
                model_id=decision.model_id,
                prompt_tokens=prompt_tokens * rounds_taken,
                completion_tokens=completion_tokens * rounds_taken,
                mission_id="test-mission-001",
            )

        summary = tracker.session_summary()
        assert summary["total_calls"] == 4  # one per persona (architect, sapper, auditor, scribe)
        # local_calls + api_calls must sum to total_calls
        assert summary["local_calls"] + summary["api_calls"] == 4
        # Sapper should be API given complex JS+auth; scribe is always API
        assert summary["api_calls"] >= 2, "Sapper should have escalated + scribe is always API"

        # Mission cost should be recorded
        mission_cost = tracker.mission_cost("test-mission-001")
        assert mission_cost >= 0.0  # could be 0 if all local

    def test_sapper_api_decision_has_gemini_model(self):
        """When sapper escalates, it gets a Gemini model (Anthropic disabled)."""
        router = _make_router()
        decisions = router.route_mission(
            goal="Implement a distributed consensus algorithm with cryptography",
            language="python",
        )
        sapper = decisions["sapper"]
        if sapper.provider == "api":
            # Must be Gemini since Anthropic models have enabled: false
            assert "gemini" in sapper.model_id.lower(), (
                f"API-routed sapper should use Gemini, got {sapper.model_id!r}"
            )

    @patch("router.litellm_bridge.api_completion")
    def test_litellm_bridge_mock_callable(self, mock_completion):
        """api_completion can be mocked and returns the expected dict shape."""
        mock_completion.return_value = {
            "content": "mock response from sapper",
            "prompt_tokens": 512,
            "completion_tokens": 256,
        }

        from router.litellm_bridge import api_completion

        result = asyncio.run(
            api_completion(
                model_id="gemini/gemini-2.5-flash",
                messages=[{"role": "user", "content": "test"}],
                max_tokens=64,
                temperature=0.0,
                persona="sapper",
            )
        )

        assert result["content"] == "mock response from sapper"
        assert result["prompt_tokens"] == 512
        assert result["completion_tokens"] == 256
        mock_completion.assert_called_once()

    def test_router_and_cost_tracker_savings_target(self):
        """Simulate a 10-mission session; verify savings_pct meets G8 40% target.

        Scenario: simple tasks (trivial keyword) all route local.
        All 4 personas local = 100% savings vs all-API baseline.
        """
        router = _make_router()
        tracker = CostTracker()

        for i in range(10):
            decisions = router.route_mission(
                goal="Write a function to reverse a string",
                language="python",
            )
            for persona, decision in decisions.items():
                tracker.record(
                    persona=persona,
                    provider=decision.provider,
                    model_id=decision.model_id,
                    prompt_tokens=4000,
                    completion_tokens=2000,
                    mission_id=f"mission-{i:03d}",
                )

        summary = tracker.session_summary()
        # All trivial/simple tasks should be local for architect/sapper/auditor;
        # scribe routes API but that's expected and still >=40% savings overall.
        assert summary["savings_pct"] >= 40.0, (
            f"G8 requires >=40% cost savings; got {summary['savings_pct']:.1f}%"
        )
        assert summary["total_calls"] == 40  # 10 missions * 4 personas (incl. scribe)

    def test_routing_decision_fields_complete(self):
        """RoutingDecision must always have all required fields populated."""
        router = _make_router()
        decisions = router.route_mission("Add two numbers", language="python")

        for persona, decision in decisions.items():
            assert decision.provider in ("local", "api"), (
                f"{persona}: provider must be 'local' or 'api', got {decision.provider!r}"
            )
            assert decision.model_id, f"{persona}: model_id must be non-empty"
            assert decision.persona == persona, (
                f"decision.persona={decision.persona!r} != {persona!r}"
            )
            assert decision.rationale, f"{persona}: rationale must be non-empty"
            assert isinstance(decision.estimated_cost, float), (
                f"{persona}: estimated_cost must be float"
            )

    def test_router_config_threshold_override(self):
        """router.yaml sets trigger_threshold: 0.50 in [escalation]; verify it is loaded."""
        router = _make_router()
        # The config_threshold_override should be 0.50 per router.yaml
        status = router.status()
        override = status.get("config_threshold_override")
        assert override == 0.50, (
            f"Expected config_threshold_override=0.50 from router.yaml, got {override!r}"
        )
