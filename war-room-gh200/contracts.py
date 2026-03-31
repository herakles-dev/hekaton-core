"""Shared contracts for the Hekaton debate system.

Defines the DebateOutcome protocol and Pydantic validation models
for inter-agent message handoffs.

Both legacy (Sitrep) and formation (FormationResult) debate results
satisfy the DebateOutcome protocol.  Pydantic models validate
handoff payloads at agent boundaries — failures are LOG-ONLY and
never block the debate.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DebateOutcome protocol — satisfied by Sitrep AND FormationResult
# ---------------------------------------------------------------------------


@runtime_checkable
class DebateOutcome(Protocol):
    """Common interface for all debate result types (Sitrep, FormationResult).

    Both the legacy ``Sitrep`` dataclass and the formation
    ``FormationResult`` dataclass expose these attributes so that
    callers can use either interchangeably.
    """

    task: str
    mission_id: str
    final_verdict: str   # "PASS", "FAIL", or a timeout/error sentinel
    final_score: float
    rounds_taken: int
    total_ms: float
    approved_artifact: str

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary for storage/transport."""
        ...


# ---------------------------------------------------------------------------
# Pydantic validation models (optional dependency)
# ---------------------------------------------------------------------------

try:
    from pydantic import BaseModel, Field, field_validator

    class ArchitectDecomposition(BaseModel):
        """Validates Architect's project decomposition output.

        At minimum a ``tasks`` list with at least one entry is required.
        Each task entry is a dict (or string) describing a unit of work.
        Unknown fields are preserved — downstream code may use them.
        """

        tasks: List[Any] = Field(..., min_length=1)

        model_config = {"extra": "allow"}

    class SapperSubmission(BaseModel):
        """Validates Sapper's code submission output.

        ``files`` maps filename → file content (str).  At least one
        file must be present.  Unknown fields are preserved.
        """

        files: Dict[str, str] = Field(..., min_length=1)

        model_config = {"extra": "allow"}

    class AuditorVerdict(BaseModel):
        """Validates Auditor's verification verdict.

        ``verdict`` must be "PASS" or "FAIL".
        ``score`` must be in [0.0, 1.0].
        ``reasoning`` is optional human-readable justification.
        """

        verdict: str = Field(..., pattern=r"^(PASS|FAIL)$")
        score: float = Field(..., ge=0.0, le=1.0)
        reasoning: str = Field(default="")

        model_config = {"extra": "allow"}

        @field_validator("verdict")
        @classmethod
        def verdict_uppercase(cls, v: str) -> str:
            return v.upper()

    _PYDANTIC_AVAILABLE = True

except ImportError:  # pragma: no cover
    # Pydantic is optional — validation becomes a no-op when absent.
    ArchitectDecomposition = None  # type: ignore[assignment,misc]
    SapperSubmission = None  # type: ignore[assignment,misc]
    AuditorVerdict = None  # type: ignore[assignment,misc]
    _PYDANTIC_AVAILABLE = False


# ---------------------------------------------------------------------------
# Log-only validation helper
# ---------------------------------------------------------------------------


def validate_handoff(
    data: Dict[str, Any],
    model_class: Any,
    context: str = "",
) -> Optional[Any]:
    """Validate a handoff payload against a Pydantic model.

    This is **log-only** — a validation failure logs a WARNING but
    returns ``None`` instead of raising.  The debate is never blocked
    by a contract violation.

    Args:
        data: The payload dict to validate.
        model_class: A Pydantic ``BaseModel`` subclass (one of
            ``ArchitectDecomposition``, ``SapperSubmission``,
            ``AuditorVerdict``).
        context: Free-form label included in the warning message so
            log lines are easy to grep (e.g. ``"sapper round=2"``).

    Returns:
        The validated model instance on success, ``None`` on failure.
    """
    if model_class is None:
        # Pydantic not installed — silently skip
        return None

    try:
        return model_class(**data)
    except Exception as exc:
        logger.warning(
            "Handoff validation failed [%s]: %s",
            context or "unknown",
            exc,
        )
        return None
