"""Unit tests for formation loading in config_loader.py."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import yaml

from config_loader import (
    FormationConfig,
    FormationDebateConfig,
    FormationPersonaSlot,
    EscalationConfig,
    PostDebateConfig,
    load_formation,
    list_formations,
    load_all_formations,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def formations_dir():
    return str(Path(__file__).parents[2] / "config" / "formations")


@pytest.fixture
def war_room_path(formations_dir):
    return str(Path(formations_dir) / "war-room.yaml")


@pytest.fixture
def parallel_review_path(formations_dir):
    return str(Path(formations_dir) / "parallel-review.yaml")


# ---------------------------------------------------------------------------
# list_formations
# ---------------------------------------------------------------------------


class TestListFormations:
    def test_lists_formations(self, formations_dir):
        results = list_formations(formations_dir)
        assert len(results) == 11
        names = [Path(p).stem for p in results]
        assert "war-room" in names
        assert "red-blue-team" in names
        assert "parallel-review" in names
        assert "pipeline" in names
        assert "precision-strike" in names
        assert "precision-swarm-tq" in names
        assert "swarm-debate" in names
        assert "the-hive" in names
        assert "heavy-hitter" in names
        assert "heavy-hitter-tq" in names

    def test_empty_dir(self, tmp_path):
        assert list_formations(str(tmp_path)) == []

    def test_nonexistent_dir(self, tmp_path):
        assert list_formations(str(tmp_path / "nonexistent")) == []


# ---------------------------------------------------------------------------
# load_formation — war-room
# ---------------------------------------------------------------------------


class TestLoadWarRoom:
    def test_basic_fields(self, war_room_path):
        fc = load_formation(war_room_path)
        assert fc.name == "war-room"
        assert fc.version == "1.0.0"
        assert "adversarial" in fc.description.lower()

    def test_topology_parsed(self, war_room_path):
        fc = load_formation(war_room_path)
        assert fc.topology is not None
        assert fc.topology.has_loops
        assert fc.topology.entry_point == "architect"
        assert set(fc.topology.node_names) == {"architect", "sapper", "auditor"}

    def test_persona_slots(self, war_room_path):
        fc = load_formation(war_room_path)
        assert len(fc.persona_slots) == 3
        assert fc.persona_slots["architect"].role == "planner"
        assert fc.persona_slots["architect"].position == "entry"
        assert "task_plan" in fc.persona_slots["architect"].produces

    def test_debate_config(self, war_room_path):
        fc = load_formation(war_room_path)
        assert fc.debate.max_rounds == 5
        assert fc.debate.round_timeout_s == 300
        assert fc.debate.pass_threshold == 0.75
        assert fc.debate.early_termination_enabled is True

    def test_escalation(self, war_room_path):
        fc = load_formation(war_room_path)
        assert fc.escalation.enabled is True
        assert fc.escalation.provider == "gemini"
        assert fc.escalation.threshold == 0.65

    def test_post_debate(self, war_room_path):
        fc = load_formation(war_room_path)
        assert fc.post_debate is not None
        assert fc.post_debate.task == "sitrep_compilation"

    def test_tags(self, war_room_path):
        fc = load_formation(war_room_path)
        assert "default" in fc.tags
        assert "adversarial" in fc.tags

    def test_validates_clean(self, war_room_path):
        fc = load_formation(war_room_path)
        assert fc.validate() == []


# ---------------------------------------------------------------------------
# load_formation — parallel-review
# ---------------------------------------------------------------------------


class TestLoadParallelReview:
    def test_five_personas(self, parallel_review_path):
        fc = load_formation(parallel_review_path)
        assert len(fc.persona_slots) == 5
        assert fc.min_personas == 5

    def test_fanout_topology(self, parallel_review_path):
        fc = load_formation(parallel_review_path)
        assert fc.topology.has_fanout
        assert len(fc.topology.nodes) == 5

    def test_review_focus(self, parallel_review_path):
        fc = load_formation(parallel_review_path)
        assert fc.persona_slots["reviewer_1"].review_focus == "correctness"
        assert fc.persona_slots["reviewer_2"].review_focus == "security"
        assert fc.persona_slots["reviewer_3"].review_focus == "performance"

    def test_single_round(self, parallel_review_path):
        fc = load_formation(parallel_review_path)
        assert fc.debate.max_rounds == 1

    def test_no_escalation(self, parallel_review_path):
        fc = load_formation(parallel_review_path)
        assert fc.escalation.enabled is False


# ---------------------------------------------------------------------------
# load_all_formations
# ---------------------------------------------------------------------------


class TestLoadAllFormations:
    def test_loads_all_formations(self, formations_dir):
        all_fc = load_all_formations(formations_dir)
        assert len(all_fc) == 11
        assert "war-room" in all_fc
        assert "pipeline" in all_fc
        assert "red-blue-team" in all_fc
        assert "parallel-review" in all_fc
        assert "precision-strike" in all_fc
        assert "precision-swarm-tq" in all_fc
        assert "swarm-debate" in all_fc
        assert "the-hive" in all_fc
        assert "precision-swarm" in all_fc
        assert "heavy-hitter" in all_fc
        assert "heavy-hitter-tq" in all_fc

    def test_all_validate(self, formations_dir):
        all_fc = load_all_formations(formations_dir)
        for name, fc in all_fc.items():
            errors = fc.validate()
            assert errors == [], f"{name} validation failed: {errors}"


# ---------------------------------------------------------------------------
# FormationConfig.validate
# ---------------------------------------------------------------------------


class TestFormationValidate:
    def test_missing_name(self):
        fc = FormationConfig(name="")
        errors = fc.validate()
        assert any("name" in e.lower() for e in errors)

    def test_missing_topology(self):
        fc = FormationConfig(name="test", topology_str="")
        errors = fc.validate()
        assert any("topology" in e.lower() for e in errors)

    def test_too_few_personas(self):
        fc = FormationConfig(
            name="test",
            topology_str="a->b",
            min_personas=3,
            persona_slots={"a": FormationPersonaSlot(role="x")},
        )
        errors = fc.validate()
        assert any("requires 3" in e for e in errors)


# ---------------------------------------------------------------------------
# load_formation — error cases
# ---------------------------------------------------------------------------


class TestLoadFormationErrors:
    def test_file_not_found(self):
        with pytest.raises(FileNotFoundError):
            load_formation("/nonexistent/path.yaml")

    def test_minimal_yaml(self, tmp_path):
        """A minimal YAML with just name and topology should load."""
        minimal = {
            "name": "minimal",
            "topology": "a->b",
            "min_personas": 2,
            "personas": {
                "a": {"role": "planner"},
                "b": {"role": "builder"},
            },
        }
        path = tmp_path / "minimal.yaml"
        with open(path, "w") as f:
            yaml.dump(minimal, f)

        fc = load_formation(str(path))
        assert fc.name == "minimal"
        assert len(fc.topology.nodes) == 2
        assert fc.validate() == []
