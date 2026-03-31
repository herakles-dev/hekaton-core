"""Unit tests for config_loader cached singleton functions.

Tests:
- get_config() returns a consistent object (same id on repeated calls)
- get_formation("precision-strike") loads correctly
- clear_config_cache() resets both caches
- Invalid formation name raises FileNotFoundError
- Empty formation name raises ValueError
- Config values match expected structure
"""

import pytest

from config_loader import (
    FormationConfig,
    WarRoomConfig,
    clear_config_cache,
    get_config,
    get_formation,
    load_formation_yaml,
    load_router_yaml,
    load_persona_yaml,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_cache():
    """Clear the lru_cache before and after every test."""
    clear_config_cache()
    yield
    clear_config_cache()


# ---------------------------------------------------------------------------
# get_config() tests
# ---------------------------------------------------------------------------


class TestGetConfig:
    def test_returns_war_room_config(self):
        cfg = get_config()
        assert isinstance(cfg, WarRoomConfig)

    def test_returns_same_object_on_repeated_calls(self):
        cfg1 = get_config()
        cfg2 = get_config()
        assert cfg1 is cfg2, "get_config() must return the exact same object (lru_cache)"

    def test_config_has_name(self):
        cfg = get_config()
        assert isinstance(cfg.name, str)
        assert cfg.name  # non-empty

    def test_config_debate_is_populated(self):
        cfg = get_config()
        assert cfg.debate is not None
        assert cfg.debate.max_rounds > 0

    def test_config_personas_dict(self):
        cfg = get_config()
        # personas may be empty if persona files are missing, but must be a dict
        assert isinstance(cfg.personas, dict)

    def test_config_storage_has_db_url(self):
        cfg = get_config()
        assert isinstance(cfg.storage.database_url, str)
        assert cfg.storage.database_url  # non-empty

    def test_config_inference_engine(self):
        cfg = get_config()
        assert cfg.inference.engine in ("vllm", "sglang", "llamacpp")


# ---------------------------------------------------------------------------
# get_formation() tests
# ---------------------------------------------------------------------------


class TestGetFormation:
    def test_returns_formation_config(self):
        fc = get_formation("precision-strike")
        assert isinstance(fc, FormationConfig)

    def test_returns_same_object_on_repeated_calls(self):
        fc1 = get_formation("precision-strike")
        fc2 = get_formation("precision-strike")
        assert fc1 is fc2, "get_formation() must return the exact same object (lru_cache)"

    def test_different_names_return_different_objects(self):
        fc_a = get_formation("precision-strike")
        fc_b = get_formation("swarm-debate")
        assert fc_a is not fc_b

    def test_formation_name_matches(self):
        fc = get_formation("precision-strike")
        assert fc.name == "precision-strike"

    def test_formation_has_topology(self):
        fc = get_formation("precision-strike")
        assert isinstance(fc.topology_str, str)
        assert fc.topology_str  # non-empty

    def test_formation_has_persona_slots(self):
        fc = get_formation("precision-strike")
        assert isinstance(fc.persona_slots, dict)
        assert len(fc.persona_slots) >= 1

    def test_precision_strike_has_architect(self):
        fc = get_formation("precision-strike")
        assert "architect" in fc.persona_slots

    def test_formation_debate_config(self):
        fc = get_formation("precision-strike")
        assert fc.debate.max_rounds > 0
        assert 0.0 < fc.debate.pass_threshold <= 1.0

    def test_invalid_formation_name_raises(self):
        with pytest.raises(FileNotFoundError):
            get_formation("nonexistent-formation-xyz")

    def test_empty_formation_name_raises(self):
        with pytest.raises(ValueError, match="non-empty"):
            get_formation("")


# ---------------------------------------------------------------------------
# clear_config_cache() tests
# ---------------------------------------------------------------------------


class TestClearConfigCache:
    def test_clear_resets_get_config_cache(self):
        cfg1 = get_config()
        clear_config_cache()
        cfg2 = get_config()
        # After clearing, a fresh object must be returned
        assert cfg1 is not cfg2

    def test_clear_resets_get_formation_cache(self):
        fc1 = get_formation("precision-strike")
        clear_config_cache()
        fc2 = get_formation("precision-strike")
        assert fc1 is not fc2

    def test_clear_then_re_cache_consistent(self):
        """After clear + two calls, the second call should hit the new cache."""
        clear_config_cache()
        cfg_a = get_config()
        cfg_b = get_config()
        assert cfg_a is cfg_b

    def test_clear_idempotent(self):
        """Calling clear_config_cache multiple times must not raise."""
        clear_config_cache()
        clear_config_cache()
        cfg = get_config()
        assert isinstance(cfg, WarRoomConfig)


# ---------------------------------------------------------------------------
# load_persona_yaml() tests
# ---------------------------------------------------------------------------


class TestLoadPersonaYaml:
    def test_empty_path_returns_empty_dict(self):
        assert load_persona_yaml("") == {}

    def test_nonexistent_path_returns_empty_dict(self):
        result = load_persona_yaml("config/personas/does-not-exist.yaml")
        assert result == {}

    def test_valid_persona_returns_dict(self):
        result = load_persona_yaml("config/personas/architect-phi4.yaml")
        assert isinstance(result, dict)
        assert result  # non-empty

    def test_valid_persona_has_name(self):
        result = load_persona_yaml("config/personas/architect-phi4.yaml")
        assert "name" in result

    def test_valid_persona_has_model(self):
        result = load_persona_yaml("config/personas/architect-phi4.yaml")
        assert "model" in result


# ---------------------------------------------------------------------------
# load_router_yaml() tests
# ---------------------------------------------------------------------------


class TestLoadRouterYaml:
    def test_returns_dict(self):
        result = load_router_yaml()
        assert isinstance(result, dict)

    def test_nonexistent_path_returns_empty_dict(self):
        from pathlib import Path
        result = load_router_yaml(Path("/nonexistent/path/router.yaml"))
        assert result == {}


# ---------------------------------------------------------------------------
# load_formation_yaml() tests
# ---------------------------------------------------------------------------


class TestLoadFormationYaml:
    def test_by_name_returns_dict(self):
        result = load_formation_yaml("precision-strike")
        assert isinstance(result, dict)
        assert result.get("name") == "precision-strike"

    def test_by_explicit_path_returns_dict(self):
        from pathlib import Path
        root = Path(__file__).parents[2]
        path = root / "config" / "formations" / "precision-strike.yaml"
        result = load_formation_yaml(str(path))
        assert isinstance(result, dict)
        assert result.get("name") == "precision-strike"

    def test_nonexistent_returns_empty_dict(self):
        result = load_formation_yaml("no-such-formation-xyz")
        assert result == {}
