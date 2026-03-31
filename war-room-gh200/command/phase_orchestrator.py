"""Phase Orchestrator — queues phases, assigns formations, tracks completion.

The Command model decomposes a spec into phases via spec_parser.
This orchestrator executes each phase sequentially through project_runner,
manages progressive trust (A0-A4), and handles budget control.

Usage:
    from command.phase_orchestrator import PhaseOrchestrator
    from command.spec_parser import ProjectSpec

    orch = PhaseOrchestrator(spec, vllm_host="localhost")
    result = await orch.run()  # Executes all phases sequentially
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


class TrustLevel:
    """Progressive autonomy levels for the Command layer.

    A0: Manual — human must approve every phase before execution
    A1: Guided — auto-proceed on PASS, pause on FAIL
    A2: Supervised — auto-proceed, human reviews at end
    A3: Trusted — full auto, alerts on anomalies only
    A4: Autonomous — full auto, no alerts (kill switches still active)
    """
    A0 = 0  # Manual
    A1 = 1  # Guided
    A2 = 2  # Supervised
    A3 = 3  # Trusted
    A4 = 4  # Autonomous

    NAMES = {0: "Manual", 1: "Guided", 2: "Supervised", 3: "Trusted", 4: "Autonomous"}

    @staticmethod
    def name(level: int) -> str:
        return TrustLevel.NAMES.get(level, f"Unknown({level})")


@dataclass
class BudgetState:
    """Tracks resource consumption across all phases."""
    max_cost_usd: float = 1.00
    max_runtime_minutes: float = 120.0
    max_total_rounds: int = 100

    cost_usd: float = 0.0
    runtime_minutes: float = 0.0
    total_rounds: int = 0
    start_time: float = field(default_factory=time.time)

    def update(self, cost: float = 0.0, rounds: int = 0):
        self.cost_usd += cost
        self.total_rounds += rounds
        self.runtime_minutes = (time.time() - self.start_time) / 60.0

    def is_exceeded(self) -> tuple[bool, str]:
        if self.cost_usd >= self.max_cost_usd:
            return True, f"Cost ${self.cost_usd:.2f} >= ${self.max_cost_usd:.2f}"
        if self.runtime_minutes >= self.max_runtime_minutes:
            return True, f"Runtime {self.runtime_minutes:.0f}m >= {self.max_runtime_minutes:.0f}m"
        if self.total_rounds >= self.max_total_rounds:
            return True, f"Rounds {self.total_rounds} >= {self.max_total_rounds}"
        return False, ""

    def summary(self) -> dict:
        return {
            "cost_usd": round(self.cost_usd, 4),
            "runtime_minutes": round(self.runtime_minutes, 1),
            "total_rounds": self.total_rounds,
            "budget_remaining_usd": round(self.max_cost_usd - self.cost_usd, 4),
        }


@dataclass
class PhaseResult:
    """Result of a single phase execution."""
    phase_number: int
    phase_name: str
    status: str  # completed, failed, skipped, budget_exceeded, trust_denied
    tasks_passed: int = 0
    tasks_failed: int = 0
    total_rounds: int = 0
    total_ms: float = 0.0
    project_result: Any = None  # ProjectResult from project_runner


@dataclass
class OrchestratorResult:
    """Result of the full orchestration run."""
    mission: str
    language: str
    phase_results: list[PhaseResult] = field(default_factory=list)
    total_ms: float = 0.0
    trust_level: int = 0
    budget: dict = field(default_factory=dict)

    @property
    def success(self) -> bool:
        return all(pr.status == "completed" for pr in self.phase_results)

    @property
    def phases_completed(self) -> int:
        return sum(1 for pr in self.phase_results if pr.status == "completed")


class PhaseOrchestrator:
    """Orchestrates multi-phase project execution.

    Executes each phase through project_runner.run_project(), manages
    trust levels, budget, and cross-phase context.
    """

    def __init__(
        self,
        spec,  # ProjectSpec from spec_parser
        vllm_host: str = "localhost",
        trust_level: int = TrustLevel.A0,
        budget: BudgetState | None = None,
        approval_callback=None,
    ):
        self.spec = spec
        self.vllm_host = vllm_host
        self.trust_level = trust_level
        self.budget = budget or BudgetState()
        self._approval_callback = approval_callback  # async fn(phase) -> bool
        self._consecutive_passes = 0
        self._consecutive_fails = 0

    async def run(self) -> OrchestratorResult:
        """Execute all phases sequentially."""
        t0 = time.perf_counter()
        phase_results: list[PhaseResult] = []

        print("=" * 70)
        print(f"  COMMAND LAYER: PHASE ORCHESTRATION")
        print("=" * 70)
        print(f"  Mission: {self.spec.mission}")
        print(f"  Language: {self.spec.language}")
        print(f"  Phases: {len(self.spec.phases)}")
        print(f"  Total tasks: {self.spec.total_tasks}")
        print(f"  Trust: A{self.trust_level} ({TrustLevel.name(self.trust_level)})")
        print()

        for phase in self.spec.phases:
            # Budget check
            exceeded, reason = self.budget.is_exceeded()
            if exceeded:
                print(f"  BUDGET EXCEEDED: {reason} — skipping remaining phases")
                pr = PhaseResult(
                    phase_number=phase.number, phase_name=phase.name,
                    status="budget_exceeded",
                )
                phase_results.append(pr)
                phase.status = "skipped"
                continue

            # Trust gate
            if self.trust_level <= TrustLevel.A0:
                # A0: require explicit approval for each phase
                approved = await self._request_approval(phase)
                if not approved:
                    pr = PhaseResult(
                        phase_number=phase.number, phase_name=phase.name,
                        status="trust_denied",
                    )
                    phase_results.append(pr)
                    phase.status = "skipped"
                    print(f"  Phase {phase.number} skipped (approval denied at A0)")
                    continue

            print(f"\n{'='*60}")
            print(f"  PHASE {phase.number}: {phase.name}")
            print(f"  Formation: {phase.formation}")
            print(f"  Tasks: {phase.task_count}")
            print(f"{'='*60}\n")

            phase.status = "in_progress"

            # Build the goal string for project_runner
            task_list = "\n".join(f"  {i+1}. {t}" for i, t in enumerate(phase.tasks))
            phase_goal = (
                f"{self.spec.mission}\n\n"
                f"PHASE {phase.number}: {phase.name}\n"
                f"{phase.description}\n\n"
                f"Tasks:\n{task_list}"
            )

            # Set formation environment
            os.environ["HEKATON_FORMATION"] = phase.formation

            try:
                # Import here to avoid circular dependency
                from project_runner import run_project

                project_result = await run_project(
                    goal=phase_goal,
                    vllm_host=self.vllm_host,
                    language=self.spec.language,
                    project_id=f"cmd-{self.spec.language}-phase{phase.number}",
                )

                phase.pass_count = project_result.tasks_passed
                phase.fail_count = project_result.tasks_failed
                total_rounds = sum(tr.rounds for tr in project_result.task_results)

                if project_result.success:
                    phase.status = "completed"
                    self._consecutive_passes += 1
                    self._consecutive_fails = 0
                else:
                    phase.status = "failed"
                    self._consecutive_passes = 0
                    self._consecutive_fails += 1

                self.budget.update(rounds=total_rounds)

                pr = PhaseResult(
                    phase_number=phase.number,
                    phase_name=phase.name,
                    status=phase.status,
                    tasks_passed=project_result.tasks_passed,
                    tasks_failed=project_result.tasks_failed,
                    total_rounds=total_rounds,
                    total_ms=project_result.total_ms,
                    project_result=project_result,
                )
                phase_results.append(pr)

                # Trust escalation: promote after 3 consecutive PASS phases
                if self._consecutive_passes >= 3 and self.trust_level < TrustLevel.A2:
                    old_level = self.trust_level
                    self.trust_level = min(self.trust_level + 1, TrustLevel.A2)
                    if self.trust_level != old_level:
                        print(f"  Trust escalated: A{old_level} -> A{self.trust_level} "
                              f"({TrustLevel.name(self.trust_level)})")

                # A1: pause on FAIL
                if self.trust_level == TrustLevel.A1 and phase.status == "failed":
                    print(f"  Phase {phase.number} FAILED at A1 — pausing for review")
                    approved = await self._request_approval(phase)
                    if not approved:
                        print(f"  Orchestration halted by human at phase {phase.number}")
                        break

            except Exception as exc:
                logger.error("Phase %d execution error: %s", phase.number, exc)
                phase.status = "failed"
                pr = PhaseResult(
                    phase_number=phase.number, phase_name=phase.name,
                    status="failed",
                )
                phase_results.append(pr)
                self._consecutive_fails += 1

                # Stop on 2 consecutive failures
                if self._consecutive_fails >= 2:
                    print(f"  2 consecutive failures — halting orchestration")
                    break

        total_ms = (time.perf_counter() - t0) * 1000

        result = OrchestratorResult(
            mission=self.spec.mission,
            language=self.spec.language,
            phase_results=phase_results,
            total_ms=total_ms,
            trust_level=self.trust_level,
            budget=self.budget.summary(),
        )

        # Print summary
        print()
        print("=" * 70)
        print(f"  ORCHESTRATION COMPLETE")
        print("=" * 70)
        print(f"  Phases: {result.phases_completed}/{len(self.spec.phases)} completed")
        print(f"  Trust: A{self.trust_level} ({TrustLevel.name(self.trust_level)})")
        print(f"  Budget: {json.dumps(result.budget)}")
        print(f"  Time: {total_ms/1000:.1f}s")
        print(f"  Result: {'SUCCESS' if result.success else 'PARTIAL'}")
        print("=" * 70)

        return result

    async def _request_approval(self, phase) -> bool:
        """Request human approval for a phase.

        In A0 mode, this blocks until approval is granted.
        The approval_callback can be wired to stdin, ZMQ, or an API.
        """
        if self._approval_callback:
            return await self._approval_callback(phase)

        # Default: auto-approve (for testing). In production, this would
        # block on human input via stdin or an approval API.
        logger.info("Phase %d auto-approved (no approval_callback set)", phase.number)
        return True

    def save_state(self, path: str):
        """Save orchestration state for cross-session continuity."""
        state = {
            "spec": self.spec.to_dict(),
            "trust_level": self.trust_level,
            "budget": self.budget.summary(),
            "consecutive_passes": self._consecutive_passes,
            "consecutive_fails": self._consecutive_fails,
        }
        Path(path).write_text(json.dumps(state, indent=2, default=str))

    @classmethod
    def load_state(cls, path: str, vllm_host: str = "localhost") -> "PhaseOrchestrator":
        """Load orchestration state from a previous session."""
        from command.spec_parser import ProjectSpec
        data = json.loads(Path(path).read_text())
        spec = ProjectSpec.from_dict(data["spec"])
        budget = BudgetState()  # Reset budget for new session
        orch = cls(spec=spec, vllm_host=vllm_host, trust_level=data.get("trust_level", 0), budget=budget)
        orch._consecutive_passes = data.get("consecutive_passes", 0)
        orch._consecutive_fails = data.get("consecutive_fails", 0)
        return orch
