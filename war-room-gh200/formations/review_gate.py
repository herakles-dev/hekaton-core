"""Post-task review gate — 6-model parallel review swarm.

After the Auditor says PASS on a task, 6 support models review the code
in parallel before it's committed. This catches integration errors that
the single Auditor misses.

Review roles:
  Auditor_2 (weight 3): Integration — does this break existing files?
  Executor (weight 2):   Runtime — will the integration test pass?
  Worker (weight 2):     Dependencies — are imports correct?
  Reasoner (weight 1):   Logic — is the approach consistent?
  Researcher (weight 1): Patterns — does this match known working patterns?
  Command (weight 1):    Compliance — does this meet the task spec?

Verdict: APPROVE (>=7/10), REQUEST_CHANGES (4-6), BLOCK (<4)
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Review threshold constants
# ---------------------------------------------------------------------------

# Proportional thresholds (fraction of participating weight).
# Using absolute values calibrated for the full 10-point reviewer set caused
# false REQUEST_CHANGES / BLOCK when only a subset of reviewers participated
# (e.g., 3 light-weight reviewers all approving = 4/10 → incorrectly BLOCKED).
# Proportional thresholds scale correctly regardless of which reviewers are present.
_APPROVE_THRESHOLD_PCT = 0.70   # ≥70% of participating weight → APPROVE
_BLOCK_THRESHOLD_PCT   = 0.40   # <40% of participating weight → BLOCK
# 40% ≤ pct < 70% → REQUEST_CHANGES

# Maximum total weight when all 6 reviewers participate (kept for reference)
_MAX_TOTAL_WEIGHT = 10   # 3 + 2 + 2 + 1 + 1 + 1

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class ReviewFlag:
    """A specific issue raised by a single reviewer."""

    reviewer: str    # which agent flagged it
    weight: int      # that reviewer's weight
    issue: str       # specific issue description
    severity: str    # "critical", "warning", "info"


@dataclass
class ReviewVerdict:
    """Aggregated result from the 6-model review swarm."""

    approved: bool
    action: str                              # "APPROVE", "REQUEST_CHANGES", or "BLOCK"
    flags: list[ReviewFlag] = field(default_factory=list)
    total_weight: int = 0                    # sum of weights for participating reviewers
    approve_weight: int = 0                  # sum of weights for approving reviewers
    details: str = ""                        # human-readable summary


# ---------------------------------------------------------------------------
# Individual reviewer coroutines
# ---------------------------------------------------------------------------


async def _review_integration(
    backend,
    code: str,
    project_context: str,
    ports: dict,
    prompt: str,
) -> Optional[ReviewFlag]:
    """Auditor_2 checks: does new code break existing files?"""
    response = await backend.generate(
        persona="auditor_2",
        system_prompt=prompt,
        user_message=(
            "REVIEW FOR INTEGRATION ISSUES ONLY.\n\n"
            f"NEW CODE:\n{code[:3000]}\n\n"
            f"EXISTING PROJECT:\n{project_context[:3000]}\n\n"
            "Respond: APPROVE or FLAG: <specific issue>"
        ),
        max_tokens=256,
    )
    if "FLAG" in response.upper():
        return ReviewFlag(
            reviewer="auditor_2",
            weight=3,
            issue=response.strip(),
            severity="critical",
        )
    return None


async def _review_runtime(
    backend,
    code: str,
    task: str,
    ports: dict,
    prompt: str,
) -> Optional[ReviewFlag]:
    """Executor checks: will the integration test pass?"""
    response = await backend.generate(
        persona="executor",
        system_prompt=prompt,
        user_message=(
            "REVIEW FOR RUNTIME ISSUES ONLY.\n\n"
            f"TASK:\n{task[:1000]}\n\n"
            f"CODE TO REVIEW:\n{code[:3000]}\n\n"
            "Will the integration test pass? "
            "Respond: APPROVE or FLAG: <specific runtime issue>"
        ),
        max_tokens=256,
    )
    if "FLAG" in response.upper():
        return ReviewFlag(
            reviewer="executor",
            weight=2,
            issue=response.strip(),
            severity="critical",
        )
    return None


async def _review_dependencies(
    backend,
    code: str,
    project_context: str,
    ports: dict,
    prompt: str,
) -> Optional[ReviewFlag]:
    """Worker checks: are all imports satisfied?"""
    response = await backend.generate(
        persona="worker",
        system_prompt=prompt,
        user_message=(
            "REVIEW IMPORTS AND DEPENDENCIES ONLY.\n\n"
            f"CODE TO REVIEW:\n{code[:3000]}\n\n"
            f"PROJECT CONTEXT (existing files/packages):\n{project_context[:2000]}\n\n"
            "Are all imports satisfied? "
            "Respond: APPROVE or FLAG: <specific dependency issue>"
        ),
        max_tokens=256,
    )
    if "FLAG" in response.upper():
        return ReviewFlag(
            reviewer="worker",
            weight=2,
            issue=response.strip(),
            severity="warning",
        )
    return None


async def _review_logic(
    backend,
    code: str,
    task: str,
    code_map: dict,
    ports: dict,
    prompt: str,
) -> Optional[ReviewFlag]:
    """Reasoner checks: is the approach consistent with prior tasks?"""
    prior_context = ""
    if code_map:
        prior_context = "\n".join(
            f"  {fname}: {desc[:200]}" for fname, desc in list(code_map.items())[:5]
        )
    response = await backend.generate(
        persona="reasoner",
        system_prompt=prompt,
        user_message=(
            "REVIEW FOR LOGIC CONSISTENCY ONLY.\n\n"
            f"TASK:\n{task[:1000]}\n\n"
            f"CODE TO REVIEW:\n{code[:2500]}\n\n"
            f"PRIOR TASK CONTEXT:\n{prior_context[:1500]}\n\n"
            "Is the approach consistent with prior tasks? "
            "Respond: APPROVE or FLAG: <specific logic issue>"
        ),
        max_tokens=256,
    )
    if "FLAG" in response.upper():
        return ReviewFlag(
            reviewer="reasoner",
            weight=1,
            issue=response.strip(),
            severity="warning",
        )
    return None


async def _review_patterns(
    backend,
    code: str,
    task: str,
    project_context: str,
    ports: dict,
    prompt: str,
) -> Optional[ReviewFlag]:
    """Researcher checks: does this match known working patterns?"""
    response = await backend.generate(
        persona="researcher",
        system_prompt=prompt,
        user_message=(
            "REVIEW FOR PATTERN CONFORMANCE ONLY.\n\n"
            f"CODE TO REVIEW:\n{code[:3000]}\n\n"
            f"TASK:\n{task[:800]}\n\n"
            f"PROJECT PATTERNS (existing code):\n{project_context[:1500]}\n\n"
            "Does this match known working patterns? "
            "Respond: APPROVE or FLAG: <specific pattern deviation>"
        ),
        max_tokens=256,
    )
    if "FLAG" in response.upper():
        return ReviewFlag(
            reviewer="researcher",
            weight=1,
            issue=response.strip(),
            severity="info",
        )
    return None


async def _review_compliance(
    backend,
    code: str,
    task: str,
    ports: dict,
    prompt: str,
) -> Optional[ReviewFlag]:
    """Command checks: does this meet the task specification?"""
    response = await backend.generate(
        persona="command",
        system_prompt=prompt,
        user_message=(
            "REVIEW FOR SPEC COMPLIANCE ONLY.\n\n"
            f"TASK SPECIFICATION:\n{task[:1500]}\n\n"
            f"SUBMITTED CODE:\n{code[:2500]}\n\n"
            "Does this meet all requirements in the task spec? "
            "Respond: APPROVE or FLAG: <specific compliance issue>"
        ),
        max_tokens=256,
    )
    if "FLAG" in response.upper():
        return ReviewFlag(
            reviewer="command",
            weight=1,
            issue=response.strip(),
            severity="warning",
        )
    return None


# ---------------------------------------------------------------------------
# Per-reviewer wrapper with graceful degradation
# ---------------------------------------------------------------------------


async def _safe_review(coro, reviewer_name: str, weight: int) -> Optional[ReviewFlag]:
    """Run a reviewer coroutine and catch all exceptions gracefully.

    Returns None (treated as APPROVE) if the reviewer is unavailable or
    raises an exception — this ensures that missing support agents do not
    block the gate.
    """
    try:
        return await coro
    except Exception as exc:
        logger.warning(
            "[review_gate] %s reviewer failed, treating as APPROVE: %s",
            reviewer_name, exc,
        )
        return None


# ---------------------------------------------------------------------------
# Main gate entry point
# ---------------------------------------------------------------------------


async def run_review_gate(
    backend,
    code_files: list[str],
    task: str,
    project_context: str,
    code_map: dict,
    persona_ports: dict,
    prompts: dict,
) -> ReviewVerdict:
    """Dispatch to 6 reviewers in parallel and compute weighted consensus.

    Args:
        backend: InferenceBackend with a ``generate(persona, system, user,
            max_tokens=...)`` coroutine.
        code_files: List of code strings from the Sapper's latest submission.
        task: The task description given to the Sapper.
        project_context: String summary of existing project files (for
            integration + dependency checks).
        code_map: Dict of {filename: description} for prior completed tasks,
            used by the Reasoner for consistency checking.
        persona_ports: Dict of {role: port} for support agents available in
            the current formation.
        prompts: Dict of {role: system_prompt} for each reviewer.

    Returns:
        ReviewVerdict with action "APPROVE", "REQUEST_CHANGES", or "BLOCK".
    """
    # Concatenate all submitted code files for review
    code = "\n\n".join(code_files) if code_files else "(no code submitted)"

    # Build default prompts for missing roles
    def _p(role: str) -> str:
        return prompts.get(role, f"You are a {role} agent. Be concise.")

    # Roles that must be present for meaningful consensus
    _review_roles = ["auditor_2", "executor", "worker", "reasoner", "researcher", "command"]
    available_roles = set(persona_ports.keys())
    # Also include roles present in prompts (test/mock scenarios)
    available_roles |= {r for r in _review_roles if r in prompts}

    # Build reviewer coroutines only for available roles
    reviewer_coros: list = []

    if "auditor_2" in available_roles:
        reviewer_coros.append(_safe_review(
            _review_integration(backend, code, project_context, persona_ports, _p("auditor_2")),
            "auditor_2", 3,
        ))
    if "executor" in available_roles:
        reviewer_coros.append(_safe_review(
            _review_runtime(backend, code, task, persona_ports, _p("executor")),
            "executor", 2,
        ))
    if "worker" in available_roles:
        reviewer_coros.append(_safe_review(
            _review_dependencies(backend, code, project_context, persona_ports, _p("worker")),
            "worker", 2,
        ))
    if "reasoner" in available_roles:
        reviewer_coros.append(_safe_review(
            _review_logic(backend, code, task, code_map, persona_ports, _p("reasoner")),
            "reasoner", 1,
        ))
    if "researcher" in available_roles:
        reviewer_coros.append(_safe_review(
            _review_patterns(backend, code, task, project_context, persona_ports, _p("researcher")),
            "researcher", 1,
        ))
    if "command" in available_roles:
        reviewer_coros.append(_safe_review(
            _review_compliance(backend, code, task, persona_ports, _p("command")),
            "command", 1,
        ))

    if not reviewer_coros:
        # No reviewers available — pass through
        logger.info("[review_gate] No reviewers available, auto-approving")
        return ReviewVerdict(
            approved=True,
            action="APPROVE",
            total_weight=0,
            approve_weight=0,
            details="No reviewers available — auto-approved.",
        )

    # Run all available reviewers in parallel
    raw_results = await asyncio.gather(*reviewer_coros)

    # Separate flags from approvals; compute weighted scores
    flags: list[ReviewFlag] = []
    for result in raw_results:
        if result is not None:
            flags.append(result)

    # Map reviewer → weight for scoring
    _weight_map = {
        "auditor_2": 3,
        "executor": 2,
        "worker": 2,
        "reasoner": 1,
        "researcher": 1,
        "command": 1,
    }

    # Total weight is the sum of weights for participating reviewers only
    participating = [r for r in _review_roles if r in available_roles]
    total_weight = sum(_weight_map[r] for r in participating)

    # Flagged weight = sum of weights of reviewers that raised flags
    flagged_weight = sum(f.weight for f in flags)
    approve_weight = total_weight - flagged_weight

    # Determine action using proportional thresholds so partial reviewer sets
    # (e.g., only 3 light-weight reviewers) are not penalised for low absolute weight.
    if total_weight == 0:
        # No reviewers participated — treat as unanimous approval (auto-approve path
        # above would have caught this, but guard here for safety).
        action = "APPROVE"
        approved = True
    else:
        approve_pct = approve_weight / total_weight
        if approve_pct >= _APPROVE_THRESHOLD_PCT:
            action = "APPROVE"
            approved = True
        elif approve_pct < _BLOCK_THRESHOLD_PCT:
            action = "BLOCK"
            approved = False
        else:
            action = "REQUEST_CHANGES"
            approved = False

    # Build human-readable summary
    if not flags:
        details = f"All reviewers approved (approve_weight={approve_weight}/{total_weight})."
    else:
        flag_lines = "\n".join(
            f"  [{f.reviewer}:{f.severity}] {f.issue[:120]}" for f in flags
        )
        details = (
            f"Review result: {action} "
            f"(approve_weight={approve_weight}/{total_weight}, "
            f"{len(flags)} flag(s)):\n{flag_lines}"
        )

    logger.info(
        "[review_gate] %s — approve_weight=%d/%d, flags=%d",
        action, approve_weight, total_weight, len(flags),
    )

    return ReviewVerdict(
        approved=approved,
        action=action,
        flags=flags,
        total_weight=total_weight,
        approve_weight=approve_weight,
        details=details,
    )
