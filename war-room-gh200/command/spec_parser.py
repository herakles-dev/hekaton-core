"""Spec Parser — extracts structured phases from natural language project specs.

The Command model generates a structured decomposition. This module parses that
output into a PhaseList that the orchestrator can execute.

Expected Command model output format:
    MISSION: Build a Flask REST API with auth
    LANGUAGE: python

    PHASE 1: Core API scaffold
    DESCRIPTION: Create Flask app, health endpoint, project structure
    FORMATION: precision-strike
    TASKS:
    1. Create Flask app factory with health endpoint
    2. Set up project directory structure
    3. Add requirements.txt and Dockerfile

    PHASE 2: Authentication
    DESCRIPTION: Add JWT auth with login/register endpoints
    FORMATION: precision-strike
    TASKS:
    1. Implement user model with password hashing
    2. Create login and register endpoints
    3. Add JWT middleware for protected routes

    PHASE 3: CRUD endpoints
    ...
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass
class Phase:
    """A single phase of a multi-phase project."""
    number: int
    name: str
    description: str = ""
    formation: str = "precision-strike"
    tasks: list[str] = field(default_factory=list)
    status: str = "pending"  # pending, in_progress, completed, failed, skipped
    pass_count: int = 0
    fail_count: int = 0

    @property
    def task_count(self) -> int:
        return len(self.tasks)


@dataclass
class ProjectSpec:
    """Parsed project specification from Command model output."""
    mission: str
    language: str = "python"
    phases: list[Phase] = field(default_factory=list)
    raw_output: str = ""

    @property
    def total_tasks(self) -> int:
        return sum(p.task_count for p in self.phases)

    @property
    def completed_phases(self) -> int:
        return sum(1 for p in self.phases if p.status == "completed")

    def next_phase(self) -> Phase | None:
        """Get the next pending phase."""
        for p in self.phases:
            if p.status == "pending":
                return p
        return None

    def to_dict(self) -> dict:
        return {
            "mission": self.mission,
            "language": self.language,
            "phases": [
                {
                    "number": p.number, "name": p.name, "description": p.description,
                    "formation": p.formation, "tasks": p.tasks, "status": p.status,
                    "pass_count": p.pass_count, "fail_count": p.fail_count,
                }
                for p in self.phases
            ],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ProjectSpec":
        phases = [Phase(**p) for p in d.get("phases", [])]
        return cls(mission=d["mission"], language=d.get("language", "python"), phases=phases)


def parse_command_output(text: str) -> ProjectSpec:
    """Parse Command model's structured output into a ProjectSpec.

    Handles variations in formatting — the parser is intentionally lenient.
    """
    spec = ProjectSpec(mission="", raw_output=text)

    # Extract MISSION line
    m = re.search(r'MISSION:\s*(.+)', text, re.IGNORECASE)
    if m:
        spec.mission = m.group(1).strip()

    # Extract LANGUAGE line
    m = re.search(r'LANGUAGE:\s*(\w+)', text, re.IGNORECASE)
    if m:
        spec.language = m.group(1).strip().lower()

    # Split into phase blocks
    phase_pattern = re.compile(
        r'PHASE\s+(\d+):\s*(.+?)(?=\nPHASE\s+\d+:|\Z)',
        re.DOTALL | re.IGNORECASE,
    )

    for match in phase_pattern.finditer(text):
        phase_num = int(match.group(1))
        phase_block = match.group(2).strip()

        # Extract phase name (first line)
        lines = phase_block.splitlines()
        phase_name = lines[0].strip() if lines else f"Phase {phase_num}"

        # Extract DESCRIPTION
        desc = ""
        desc_m = re.search(r'DESCRIPTION:\s*(.+)', phase_block, re.IGNORECASE)
        if desc_m:
            desc = desc_m.group(1).strip()

        # Extract FORMATION
        formation = "precision-strike"
        form_m = re.search(r'FORMATION:\s*(.+)', phase_block, re.IGNORECASE)
        if form_m:
            formation = form_m.group(1).strip().lower()

        # Extract TASKS (numbered list)
        tasks = []
        task_pattern = re.compile(r'^\s*\d+\.\s+(.+)', re.MULTILINE)
        for task_m in task_pattern.finditer(phase_block):
            task_text = task_m.group(1).strip()
            if task_text and len(task_text) > 5:  # Skip tiny fragments
                tasks.append(task_text)

        phase = Phase(
            number=phase_num,
            name=phase_name,
            description=desc,
            formation=formation,
            tasks=tasks,
        )
        spec.phases.append(phase)

    # Sort phases by number
    spec.phases.sort(key=lambda p: p.number)

    if not spec.phases:
        logger.warning("spec_parser: no phases found in Command output (len=%d)", len(text))

    return spec


def build_command_prompt(goal: str, language: str = "python") -> str:
    """Build the prompt sent to the Command model for spec decomposition."""
    return f"""You are the Command layer of an autonomous coding system.

Decompose this project goal into ordered phases. Each phase should be independently buildable and testable. Earlier phases create foundation that later phases build on.

PROJECT GOAL: {goal}
LANGUAGE: {language}

Respond in this EXACT format:

MISSION: <one-line project summary>
LANGUAGE: {language}

PHASE 1: <phase name>
DESCRIPTION: <what this phase accomplishes>
FORMATION: precision-strike
TASKS:
1. <specific task>
2. <specific task>
3. <specific task>

PHASE 2: <phase name>
DESCRIPTION: <what this phase accomplishes>
FORMATION: precision-strike
TASKS:
1. <specific task>
2. <specific task>

(Continue for 2-5 phases. Each phase should have 2-4 tasks.)

Rules:
- Phase 1 MUST create the project skeleton (directory structure, entry point, basic tests)
- Each phase builds on the previous (don't reference files that don't exist yet)
- Include test tasks in EVERY phase
- Total tasks across all phases: 6-15 (not more)
- Formation options: precision-strike (3 models, fast), swarm-debate (12 models, thorough)
"""
