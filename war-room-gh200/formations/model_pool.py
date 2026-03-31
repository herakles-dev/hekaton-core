"""Dynamic model pool router — routes roles to best available model.

Instead of static persona→port mapping, maintains a pool of available models
and routes each generate() call to the best available model based on:
1. Role affinity (code gen prefers Coder models, reasoning prefers R1)
2. Model capability (bigger is better for complex tasks)
3. Availability (if a model is busy, use the next best)

This maximizes GPU utilization by keeping ALL models active during every phase,
not just the phase-specific models.

Usage:
    pool = ModelPool(models={
        8001: ModelInfo(name="sapper", size=32, family="coder"),
        8010: ModelInfo(name="sapper_2", size=14, family="coder"),
        ...
    })
    port, model_name = pool.route("reviewer", prefer="reasoning")
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class ModelInfo:
    """Metadata about a model in the pool."""
    name: str              # served-model-name (for vLLM API)
    port: int              # vLLM port
    size_b: int            # Model size in billions (32, 14, 7, 3)
    family: str            # "coder", "r1", "phi", "general"
    ctx: int = 8192        # Max context length
    busy_until: float = 0  # Timestamp when current request expected to complete
    total_calls: int = 0   # Lifetime call counter


# Role → preferred model family mapping
_ROLE_AFFINITY: dict[str, list[str]] = {
    # Code generation roles strongly prefer Coder models
    "sapper": ["coder"],
    "sapper_2": ["coder"],
    "builder": ["coder"],
    # Reasoning/review roles prefer R1 (chain-of-thought)
    "auditor": ["r1", "phi"],
    "auditor_2": ["r1", "phi"],
    "reviewer": ["r1", "phi"],
    # Planning prefers Phi-4 (strong reasoning)
    "architect": ["phi", "r1"],
    "planner": ["phi", "r1"],
    "command": ["phi", "general"],
    # Support roles can use anything
    "researcher": ["coder", "general", "r1", "phi"],
    "worker": ["general", "coder", "r1", "phi"],
    "reasoner": ["r1", "phi", "general", "coder"],
    "executor": ["general", "coder", "r1", "phi"],
}


class ModelPool:
    """Dynamic model pool that routes roles to best available model.

    Thread-safe for asyncio (single event loop, no true concurrency).
    """

    def __init__(self, models: Optional[dict[int, ModelInfo]] = None):
        self._models: dict[int, ModelInfo] = models or {}
        self._lock = asyncio.Lock()

    @classmethod
    def from_persona_ports(
        cls,
        persona_ports: dict[str, int],
        port_model_names: dict[int, str],
        model_sizes: Optional[dict[str, int]] = None,
    ) -> "ModelPool":
        """Build pool from existing VLLMBackend port mappings."""
        models = {}
        _sizes = model_sizes or {}

        # Infer family from model name
        def _infer_family(name: str) -> str:
            lower = name.lower()
            if "coder" in lower or "qwen2.5-coder" in lower:
                return "coder"
            if "r1" in lower or "deepseek" in lower:
                return "r1"
            if "phi" in lower:
                return "phi"
            return "general"

        for persona, port in persona_ports.items():
            model_name = port_model_names.get(port, persona)
            size = _sizes.get(persona, _guess_size(persona))
            models[port] = ModelInfo(
                name=model_name,
                port=port,
                size_b=size,
                family=_infer_family(model_name),
            )
        return cls(models=models)

    def route(self, role: str, min_size: int = 0) -> tuple[int, str]:
        """Pick the best available model for a role.

        Returns (port, model_name). Prefers:
        1. Family affinity match
        2. Largest model (better quality)
        3. Least busy (lowest busy_until)

        Args:
            role: The role being served (sapper, auditor, reviewer, etc.)
            min_size: Minimum model size in billions (0 = any)
        """
        now = time.monotonic()
        affinities = _ROLE_AFFINITY.get(role, [])
        candidates = [
            m for m in self._models.values()
            if m.size_b >= min_size
        ]
        if not candidates:
            raise ValueError(f"No models in pool (need min_size={min_size}B for role={role})")

        def _score(m: ModelInfo) -> tuple[int, int, int, float]:
            # Priority 1: family affinity (lower index = better match)
            try:
                affinity_score = affinities.index(m.family)
            except ValueError:
                affinity_score = len(affinities)  # No affinity = worst
            # Priority 2: availability (idle=0, busy=1 — idle beats busy within same affinity)
            is_busy = 1 if m.busy_until > now else 0
            # Priority 3: model size (bigger = better, negate for sort)
            size_score = -m.size_b
            # Priority 4: exact busy duration (shorter remaining = better)
            busy_duration = max(0, m.busy_until - now)
            return (affinity_score, is_busy, size_score, busy_duration)

        best = min(candidates, key=_score)
        best.total_calls += 1
        logger.debug(
            "Pool route: role=%s → port=%d (%s %dB, family=%s)",
            role, best.port, best.name, best.size_b, best.family,
        )
        return best.port, best.name

    def mark_busy(self, port: int, estimated_duration: float = 5.0):
        """Mark a model as busy for an estimated duration."""
        if port in self._models:
            self._models[port].busy_until = time.monotonic() + estimated_duration

    def mark_free(self, port: int):
        """Mark a model as available."""
        if port in self._models:
            self._models[port].busy_until = 0

    def all_ports(self) -> list[int]:
        """Return all ports in the pool."""
        return list(self._models.keys())

    def stats(self) -> dict:
        """Return pool utilization stats."""
        now = time.monotonic()
        busy = sum(1 for m in self._models.values() if m.busy_until > now)
        return {
            "total_models": len(self._models),
            "busy": busy,
            "idle": len(self._models) - busy,
            "total_calls": sum(m.total_calls for m in self._models.values()),
            "models": {
                m.name: {"port": m.port, "size": m.size_b, "calls": m.total_calls,
                         "busy": m.busy_until > now}
                for m in self._models.values()
            },
        }

    def __len__(self) -> int:
        return len(self._models)


def _guess_size(persona: str) -> int:
    """Guess model size from persona name."""
    lower = persona.lower()
    if "32b" in lower or "32" in lower:
        return 32
    if "14b" in lower or "14" in lower:
        return 14
    if "7b" in lower or "7" in lower:
        return 7
    if "3b" in lower or "3" in lower or "4b" in lower:
        return 3
    # Default based on common persona names
    if "architect" in lower:
        return 14
    if "sapper" in lower and "2" not in lower:
        return 32
    if "sapper" in lower:
        return 14
    if "auditor" in lower:
        return 7
    if "command" in lower:
        return 7
    return 7
