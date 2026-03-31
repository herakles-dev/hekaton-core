"""Unit tests for war-room-gh200/command/spec_parser.py.

Tests cover parse_command_output (the primary public API), the Phase and
ProjectSpec dataclasses, and build_command_prompt.  No external dependencies.

Test coverage:
    - test_parse_well_formed_spec: standard multi-phase output parsed correctly
    - test_parse_extracts_mission: MISSION line captured
    - test_parse_extracts_language: LANGUAGE line captured and lowercased
    - test_parse_default_language: missing LANGUAGE defaults to 'python'
    - test_parse_phases_sorted_by_number: phases sorted even if out-of-order
    - test_parse_tasks_extracted: numbered tasks captured correctly
    - test_parse_default_formation: missing FORMATION defaults to 'precision-strike'
    - test_parse_custom_formation: explicit FORMATION captured
    - test_parse_empty_spec: empty string yields empty ProjectSpec
    - test_parse_no_phases_logs_warning: no phases in output is handled gracefully
    - test_phase_task_count: task_count property is accurate
    - test_projectspec_total_tasks: sum across all phases
    - test_projectspec_completed_phases: counts only completed phases
    - test_projectspec_next_phase: returns first pending phase
    - test_projectspec_to_dict_round_trip: to_dict / from_dict round-trip
    - test_build_command_prompt_contains_goal: goal embedded in prompt
    - test_build_command_prompt_contains_language: language embedded in prompt
    - test_parse_tasks_min_length_filter: tasks shorter than 5 chars skipped
"""

from __future__ import annotations

import pytest

