"""Hybrid LLM router for Hekaton War Room.

Routes War Room personas to local GH200 models or external API:
  - Architect, Sapper, Auditor: local-first, escalate to API on complexity
  - Scribe: API-only (Gemini Flash) — SITREP compilation, no local model
  - Formation B roles (worker, reasoner, executor, commander, researcher):
    supported via role-based threshold fallback; numbered suffixes like
    "sapper_1" or "worker_2" resolve to their base-role thresholds.

Loads config from config/router.yaml (auto-detected from project root).
Works standalone — no database or network required at init time.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .complexity_scorer import ComplexityAssessment, ComplexityScorer
from .cost_tracker import CostTracker

try:
    from ..zmq_broker.config_loader import load_router_yaml as _load_router_yaml_from_cl
except ImportError:
    try:
        from zmq_broker.config_loader import load_router_yaml as _load_router_yaml_from_cl
    except ImportError:
        _load_router_yaml_from_cl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Routing strategy constants
# ---------------------------------------------------------------------------
_STRATEGY_CONFIDENCE_FIRST = "confidence-first"
_STRATEGY_COST_FIRST = "cost-first"
_STRATEGY_QUALITY_FIRST = "quality-first"

_VALID_STRATEGIES = (
    _STRATEGY_CONFIDENCE_FIRST,
    _STRATEGY_COST_FIRST,
    _STRATEGY_QUALITY_FIRST,
)

# Scribe has no local model — always routes to API (Gemini Flash).
# This is the default set used when no explicit api_only_personas override is
# passed to route() or route_mission().  Callers may extend it for Formation B
# by passing their own set; the module-level default is never mutated.
_API_ONLY_PERSONAS: frozenset[str] = frozenset({"scribe"})

# Default escalation thresholds per persona per strategy.
# Architect/Sapper/Auditor: local-first, escalate on complexity.
# Scribe: always API (threshold 0.0 = always escalate).
# Formation B roles (worker, reasoner, executor, commander, researcher):
#   numbered variants like "sapper_1" resolve to the base-role entry here.
_DEFAULT_THRESHOLDS: dict[str, dict[str, float]] = {
    # confidence-first: escalate only when score exceeds threshold
    _STRATEGY_CONFIDENCE_FIRST: {
        "architect":  0.80,   # only novel tasks need API-level planning
        "sapper":     0.65,   # complex code benefits most from API quality
        "auditor":    0.70,   # borderline verdicts need precision
        "scribe":     0.0,    # always API — no local model
        # Formation B roles
        "worker":     0.50,   # medium — send complex tasks to API
        "reasoner":   0.70,   # similar to auditor — reasoning quality matters
        "executor":   0.30,   # low — tool calling is simple, keep local
        "commander":  0.80,   # high — only escalate very complex orchestration
        "researcher": 0.40,   # low-medium — research queries are usually straightforward
    },
    # cost-first: keep local unless minimum quality cannot be achieved
    _STRATEGY_COST_FIRST: {
        "architect":  0.90,
        "sapper":     0.85,
        "auditor":    0.90,
        "scribe":     0.0,    # always API — no local model
        # Formation B roles
        "worker":     0.75,
        "reasoner":   0.85,
        "executor":   0.55,
        "commander":  0.90,
        "researcher": 0.65,
    },
    # quality-first: escalate earlier to maximise PASS rate
    _STRATEGY_QUALITY_FIRST: {
        "architect":  0.50,
        "sapper":     0.45,
        "auditor":    0.55,
        "scribe":     0.0,    # always API — no local model
        # Formation B roles
        "worker":     0.35,
        "reasoner":   0.40,
        "executor":   0.20,
        "commander":  0.50,
        "researcher": 0.30,
    },
}

# ---------------------------------------------------------------------------
# Role-name helpers
# ---------------------------------------------------------------------------

def _base_role(persona: str) -> str:
    """Strip a trailing numeric suffix from a persona name.

    Examples:
        "sapper_1"  -> "sapper"
        "worker_12" -> "worker"
        "auditor"   -> "auditor"
        "sapper1"   -> "sapper1"  (no underscore — unchanged)
    """
    if "_" in persona:
        base, _, suffix = persona.rpartition("_")
        if suffix.isdigit():
            return base
    return persona


@dataclass
class ModelEntry:
    """A single model entry from router.yaml providers list."""

    id: str
    roles: list[str]
    cost_per_1k_tokens: float = 0.0
    max_context: int = 4096


@dataclass
class RoutingDecision:
    """Output of HybridRouter.route() — routing decision for one persona.

    Attributes:
        provider: "local" or "api".
        model_id: HF repo ID or API model name.
        persona: Which persona this decision applies to.
        rationale: Human-readable explanation of the routing choice.
        estimated_cost: Estimated cost per 1K tokens for this model (USD).
    """

    provider: str
    model_id: str
    persona: str
    rationale: str
    estimated_cost: float


def _find_project_root(start: Path) -> Optional[Path]:
    """Walk up from start to find project root (directory with config/router.yaml)."""
    current = start.resolve()
    for _ in range(10):
        if (current / "config" / "router.yaml").exists():
            return current
        current = current.parent
    return None


class HybridRouter:
    """Route War Room personas to local or API models based on task complexity.

    Loads routing configuration from config/router.yaml (auto-detected from
    the current working directory or the module's file location).

    Strategies:
        confidence-first (default): Use local unless complexity score exceeds
            a per-persona threshold.  Balances cost and quality.
        cost-first: Always local unless quality minimum cannot be met.
            Maximises cost savings at potential quality cost.
        quality-first: Escalate to API when budget allows and complexity > 0.5.
            Minimises FAIL rate regardless of cost.

    Persona routing rules (3 local + 1 API-only):
        Architect: Local-first, escalate for novel tasks.
        Sapper:    Local-first, escalate for complex code.
        Auditor:   Local-first, escalate for borderline verdicts.
        Scribe:    API-only (Gemini Flash) — SITREP compilation.

    Args:
        config_path: Path to router.yaml.  Auto-detected if None.
        scorer: ComplexityScorer instance.  A default is created if None.
        cost_tracker: CostTracker instance.  A default is created if None.
    """

    STRATEGIES = _VALID_STRATEGIES

    def __init__(
        self,
        config_path: Optional[Path] = None,
        scorer: Optional[ComplexityScorer] = None,
        cost_tracker: Optional[CostTracker] = None,
    ) -> None:
        self._config = self._load_config(config_path)
        self._strategy: str = self._config.get("strategy", _STRATEGY_CONFIDENCE_FIRST)
        if self._strategy not in _VALID_STRATEGIES:
            logger.warning(
                "HybridRouter: unknown strategy '%s', falling back to '%s'",
                self._strategy, _STRATEGY_CONFIDENCE_FIRST,
            )
            self._strategy = _STRATEGY_CONFIDENCE_FIRST

        # Parse model lists from config
        self._local_models: list[ModelEntry] = self._parse_models(
            self._config.get("providers", {}).get("local", {}).get("models", [])
        )
        self._api_models: list[ModelEntry] = self._parse_models(
            self._config.get("providers", {}).get("api", {}).get("models", [])
        )

        # Build persona → model lookup tables
        self._local_by_role: dict[str, ModelEntry] = {}
        for m in self._local_models:
            for role in m.roles:
                self._local_by_role[role.lower()] = m

        self._api_by_role: dict[str, ModelEntry] = {}
        for m in self._api_models:
            for role in m.roles:
                # Last definition wins — models appear in order of preference
                self._api_by_role[role.lower()] = m

        # Read escalation threshold override from config
        esc = self._config.get("escalation", {})
        self._config_threshold: Optional[float] = esc.get("trigger_threshold")

        self._scorer = scorer or ComplexityScorer()
        self._cost_tracker = cost_tracker or CostTracker()

        logger.info(
            "HybridRouter: strategy=%s local_models=%d api_models=%d",
            self._strategy, len(self._local_models), len(self._api_models),
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def route(
        self,
        persona: str,
        complexity: ComplexityAssessment,
        budget_remaining: float = float("inf"),
        api_only_personas: Optional[frozenset[str]] = None,
    ) -> RoutingDecision:
        """Route a single persona request.

        Args:
            persona: Persona name.  Standard names ("architect", "sapper",
                "auditor", "scribe") or Formation B names with numeric suffixes
                ("sapper_1", "worker_3", "reasoner_2").
            complexity: ComplexityAssessment from ComplexityScorer.assess().
            budget_remaining: Remaining cost budget in USD.  When this is
                zero or negative, always routes local regardless of strategy.
            api_only_personas: Override the module-level ``_API_ONLY_PERSONAS``
                set.  Pass a frozenset of lowercase persona names that should
                always be routed to API (no local fallback unless no API model
                is configured).  If None, the default ``{"scribe"}`` applies.

        Returns:
            RoutingDecision with provider, model_id, persona, rationale, and
            estimated_cost.
        """
        persona_lower = persona.lower()
        effective_api_only = (
            api_only_personas if api_only_personas is not None else _API_ONLY_PERSONAS
        )

        # API-only personas (Scribe by default) → always route to API
        if persona_lower in effective_api_only:
            api_decision = self._api_decision(persona_lower, complexity, 0.0)
            if api_decision is not None:
                return api_decision
            # No API available — fall back to local with warning
            return self._local_decision(
                persona_lower,
                rationale=(
                    f"'{persona_lower}' is API-only but no API model configured; "
                    f"falling back to local (SITREP quality may degrade)"
                ),
            )

        # Budget exhausted → always local
        if budget_remaining <= 0.0:
            return self._local_decision(
                persona_lower,
                rationale=f"budget exhausted (remaining=${budget_remaining:.4f}), routing local",
            )

        # No API models configured → always local
        if not self._api_models:
            return self._local_decision(
                persona_lower,
                rationale="no API models configured in router.yaml, routing local",
            )

        threshold = self._escalation_threshold(persona_lower)
        should_escalate = self._should_escalate(
            persona_lower, complexity, threshold, budget_remaining
        )

        if should_escalate:
            api_decision = self._api_decision(persona_lower, complexity, threshold)
            if api_decision is not None:
                return api_decision
            # No API model found for this persona — fall back to local
            return self._local_decision(
                persona_lower,
                rationale=(
                    f"no API model available for persona '{persona_lower}', "
                    f"routing local despite complexity {complexity.score:.2f}"
                ),
            )

        return self._local_decision(
            persona_lower,
            rationale=(
                f"complexity {complexity.score:.2f} ({complexity.level}) "
                f"below threshold {threshold:.2f} for strategy '{self._strategy}'"
            ),
        )

    def route_mission(
        self,
        goal: str,
        language: str = "python",
        personas: Optional[list[str]] = None,
        api_only_personas: Optional[frozenset[str]] = None,
    ) -> dict[str, RoutingDecision]:
        """Route all personas for a mission.

        Assesses task complexity once, then routes each persona independently.
        By default routes the legacy 4-persona set (architect, sapper, auditor,
        scribe) with backward-compatible behaviour.  Pass ``personas`` to use a
        custom list — e.g. Formation B's 12-instance set.

        Args:
            goal: Mission goal / task description.
            language: Target programming language.
            personas: Optional list of persona names to route.  If None, the
                legacy default set ("architect", "sapper", "auditor", "scribe")
                is used.  Numbered suffixes like "sapper_1" are fully supported
                — threshold lookup falls back to the base role automatically.
            api_only_personas: Optional override for the API-only persona set.
                If None, the module-level default ``{"scribe"}`` applies.
                Pass a frozenset to declare additional API-only personas, e.g.
                ``frozenset({"scribe", "reasoner_1"})``.

        Returns:
            Dict mapping persona name to RoutingDecision for every persona in
            the resolved persona list.
        """
        effective_personas = (
            personas
            if personas is not None
            else ["architect", "sapper", "auditor", "scribe"]
        )

        complexity = self._scorer.assess(goal, language=language)
        logger.info(
            "HybridRouter.route_mission: goal=%r language=%s "
            "complexity=%s score=%.3f signals=%s personas=%s",
            goal[:60], language,
            complexity.level, complexity.score,
            complexity.signals,
            effective_personas,
        )

        decisions: dict[str, RoutingDecision] = {}
        for persona in effective_personas:
            decisions[persona] = self.route(
                persona,
                complexity,
                api_only_personas=api_only_personas,
            )

        return decisions

    @property
    def strategy(self) -> str:
        """Current routing strategy name."""
        return self._strategy

    @property
    def local_models(self) -> list[ModelEntry]:
        """List of configured local models."""
        return list(self._local_models)

    @property
    def api_models(self) -> list[ModelEntry]:
        """List of configured API models."""
        return list(self._api_models)

    def status(self) -> dict:
        """Return a summary of the router configuration."""
        return {
            "strategy": self._strategy,
            "local_models": [
                {"id": m.id, "roles": m.roles, "max_context": m.max_context}
                for m in self._local_models
            ],
            "api_models": [
                {
                    "id": m.id,
                    "roles": m.roles,
                    "cost_per_1k_tokens": m.cost_per_1k_tokens,
                    "max_context": m.max_context,
                }
                for m in self._api_models
            ],
            "thresholds": _DEFAULT_THRESHOLDS.get(self._strategy, {}),
            "config_threshold_override": self._config_threshold,
            "api_configured": bool(self._api_models),
        }

    # ------------------------------------------------------------------
    # Internal routing logic
    # ------------------------------------------------------------------

    def _should_escalate(
        self,
        persona: str,
        complexity: ComplexityAssessment,
        threshold: float,
        budget_remaining: float,
    ) -> bool:
        """Determine if this persona call should be escalated to API."""
        score = complexity.score

        if self._strategy == _STRATEGY_CONFIDENCE_FIRST:
            return score >= threshold

        if self._strategy == _STRATEGY_COST_FIRST:
            # Only escalate if score is very high AND budget remains
            return score >= threshold and budget_remaining > 0.01

        if self._strategy == _STRATEGY_QUALITY_FIRST:
            # Escalate when budget allows and score is moderate or higher
            min_api_cost = self._min_api_cost()
            can_afford = budget_remaining >= min_api_cost or budget_remaining == float("inf")
            return score >= threshold and can_afford

        return score >= threshold

    def _escalation_threshold(self, persona: str) -> float:
        """Get the effective escalation threshold for a persona.

        Lookup order:
        1. Config-level ``escalation.trigger_threshold`` (applies to all personas).
        2. Exact persona match in ``_DEFAULT_THRESHOLDS`` (e.g. "sapper").
        3. Base-role match after stripping a numeric suffix (e.g. "sapper_1" → "sapper").
        4. Hard-coded fallback of 0.70.
        """
        # Config-level override applies to all personas equally when set
        if self._config_threshold is not None:
            return self._config_threshold

        strategy_thresholds = _DEFAULT_THRESHOLDS.get(self._strategy, {})

        # Exact match first (handles standard personas and any future explicit entries)
        if persona in strategy_thresholds:
            return strategy_thresholds[persona]

        # Role-based fallback: "sapper_1" → "sapper", "worker_3" → "worker"
        base = _base_role(persona)
        if base != persona and base in strategy_thresholds:
            return strategy_thresholds[base]

        return 0.70

    def _local_decision(self, persona: str, rationale: str) -> RoutingDecision:
        """Build a RoutingDecision for local routing.

        Looks up the model by exact persona name, then by base role (e.g.
        "sapper_1" falls back to the "sapper" model entry).
        """
        model = self._local_by_role.get(persona) or self._local_by_role.get(_base_role(persona))
        if model:
            model_id = model.id
            cost = model.cost_per_1k_tokens
        else:
            # Fallback: return the first local model or a placeholder
            if self._local_models:
                model_id = self._local_models[0].id
                cost = 0.0
            else:
                model_id = "local-model-not-configured"
                cost = 0.0

        return RoutingDecision(
            provider="local",
            model_id=model_id,
            persona=persona,
            rationale=rationale,
            estimated_cost=cost,
        )

    def _api_decision(
        self,
        persona: str,
        complexity: ComplexityAssessment,
        threshold: float,
    ) -> Optional[RoutingDecision]:
        """Build a RoutingDecision for API routing.

        Looks up the model by exact persona name, then by base role (e.g.
        "sapper_1" falls back to the "sapper" API model entry).
        Returns None if no API model is configured for this persona role.
        """
        model = self._api_by_role.get(persona) or self._api_by_role.get(_base_role(persona))
        if model is None:
            # Try any API model as generic fallback
            if self._api_models:
                model = self._api_models[0]
            else:
                return None

        return RoutingDecision(
            provider="api",
            model_id=model.id,
            persona=persona,
            rationale=(
                f"complexity {complexity.score:.2f} ({complexity.level}) "
                f"exceeds threshold {threshold:.2f} for strategy '{self._strategy}'; "
                f"escalating to API model '{model.id}'"
            ),
            estimated_cost=model.cost_per_1k_tokens,
        )

    def _min_api_cost(self) -> float:
        """Minimum per-1K-token cost across all configured API models."""
        if not self._api_models:
            return 0.0
        costs = [m.cost_per_1k_tokens for m in self._api_models if m.cost_per_1k_tokens > 0]
        return min(costs) if costs else 0.0

    # ------------------------------------------------------------------
    # Config loading
    # ------------------------------------------------------------------

    def _load_config(self, config_path: Optional[Path]) -> dict:
        """Load router.yaml from path or auto-detected project root.

        Delegates to config_loader.load_router_yaml when available so that
        all YAML I/O is centralised.
        """
        if _load_router_yaml_from_cl is not None:
            return _load_router_yaml_from_cl(config_path)

        # Fallback path (import unavailable)
        import yaml  # noqa: PLC0415

        if config_path is not None:
            path = config_path
        else:
            root = _find_project_root(Path(__file__).parent)
            if root is None:
                root = _find_project_root(Path.cwd())
            if root is None:
                logger.warning(
                    "HybridRouter: could not find config/router.yaml; "
                    "using empty config (all-local routing)"
                )
                return {}
            path = root / "config" / "router.yaml"

        try:
            with open(path) as f:
                data = yaml.safe_load(f) or {}
            logger.info("HybridRouter: loaded config from %s", path)
            return data
        except (OSError, yaml.YAMLError) as exc:
            logger.warning(
                "HybridRouter: failed to load %s (%s); using empty config",
                path, exc,
            )
            return {}

    @staticmethod
    def _parse_models(raw_list: list) -> list[ModelEntry]:
        """Parse a list of model dicts from YAML into ModelEntry objects.

        Supports two cost field styles:
        - ``cost_per_1k_tokens``: single blended rate (legacy).
        - ``cost_per_1k_input`` + ``cost_per_1k_output``: separate I/O rates
          (current router.yaml schema); averaged to produce cost_per_1k_tokens.
        """
        entries: list[ModelEntry] = []
        for item in raw_list or []:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id", "")
            if not model_id:
                continue
            # Skip explicitly disabled models (enabled: false in YAML)
            if item.get("enabled") is False:
                continue
            roles_raw = item.get("roles", [])
            roles = [r.lower() for r in roles_raw] if isinstance(roles_raw, list) else []

            # Resolve cost — prefer separate I/O fields over blended field
            if "cost_per_1k_input" in item or "cost_per_1k_output" in item:
                input_cost = float(item.get("cost_per_1k_input", 0.0))
                output_cost = float(item.get("cost_per_1k_output", 0.0))
                # Average input and output (assume ~50/50 token split)
                blended = (input_cost + output_cost) / 2.0
            else:
                blended = float(item.get("cost_per_1k_tokens", 0.0))

            entries.append(
                ModelEntry(
                    id=model_id,
                    roles=roles,
                    cost_per_1k_tokens=blended,
                    max_context=int(item.get("max_context", 4096)),
                )
            )
        return entries
