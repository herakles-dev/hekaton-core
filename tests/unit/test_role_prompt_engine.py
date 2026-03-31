"""Tests for the modular role + prompt engine.

Covers:
- load_role_prompt with each tier (small/medium/large)
- auto_detect_tier for various model IDs
- Fallback chain: tiered → default (medium) → legacy → empty
- load_role_config for each role
- Every role in precision-swarm.yaml has all 3 tier prompts
- Backwards compatibility: formation without prompt_tier still works
"""
from __future__ import annotations

import sys
import os
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

# Project root is two directories up from tests/unit/
ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_config_loader():
    """Import config_loader via sys.path (conftest already sets up paths)."""
    from config_loader import (
        auto_detect_tier,
        clear_config_cache,
        load_role_config,
        load_role_prompt,
    )
    return auto_detect_tier, clear_config_cache, load_role_config, load_role_prompt


# ---------------------------------------------------------------------------
# auto_detect_tier
# ---------------------------------------------------------------------------

class TestAutoDetectTier:
    """Tests for auto_detect_tier model ID → tier mapping."""

    def test_phi4_14b_is_large(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("stelterlab/phi-4-AWQ") == "large"

    def test_qwen_14b_is_large(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("Qwen/Qwen2.5-Coder-14B-Instruct-AWQ") == "large"

    def test_llama_70b_is_large(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("meta-llama/Llama-3.3-70B-Instruct-AWQ") == "large"

    def test_qwen_32b_is_large(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("Qwen/Qwen2.5-Coder-32B-Instruct-AWQ") == "large"

    def test_qwen_7b_is_medium(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("Qwen/Qwen2.5-Coder-7B-Instruct-AWQ") == "medium"

    def test_deepseek_r1_7b_is_medium(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("casperhansen/deepseek-r1-distill-qwen-7b-awq") == "medium"

    def test_qwen_9b_is_medium(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("Qwen/Qwen2.5-9B-Instruct-AWQ") == "medium"

    def test_qwen_8b_is_medium(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("meta-llama/Meta-Llama-3.1-8B-Instruct-AWQ") == "medium"

    def test_qwen_3b_is_small(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("Qwen/Qwen2.5-3B-Instruct-AWQ") == "small"

    def test_llama_3b_is_small(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("meta-llama/Llama-3.2-3B-Instruct-AWQ") == "small"

    def test_qwen_4b_is_small(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("Qwen/Qwen2.5-4B-Instruct-AWQ") == "small"

    def test_unknown_model_defaults_to_medium(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("some-unknown-model") == "medium"

    def test_empty_string_defaults_to_medium(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("") == "medium"

    def test_case_insensitive(self):
        auto_detect_tier, *_ = _get_config_loader()
        assert auto_detect_tier("SOME-MODEL-14B-AWQ") == "large"


# ---------------------------------------------------------------------------
# load_role_prompt
# ---------------------------------------------------------------------------

class TestLoadRolePrompt:
    """Tests for tiered prompt loading and fallback chain."""

    ALL_ROLES = [
        "architect", "sapper", "auditor", "researcher",
        "command", "worker", "reasoner", "executor",
        "scribe", "sapper_secondary",
    ]
    ALL_TIERS = ["small", "medium", "large"]

    def setup_method(self):
        """Clear cache before each test to avoid cross-test interference."""
        _, clear_config_cache, _, _ = _get_config_loader()
        clear_config_cache()

    def test_sapper_large_prompt_exists_and_nonempty(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("sapper", "large", project_root=ROOT)
        assert len(prompt) > 100
        assert "Sapper" in prompt

    def test_sapper_medium_prompt_is_shorter_than_large(self):
        *_, load_role_prompt = _get_config_loader()
        large = load_role_prompt("sapper", "large", project_root=ROOT)
        medium = load_role_prompt("sapper", "medium", project_root=ROOT)
        assert len(medium) < len(large)

    def test_sapper_small_prompt_is_shortest(self):
        *_, load_role_prompt = _get_config_loader()
        medium = load_role_prompt("sapper", "medium", project_root=ROOT)
        small = load_role_prompt("sapper", "small", project_root=ROOT)
        assert len(small) < len(medium)

    def test_auditor_small_contains_verdict(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("auditor", "small", project_root=ROOT)
        assert "VERDICT" in prompt

    def test_auditor_medium_contains_required_fix(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("auditor", "medium", project_root=ROOT)
        assert "REQUIRED_FIX" in prompt

    def test_worker_small_has_typed_output_block(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("worker", "small", project_root=ROOT)
        assert "TASK_TYPE" in prompt
        assert "dependency_analysis" in prompt

    def test_worker_medium_has_two_task_types(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("worker", "medium", project_root=ROOT)
        assert "dependency_analysis" in prompt
        assert "test_summary" in prompt

    def test_worker_large_has_four_task_types(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("worker", "large", project_root=ROOT)
        assert "documentation" in prompt
        assert "dependency_analysis" in prompt
        assert "test_summary" in prompt
        assert "file_ops" in prompt

    def test_fallback_to_medium_when_tier_empty(self):
        *_, load_role_prompt = _get_config_loader()
        # No tier specified → should return medium.md content
        prompt_no_tier = load_role_prompt("architect", "", project_root=ROOT)
        prompt_medium = load_role_prompt("architect", "medium", project_root=ROOT)
        assert prompt_no_tier == prompt_medium

    def test_fallback_to_legacy_agent_file(self, tmp_path):
        """When tiered prompt files don't exist, should fall back to agents/*.md."""
        *_, load_role_prompt = _get_config_loader()
        # "researcher" has a legacy file at war-room-gh200/agents/researcher.md
        # First try via tiered path (with a non-existent role name to force legacy)
        # Create a minimal fake project root with only the legacy file
        agents_dir = tmp_path / "war-room-gh200" / "agents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "fakesapper.md").write_text("legacy sapper prompt")
        # Also need config/war-room.yaml to make _find_project_root work
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "war-room.yaml").write_text("name: test")

        prompt = load_role_prompt("fakesapper", "large", project_root=tmp_path)
        assert prompt == "legacy sapper prompt"

    def test_returns_empty_for_unknown_role(self):
        *_, load_role_prompt = _get_config_loader()
        prompt = load_role_prompt("nonexistent_role_xyz", "large", project_root=ROOT)
        assert prompt == ""

    def test_all_roles_have_all_tiers(self):
        *_, load_role_prompt = _get_config_loader()
        missing = []
        for role in self.ALL_ROLES:
            for tier in self.ALL_TIERS:
                prompt = load_role_prompt(role, tier, project_root=ROOT)
                if not prompt:
                    missing.append(f"{role}/{tier}")
        assert not missing, f"Missing prompts: {missing}"

    def test_all_tier_prompts_are_nonempty(self):
        *_, load_role_prompt = _get_config_loader()
        for role in self.ALL_ROLES:
            for tier in self.ALL_TIERS:
                prompt = load_role_prompt(role, tier, project_root=ROOT)
                assert len(prompt) > 50, (
                    f"Prompt for {role}/{tier} is too short ({len(prompt)} chars)"
                )

    def test_caching_returns_same_object(self):
        *_, load_role_prompt = _get_config_loader()
        p1 = load_role_prompt("sapper", "large", project_root=ROOT)
        p2 = load_role_prompt("sapper", "large", project_root=ROOT)
        # lru_cache returns the same object
        assert p1 is p2


# ---------------------------------------------------------------------------
# load_role_config
# ---------------------------------------------------------------------------

class TestLoadRoleConfig:
    """Tests for role definition YAML loading."""

    ALL_ROLES = [
        "architect", "sapper", "auditor", "researcher",
        "command", "worker", "reasoner", "executor",
        "scribe", "sapper_secondary",
    ]
    REQUIRED_FIELDS = ["name", "description", "capabilities", "output_format",
                       "receives_from", "sends_to", "prompt_tiers", "on_demand"]

    def test_architect_role_config_loads(self):
        *_, load_role_config = _get_config_loader()[1:]
        _, _, load_role_config, _ = _get_config_loader()
        config = load_role_config("architect", project_root=ROOT)
        assert config["name"] == "architect"
        assert "task_decomposition" in config["capabilities"]

    def test_sapper_role_config_output_format(self):
        _, _, load_role_config, _ = _get_config_loader()
        config = load_role_config("sapper", project_root=ROOT)
        assert config["output_format"] == "multi_file"

    def test_auditor_role_config_output_format(self):
        _, _, load_role_config, _ = _get_config_loader()
        config = load_role_config("auditor", project_root=ROOT)
        assert config["output_format"] == "verdict"

    def test_researcher_is_on_demand(self):
        _, _, load_role_config, _ = _get_config_loader()
        config = load_role_config("researcher", project_root=ROOT)
        assert config["on_demand"] is True

    def test_scribe_not_on_demand(self):
        _, _, load_role_config, _ = _get_config_loader()
        config = load_role_config("scribe", project_root=ROOT)
        assert config["on_demand"] is False

    def test_all_roles_load_without_error(self):
        _, _, load_role_config, _ = _get_config_loader()
        for role in self.ALL_ROLES:
            config = load_role_config(role, project_root=ROOT)
            assert config, f"Role config for {role} is empty"

    def test_all_roles_have_required_fields(self):
        _, _, load_role_config, _ = _get_config_loader()
        missing = []
        for role in self.ALL_ROLES:
            config = load_role_config(role, project_root=ROOT)
            for field in self.REQUIRED_FIELDS:
                if field not in config:
                    missing.append(f"{role}.{field}")
        assert not missing, f"Missing fields in role configs: {missing}"

    def test_all_roles_have_three_prompt_tiers(self):
        _, _, load_role_config, _ = _get_config_loader()
        for role in self.ALL_ROLES:
            config = load_role_config(role, project_root=ROOT)
            tiers = config.get("prompt_tiers", [])
            assert set(tiers) == {"small", "medium", "large"}, (
                f"Role {role} missing prompt_tiers: {tiers}"
            )

    def test_returns_empty_for_unknown_role(self):
        _, _, load_role_config, _ = _get_config_loader()
        config = load_role_config("nonexistent_xyz", project_root=ROOT)
        assert config == {}


# ---------------------------------------------------------------------------
# precision-swarm.yaml — all roles have prompts
# ---------------------------------------------------------------------------

class TestPrecisionSwarmFormation:
    """Verify that every persona slot in precision-swarm.yaml has all 3 tier prompts."""

    FORMATION_PATH = ROOT / "config" / "formations" / "precision-swarm.yaml"

    def _load_formation_data(self) -> dict:
        with open(self.FORMATION_PATH) as f:
            return yaml.safe_load(f)

    def test_formation_file_exists(self):
        assert self.FORMATION_PATH.exists()

    def test_all_persona_slots_have_role_field(self):
        data = self._load_formation_data()
        missing = []
        for slot_name, slot_data in data.get("personas", {}).items():
            if not slot_data.get("role"):
                missing.append(slot_name)
        assert not missing, f"Slots missing 'role' field: {missing}"

    def test_all_persona_slots_have_prompt_tier_field(self):
        data = self._load_formation_data()
        missing = []
        for slot_name, slot_data in data.get("personas", {}).items():
            if not slot_data.get("prompt_tier"):
                missing.append(slot_name)
        assert not missing, f"Slots missing 'prompt_tier' field: {missing}"

    def test_all_persona_roles_have_all_tier_prompts(self):
        _, _, _, load_role_prompt = _get_config_loader()
        data = self._load_formation_data()
        missing = []
        for slot_name, slot_data in data.get("personas", {}).items():
            role = slot_data.get("role", "")
            for tier in ["small", "medium", "large"]:
                prompt = load_role_prompt(role, tier, project_root=ROOT)
                if not prompt:
                    missing.append(f"{slot_name}({role})/{tier}")
        assert not missing, f"Missing prompts for formation slots: {missing}"

    def test_prompt_tier_values_are_valid(self):
        data = self._load_formation_data()
        valid_tiers = {"small", "medium", "large"}
        invalid = []
        for slot_name, slot_data in data.get("personas", {}).items():
            tier = slot_data.get("prompt_tier", "")
            if tier and tier not in valid_tiers:
                invalid.append(f"{slot_name}: {tier!r}")
        assert not invalid, f"Invalid prompt_tier values: {invalid}"


# ---------------------------------------------------------------------------
# Backwards compatibility — formation without prompt_tier
# ---------------------------------------------------------------------------

class TestBackwardsCompat:
    """Verify that formations without prompt_tier still load correctly."""

    def test_load_formation_without_prompt_tier(self):
        """Loading precision-strike.yaml (no prompt_tier) must not raise."""
        from config_loader import load_formation
        formation_path = ROOT / "config" / "formations" / "precision-strike.yaml"
        if not formation_path.exists():
            pytest.skip("precision-strike.yaml not found")

        formation = load_formation(str(formation_path))
        assert formation.name
        # All slots should have prompt_tier defaulting to ""
        for slot_name, slot in formation.persona_slots.items():
            assert slot.prompt_tier == "", (
                f"Expected empty prompt_tier for {slot_name}, got {slot.prompt_tier!r}"
            )

    def test_load_formation_with_prompt_tier(self):
        """Loading precision-swarm.yaml (has prompt_tier) must parse correctly."""
        from config_loader import load_formation
        formation_path = ROOT / "config" / "formations" / "precision-swarm.yaml"
        formation = load_formation(str(formation_path))
        assert formation.name == "precision-swarm"
        assert formation.persona_slots["architect"].prompt_tier == "large"
        assert formation.persona_slots["auditor"].prompt_tier == "medium"
        assert formation.persona_slots["worker"].prompt_tier == "small"

    def test_formation_runner_resolves_prompts_without_explicit_prompts(self):
        """FormationRunner must resolve prompts even when prompts={} is passed."""
        from config_loader import load_formation

        class _MockBackend:
            async def generate(self, persona, system_prompt, user_message):
                return "mock"

        try:
            from runner import FormationRunner
        except ImportError:
            pytest.skip("FormationRunner not importable without zmq")

        formation_path = ROOT / "config" / "formations" / "precision-swarm.yaml"
        formation = load_formation(str(formation_path))

        runner = FormationRunner(
            formation=formation,
            backend=_MockBackend(),
            mission_id="test-001",
            project_root=ROOT,
        )

        # Verify that at least the architect and sapper prompts were resolved
        assert "architect" in runner.prompts
        assert "sapper" in runner.prompts
        assert len(runner.prompts["architect"]) > 100
        assert len(runner.prompts["sapper"]) > 100
