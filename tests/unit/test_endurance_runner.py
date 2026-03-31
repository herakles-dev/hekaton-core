"""Tests for endurance runner — validates G5 readiness gaps.

Tests cover:
  - Target rotator project-build support (Gap 2)
  - Config loader new fields (Gap 2)
  - Test result regex coverage (Gap 4)
  - G5 gate criteria with pass rate (Gap 1)
  - Concurrent mission adaptive concurrency logic (Gap 5)
"""

from pathlib import Path
from unittest.mock import MagicMock

_ROOT = Path(__file__).resolve().parents[2]


# ── Gap 2: Target rotator project-build support ──────────────────────────────

def test_target_info_has_goal_and_language():
    from target_rotator import TargetInfo

    t = TargetInfo(
        name="flask-api",
        target_type="project-build",
        complexity="low",
        binary_path="",
        payload_path="",
        manifest_path="",
        available=True,
        goal="Build a Flask REST API",
        language="python",
    )
    assert t.goal == "Build a Flask REST API"
    assert t.language == "python"
    assert t.available is True


def test_target_entry_has_goal_and_language():
    from config_loader import TargetEntry

    t = TargetEntry(
        name="express-todo",
        type="project-build",
        goal="Build an Express.js TODO API",
        language="node",
    )
    assert t.goal == "Build an Express.js TODO API"
    assert t.language == "node"
    assert t.type == "project-build"


def test_target_rotator_project_build_always_available(tmp_path):
    """Project-build targets don't need payload files to be available."""
    from config_loader import TargetEntry, TargetsConfig
    from target_rotator import TargetRotator

    targets_config = TargetsConfig(
        available=[
            TargetEntry(
                name="flask-api",
                type="project-build",
                goal="Build a Flask API",
                language="python",
                complexity="low",
            ),
            TargetEntry(
                name="express-todo",
                type="project-build",
                goal="Build an Express TODO API",
                language="node",
                complexity="medium",
            ),
        ],
        rotation_strategy="round-robin",
    )

    rotator = TargetRotator(targets_config, payload_dir=str(tmp_path))
    avail = rotator.available_targets()

    assert len(avail) == 2
    assert avail[0].name == "flask-api"
    assert avail[0].goal == "Build a Flask API"
    assert avail[0].language == "python"
    assert avail[0].available is True
    assert avail[1].name == "express-todo"
    assert avail[1].language == "node"


def test_target_rotator_round_robin_cycles(tmp_path):
    """Verify round-robin cycles through all 5 project-build targets."""
    from config_loader import TargetEntry, TargetsConfig
    from target_rotator import TargetRotator

    targets_config = TargetsConfig(
        available=[
            TargetEntry(name=f"target-{i}", type="project-build",
                        goal=f"Build target {i}", language="python")
            for i in range(5)
        ],
        rotation_strategy="round-robin",
    )

    rotator = TargetRotator(targets_config, payload_dir=str(tmp_path))
    names = [rotator.next().name for _ in range(10)]

    # Should cycle: 0,1,2,3,4,0,1,2,3,4
    assert names == [f"target-{i % 5}" for i in range(10)]


# ── Gap 2: Config loader endurance fields ────────────────────────────────────

def test_endurance_config_has_pass_rate():
    from config_loader import EnduranceConfig

    cfg = EnduranceConfig()
    assert hasattr(cfg, "min_pass_rate")
    assert cfg.min_pass_rate == 0.50
    assert hasattr(cfg, "grace_cpu_active")
    assert cfg.min_missions_total == 5


def test_load_config_parses_project_build_targets():
    """Verify load_config parses goal/language from war-room.yaml."""
    from config_loader import load_config

    config_path = str(_ROOT / "config" / "war-room.yaml")
    cfg = load_config(config_path)

    # Check targets have goal and language
    assert len(cfg.targets.available) >= 5
    flask_target = next(
        (t for t in cfg.targets.available if t.name == "flask-api"), None
    )
    assert flask_target is not None
    assert flask_target.type == "project-build"
    assert "Flask" in flask_target.goal
    assert flask_target.language == "python"

    express_target = next(
        (t for t in cfg.targets.available if t.name == "express-todo"), None
    )
    assert express_target is not None
    assert express_target.language == "node"


def test_load_config_parses_endurance_pass_rate():
    """Verify endurance config picks up min_pass_rate from YAML."""
    from config_loader import load_config

    config_path = str(_ROOT / "config" / "war-room.yaml")
    cfg = load_config(config_path)

    assert cfg.endurance.min_pass_rate == 0.50
    assert cfg.endurance.min_missions_total == 5
    assert cfg.endurance.duration_hours == 1


# ── Gap 4: Test result regex coverage ────────────────────────────────────────

def test_pytest_standard_format():
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "======== 5 passed, 1 failed ========", ""
    )
    assert passed == 5
    assert failed == 1
    assert total == 6


def test_pytest_bare_format():
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "5 passed, 2 failed", ""
    )
    assert passed == 5
    assert failed == 2
    assert total == 7


def test_jest_tests_format():
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "Tests: 10 passed, 2 failed\nTest Suites: 3 passed", ""
    )
    assert passed == 10
    assert failed == 2
    assert total == 12


def test_jest_suites_fallback():
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "Test Suites: 4 passed, 1 failed", ""
    )
    assert passed == 4
    assert failed == 1
    assert "suites" in summary


def test_unittest_format():
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "Ran 8 tests in 0.003s\n\nOK", ""
    )
    assert passed == 8
    assert failed == 0
    assert total == 8