from command.spec_parser import (
    Phase,
    ProjectSpec,
    build_command_prompt,
    parse_command_output,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


WELL_FORMED_SPEC = """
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
FORMATION: swarm-debate
TASKS:
1. Implement user model with password hashing
2. Create login and register endpoints
3. Add JWT middleware for protected routes
"""


@pytest.fixture
def parsed_spec() -> ProjectSpec:
    return parse_command_output(WELL_FORMED_SPEC)


# ---------------------------------------------------------------------------
# parse_command_output — happy path
# ---------------------------------------------------------------------------


class TestParseCommandOutput:
    def test_parse_well_formed_spec(self, parsed_spec):
        assert parsed_spec.mission == "Build a Flask REST API with auth"
        assert len(parsed_spec.phases) == 2

    def test_parse_extracts_mission(self, parsed_spec):
        assert parsed_spec.mission == "Build a Flask REST API with auth"

    def test_parse_extracts_language(self, parsed_spec):
        assert parsed_spec.language == "python"

    def test_parse_language_lowercased(self):
        spec = parse_command_output("MISSION: Test\nLANGUAGE: PYTHON\n\nPHASE 1: Setup\nTASKS:\n1. Do something useful")
        assert spec.language == "python"

    def test_parse_default_language_when_missing(self):
        spec = parse_command_output("MISSION: Test\n\nPHASE 1: Setup\nTASKS:\n1. Do something useful here")
        assert spec.language == "python"

    def test_parse_phases_sorted_by_number(self):
        out_of_order = """
MISSION: Test
LANGUAGE: python

PHASE 2: Second
DESCRIPTION: second phase
TASKS:
1. Do something for second phase

PHASE 1: First
DESCRIPTION: first phase
TASKS:
1. Do something for first phase
"""
        spec = parse_command_output(out_of_order)
        assert spec.phases[0].number == 1
        assert spec.phases[1].number == 2

    def test_parse_tasks_extracted(self, parsed_spec):
        phase1 = parsed_spec.phases[0]
        assert len(phase1.tasks) == 3
        assert "Create Flask app factory with health endpoint" in phase1.tasks

    def test_parse_default_formation(self):
        text = "MISSION: X\nLANGUAGE: go\n\nPHASE 1: Setup\nTASKS:\n1. Initialize module structure"
        spec = parse_command_output(text)
        assert spec.phases[0].formation == "precision-strike"

    def test_parse_custom_formation(self, parsed_spec):
        phase2 = parsed_spec.phases[1]
        assert phase2.formation == "swarm-debate"

    def test_parse_phase_description_captured(self, parsed_spec):
        assert "Create Flask app" in parsed_spec.phases[0].description

    def test_parse_phase_initial_status_pending(self, parsed_spec):
        for phase in parsed_spec.phases:
            assert phase.status == "pending"


class TestParseEdgeCases:
    def test_parse_empty_string(self):
        spec = parse_command_output("")
        assert spec.mission == ""
        assert spec.phases == []

    def test_parse_no_phases_returns_spec_with_empty_phases(self):
        spec = parse_command_output("MISSION: Orphaned\nLANGUAGE: python\n")
        assert spec.phases == []
        assert spec.mission == "Orphaned"

    def test_parse_tasks_min_length_filter(self):
        # Tasks with <= 5 chars should be skipped
        text = "MISSION: X\n\nPHASE 1: Setup\nTASKS:\n1. Hi\n2. Initialize project scaffolding"
        spec = parse_command_output(text)
        tasks = spec.phases[0].tasks
        assert "Hi" not in tasks
        assert "Initialize project scaffolding" in tasks

    def test_parse_case_insensitive_keywords(self):
        text = "mission: Build CLI\nlanguage: go\n\nphase 1: Core\ntasks:\n1. Write main entrypoint"
        spec = parse_command_output(text)
        assert spec.mission == "Build CLI"
        assert spec.language == "go"

    def test_raw_output_preserved(self):
        spec = parse_command_output(WELL_FORMED_SPEC)
        assert spec.raw_output == WELL_FORMED_SPEC


# ---------------------------------------------------------------------------
# Phase dataclass
# ---------------------------------------------------------------------------


class TestPhase:
    def test_task_count_property(self):
        p = Phase(number=1, name="Setup", tasks=["Task one", "Task two"])
        assert p.task_count == 2

    def test_task_count_empty(self):
        p = Phase(number=1, name="Empty")
        assert p.task_count == 0

    def test_default_formation(self):
        p = Phase(number=1, name="Test")
        assert p.formation == "precision-strike"

    def test_default_status(self):
        p = Phase(number=1, name="Test")
        assert p.status == "pending"


# ---------------------------------------------------------------------------
# ProjectSpec dataclass
# ---------------------------------------------------------------------------


class TestProjectSpec:
    def _make_spec(self) -> ProjectSpec:
        phases = [
            Phase(number=1, name="Alpha", tasks=["t1", "t2"], status="completed"),
            Phase(number=2, name="Beta", tasks=["t3"], status="pending"),
            Phase(number=3, name="Gamma", tasks=["t4", "t5", "t6"], status="failed"),
        ]
        return ProjectSpec(mission="Test", language="python", phases=phases)

    def test_total_tasks(self):
        spec = self._make_spec()
        assert spec.total_tasks == 6

    def test_completed_phases_count(self):
        spec = self._make_spec()
        assert spec.completed_phases == 1

    def test_next_phase_returns_first_pending(self):
        spec = self._make_spec()
        nxt = spec.next_phase()
        assert nxt is not None
        assert nxt.name == "Beta"

    def test_next_phase_returns_none_when_all_done(self):
        spec = ProjectSpec(mission="Done", phases=[
            Phase(number=1, name="X", status="completed"),
        ])
        assert spec.next_phase() is None

    def test_to_dict_from_dict_round_trip(self):
        spec = self._make_spec()
        d = spec.to_dict()
        restored = ProjectSpec.from_dict(d)
        assert restored.mission == spec.mission
        assert restored.language == spec.language
        assert len(restored.phases) == 3
        assert restored.phases[0].name == "Alpha"

    def test_from_dict_default_language(self):
        d = {"mission": "Test", "phases": []}
        spec = ProjectSpec.from_dict(d)
        assert spec.language == "python"


# ---------------------------------------------------------------------------
# build_command_prompt
# ---------------------------------------------------------------------------


class TestBuildCommandPrompt:
    def test_contains_goal(self):
        prompt = build_command_prompt("Build a REST API")
        assert "Build a REST API" in prompt

    def test_contains_language(self):
        prompt = build_command_prompt("Build CLI tool", language="go")
        assert "go" in prompt

    def test_contains_phase_format_instructions(self):
        prompt = build_command_prompt("Some goal")
        assert "PHASE" in prompt
        assert "TASKS" in prompt

    def test_default_language_is_python(self):
        prompt = build_command_prompt("Task")
        assert "python" in prompt.lower()
