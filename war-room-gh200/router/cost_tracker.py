"""Cost tracker for Hekaton hybrid LLM router.

Records per-call token usage, computes actual vs API-baseline costs, and
produces session-level cost summaries for G8 cost-reduction reporting.

Works standalone — no database or network required at init time.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default API cost table (USD per 1K tokens, input+output averaged)
# ---------------------------------------------------------------------------
# Claude Sonnet: $3/M input + $15/M output → $0.003/K + $0.015/K
# Gemini 2.5 Pro: $1.25/M input + $5/M output → $0.00125/K + $0.005/K
# Gemini 2.5 Flash: $0.15/M input + $0.60/M output → $0.00015/K + $0.0006/K
# We store separate input/output rates for accuracy.
_DEFAULT_API_COSTS: dict[str, dict[str, float]] = {
    # Claude Sonnet 4 (current)
    "claude-sonnet-4-6": {
        "input_per_1k": 0.003,
        "output_per_1k": 0.015,
    },
    # Claude Haiku (cheaper option)
    "claude-haiku": {
        "input_per_1k": 0.00025,
        "output_per_1k": 0.00125,
    },
    # Gemini 2.5 Pro (primary tier)
    "gemini/gemini-2.5-pro": {
        "input_per_1k": 0.00125,
        "output_per_1k": 0.005,
    },
    # Gemini 2.5 Flash (budget tier)
    "gemini/gemini-2.5-flash": {
        "input_per_1k": 0.00015,
        "output_per_1k": 0.0006,
    },
    # Default API fallback (claude-sonnet rate)
    "default_api": {
        "input_per_1k": 0.003,
        "output_per_1k": 0.015,
    },
}

# Local models are $0 — GH200 cost is amortised into hourly rate
_LOCAL_COST: dict[str, float] = {
    "input_per_1k": 0.0,
    "output_per_1k": 0.0,
}

# Default API model to use for baseline comparison (all-API scenario)
_BASELINE_API_MODEL = "claude-sonnet-4-6"


@dataclass
class CallRecord:
    """A single LLM call record."""

    persona: str
    provider: str          # "local" or "api"
    model_id: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    mission_id: Optional[str] = None
    baseline_cost_usd: float = 0.0   # What this call would cost if API


class CostTracker:
    """Track LLM call costs across a session.

    Maintains an in-memory log of all calls.  Provides mission-level and
    session-level summaries, including the savings percentage vs an all-API
    baseline.

    Args:
        model_costs: Override cost rates per model.  Dict format::

                {
                    "my-model": {"input_per_1k": 0.001, "output_per_1k": 0.005}
                }

            Local models are always $0 regardless of this dict.
        baseline_model: API model used to compute the all-API baseline cost.
            Defaults to "claude-sonnet-4-6".
    """

    def __init__(
        self,
        model_costs: Optional[dict] = None,
        baseline_model: str = _BASELINE_API_MODEL,
    ) -> None:
        self._cost_table: dict[str, dict[str, float]] = dict(_DEFAULT_API_COSTS)
        if model_costs:
            for model_id, rates in model_costs.items():
                self._cost_table[model_id] = rates

        self._baseline_model = baseline_model
        self._records: list[CallRecord] = []

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record(
        self,
        persona: str,
        provider: str,
        model_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        mission_id: Optional[str] = None,
    ) -> float:
        """Record a single LLM call and return its cost in USD.

        Args:
            persona: War Room persona name ("architect", "sapper", etc.).
            provider: "local" or "api".
            model_id: HF repo ID or API model identifier.
            prompt_tokens: Input token count.
            completion_tokens: Output token count.
            mission_id: Optional mission identifier for per-mission reporting.

        Returns:
            Actual cost in USD for this call.
        """
        actual_cost = self._compute_cost(provider, model_id, prompt_tokens, completion_tokens)
        baseline_cost = self._compute_baseline_cost(prompt_tokens, completion_tokens)

        rec = CallRecord(
            persona=persona,
            provider=provider,
            model_id=model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=actual_cost,
            mission_id=mission_id,
            baseline_cost_usd=baseline_cost,
        )
        self._records.append(rec)

        logger.debug(
            "CostTracker.record: persona=%s provider=%s model=%s "
            "tokens=%d+%d cost=$%.5f",
            persona, provider, model_id,
            prompt_tokens, completion_tokens, actual_cost,
        )
        return actual_cost

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------

    def mission_cost(self, mission_id: str) -> float:
        """Total actual cost for a specific mission in USD."""
        return sum(r.cost_usd for r in self._records if r.mission_id == mission_id)

    def session_summary(self) -> dict:
        """Session-level cost summary.

        Returns:
            Dict with keys:
                total_cost:          Actual session cost in USD.
                local_calls:         Number of calls routed local.
                api_calls:           Number of calls routed to API.
                cost_by_persona:     {persona: actual_cost_usd}
                cost_by_provider:    {"local": cost, "api": cost}
                api_baseline_cost:   Hypothetical all-API session cost.
                savings_pct:         Percentage cost savings vs baseline.
                total_calls:         Total calls recorded.
                total_prompt_tokens: Total prompt tokens consumed.
                total_completion_tokens: Total completion tokens consumed.
        """
        total_cost = sum(r.cost_usd for r in self._records)
        local_calls = sum(1 for r in self._records if r.provider == "local")
        api_calls = sum(1 for r in self._records if r.provider == "api")

        cost_by_persona: dict[str, float] = {}
        for r in self._records:
            cost_by_persona[r.persona] = cost_by_persona.get(r.persona, 0.0) + r.cost_usd

        cost_by_provider: dict[str, float] = {"local": 0.0, "api": 0.0}
        for r in self._records:
            provider_key = r.provider if r.provider in cost_by_provider else "api"
            cost_by_provider[provider_key] += r.cost_usd

        baseline = self.api_baseline_cost()
        savings = self.savings_percentage()

        return {
            "total_cost": round(total_cost, 6),
            "local_calls": local_calls,
            "api_calls": api_calls,
            "cost_by_persona": {k: round(v, 6) for k, v in cost_by_persona.items()},
            "cost_by_provider": {k: round(v, 6) for k, v in cost_by_provider.items()},
            "api_baseline_cost": round(baseline, 6),
            "savings_pct": round(savings, 2),
            "total_calls": len(self._records),
            "total_prompt_tokens": sum(r.prompt_tokens for r in self._records),
            "total_completion_tokens": sum(r.completion_tokens for r in self._records),
        }

    def api_baseline_cost(self) -> float:
        """Hypothetical cost if ALL calls had gone to the baseline API model."""
        return sum(r.baseline_cost_usd for r in self._records)

    def savings_percentage(self) -> float:
        """Percentage cost reduction vs all-API baseline.

        Returns 0.0 if baseline is zero (no calls recorded yet).
        """
        baseline = self.api_baseline_cost()
        if baseline == 0.0:
            return 0.0
        actual = sum(r.cost_usd for r in self._records)
        return (baseline - actual) / baseline * 100.0

    def persist(self, database_url: str = "postgresql://hekaton@localhost:5470/hekaton") -> int:
        """Persist all in-memory records to PostgreSQL mission_costs table.

        Returns:
            Number of records persisted.
        """
        if not self._records:
            return 0
        try:
            import psycopg2
            conn = psycopg2.connect(database_url)
            conn.autocommit = True
            with conn.cursor() as cur:
                for r in self._records:
                    cur.execute(
                        """INSERT INTO mission_costs
                           (mission_id, persona, provider, model_id,
                            prompt_tokens, completion_tokens, cost_usd, baseline_cost_usd)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                        (r.mission_id or "unknown", r.persona, r.provider,
                         r.model_id, r.prompt_tokens, r.completion_tokens,
                         r.cost_usd, r.baseline_cost_usd),
                    )
            conn.close()
            count = len(self._records)
            logger.info("Persisted %d cost records to database.", count)
            return count
        except Exception as exc:
            logger.warning("Failed to persist cost records: %s", exc)
            return 0

    def reset(self) -> None:
        """Clear all recorded calls (start a new session)."""
        self._records.clear()

    # ------------------------------------------------------------------
    # Internal cost computation
    # ------------------------------------------------------------------

    def _compute_cost(
        self,
        provider: str,
        model_id: str,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> float:
        """Compute actual cost for a single call."""
        if provider == "local":
            return 0.0

        rates = self._cost_table.get(model_id, self._cost_table.get("default_api", _LOCAL_COST))
        input_cost = (prompt_tokens / 1000.0) * rates.get("input_per_1k", 0.0)
        output_cost = (completion_tokens / 1000.0) * rates.get("output_per_1k", 0.0)
        return input_cost + output_cost

    def _compute_baseline_cost(
        self,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> float:
        """Compute cost as if routed to the baseline API model."""
        rates = self._cost_table.get(
            self._baseline_model,
            self._cost_table.get("default_api", _LOCAL_COST),
        )
        input_cost = (prompt_tokens / 1000.0) * rates.get("input_per_1k", 0.0)
        output_cost = (completion_tokens / 1000.0) * rates.get("output_per_1k", 0.0)
        return input_cost + output_cost