def test_go_test_format():
    """Verify Go test regex parses ok/FAIL correctly (was crashing on tuple unpack)."""
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "ok  \tgithub.com/foo/bar\t0.005s\n"
        "ok  \tgithub.com/foo/baz\t0.012s\n"
        "FAIL\tgithub.com/foo/qux\t0.003s\n",
        ""
    )
    assert passed == 2
    assert failed == 1
    assert total == 3


def test_no_test_output():
    from executor.sandbox import _parse_test_output
    summary, passed, failed, total = _parse_test_output(
        "Hello world\nNo tests here", ""
    )
    assert summary == ""
    assert total == 0


# ── Gap 1: G5 gate criteria with pass rate ───────────────────────────────────

def test_g5_criteria_pass_rate():
    """Verify G5 evaluation checks pass rate instead of just count."""
    from endurance_runner import EnduranceRunner

    # Create a mock config
    config = MagicMock()
    config.endurance.duration_hours = 1
    config.endurance.min_missions_total = 5
    config.endurance.min_pass_rate = 0.50
    config.endurance.hbm3e_stability_tolerance = 0.05
    config.endurance.checkpoint_interval_minutes = 10
    config.storage.database_url = "postgresql://test@localhost/test"
    config.pipelining.max_concurrent_missions = 2
    config.security.kill_switches.max_runtime_minutes = 90
    config.security.kill_switches.max_hbm3e_percent = 99
    config.security.kill_switches.max_tokens = 50000
    config.security.kill_switches.max_cost_usd = 0.50
    config.monitoring.hbm3e_monitor.poll_interval_s = 5
    config.monitoring.hbm3e_monitor.warning_threshold_gb = 90
    config.monitoring.hbm3e_monitor.critical_threshold_gb = 94
    config.monitoring.app_metrics_port = 9401

    runner = EnduranceRunner(config, dry_run=True)

    # Simulate 5 completed missions: 3 PASS, 2 FAIL (60% pass rate)
    runner._mission_results = [
        {"verdict": "PASS", "score": 0.85, "rounds": 2, "total_ms": 30000},
        {"verdict": "FAIL", "score": 0.40, "rounds": 3, "total_ms": 45000},
        {"verdict": "PASS", "score": 0.90, "rounds": 1, "total_ms": 20000},
        {"verdict": "FAIL", "score": 0.30, "rounds": 5, "total_ms": 60000},
        {"verdict": "PASS", "score": 0.80, "rounds": 2, "total_ms": 35000},
    ]

    criteria = runner._evaluate_g5_criteria(
        elapsed_s=3700,  # just over 1hr
        completed=5,
        avg_quality=0.65,
        hbm3e_stable=True,
        kill_reason=None,
    )

    assert criteria["builds_completed"]["pass"] is True
    assert criteria["pass_rate"]["pass"] is True
    assert criteria["pass_rate"]["actual"] == 0.6
    assert criteria["pass_rate"]["passed"] == 3


def test_g5_criteria_fails_low_pass_rate():
    """G5 should FAIL when pass rate < 50%."""
    from endurance_runner import EnduranceRunner

    config = MagicMock()
    config.endurance.duration_hours = 1
    config.endurance.min_missions_total = 5
    config.endurance.min_pass_rate = 0.50
    config.endurance.hbm3e_stability_tolerance = 0.05
    config.endurance.checkpoint_interval_minutes = 10
    config.storage.database_url = "postgresql://test@localhost/test"
    config.pipelining.max_concurrent_missions = 2
    config.security.kill_switches.max_runtime_minutes = 90
    config.security.kill_switches.max_hbm3e_percent = 99
    config.security.kill_switches.max_tokens = 50000
    config.security.kill_switches.max_cost_usd = 0.50
    config.monitoring.hbm3e_monitor.poll_interval_s = 5
    config.monitoring.hbm3e_monitor.warning_threshold_gb = 90
    config.monitoring.hbm3e_monitor.critical_threshold_gb = 94
    config.monitoring.app_metrics_port = 9401

    runner = EnduranceRunner(config, dry_run=True)

    # 1 PASS, 4 FAIL = 20% pass rate → should fail
    runner._mission_results = [
        {"verdict": "PASS", "score": 0.85, "rounds": 2, "total_ms": 30000},
        {"verdict": "FAIL", "score": 0.40, "rounds": 3, "total_ms": 45000},
        {"verdict": "FAIL", "score": 0.30, "rounds": 5, "total_ms": 60000},
        {"verdict": "FAIL", "score": 0.25, "rounds": 5, "total_ms": 55000},
        {"verdict": "MAX_ROUNDS", "score": 0.35, "rounds": 5, "total_ms": 50000},
    ]

    criteria = runner._evaluate_g5_criteria(
        elapsed_s=3700,
        completed=5,
        avg_quality=0.43,
        hbm3e_stable=True,
        kill_reason=None,
    )

    assert criteria["pass_rate"]["pass"] is False
    assert criteria["pass_rate"]["actual"] == 0.2
    assert criteria["g5_pass"] is False


# ── Gap 7: awq_marlin in config ──────────────────────────────────────────────

def test_config_quantization_awq_marlin():
    """Verify war-room.yaml has awq_marlin quantization."""
    from config_loader import load_config

    config_path = str(_ROOT / "config" / "war-room.yaml")
    cfg = load_config(config_path)
    assert cfg.inference.quantization == "awq_marlin"


# ── Gap 3: Node.js executor image selection ──────────────────────────────────

def test_language_image_mapping():
    """Verify javascript and node map to the same image."""
    from executor.sandbox import _LANGUAGE_IMAGES
    assert "javascript" in _LANGUAGE_IMAGES
    assert "node" in _LANGUAGE_IMAGES
    assert _LANGUAGE_IMAGES["javascript"] == _LANGUAGE_IMAGES["node"]
