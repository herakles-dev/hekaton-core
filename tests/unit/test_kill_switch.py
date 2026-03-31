"""Tests for kill switch runtime monitor."""
import time

from kill_switch import KillSwitchMonitor, KillSwitchConfig, KillReason


class TestKillSwitchMonitor:
    def test_no_kill_under_thresholds(self):
        monitor = KillSwitchMonitor(KillSwitchConfig(max_tokens=1000))
        monitor.start()
        monitor.record_tokens(prompt_tokens=100, completion_tokens=50)
        assert not monitor.should_kill()

    def test_token_kill(self):
        monitor = KillSwitchMonitor(KillSwitchConfig(max_tokens=500))
        monitor.start()
        monitor.record_tokens(prompt_tokens=300, completion_tokens=250)
        assert monitor.should_kill()
        assert monitor.state.kill_reason == KillReason.TOKENS_EXCEEDED

    def test_runtime_kill(self):
        monitor = KillSwitchMonitor(KillSwitchConfig(max_runtime_minutes=0.001))
        monitor.start()
        # Backdate start time to exceed threshold
        monitor.state.start_time = time.time() - 120
        assert monitor.should_kill()
        assert monitor.state.kill_reason == KillReason.RUNTIME_EXCEEDED

    def test_cost_kill(self):
        monitor = KillSwitchMonitor(KillSwitchConfig(max_cost_usd=1.00))
        monitor.start()
        monitor.add_cost(0.60)
        assert not monitor.should_kill()
        monitor.add_cost(0.50)
        assert monitor.should_kill()
        assert monitor.state.kill_reason == KillReason.COST_EXCEEDED

    def test_hbm3e_kill(self):
        monitor = KillSwitchMonitor(KillSwitchConfig(max_hbm3e_percent=95.0))
        monitor.start()
        monitor.update_gpu_usage(80.0)
        assert not monitor.should_kill()
        monitor.update_gpu_usage(96.0)
        assert monitor.should_kill()
        assert monitor.state.kill_reason == KillReason.HBM3E_EXCEEDED

    def test_manual_kill(self):
        monitor = KillSwitchMonitor()
        monitor.start()
        monitor.manual_kill()
        assert monitor.should_kill()
        assert monitor.state.kill_reason == KillReason.MANUAL

    def test_killed_stays_killed(self):
        monitor = KillSwitchMonitor(KillSwitchConfig(max_tokens=100))
        monitor.start()
        monitor.record_tokens(prompt_tokens=200)
        assert monitor.should_kill()
        # Even after reset, killed flag persists
        monitor.state.total_tokens = 0
        assert monitor.should_kill()

    def test_summary(self):
        monitor = KillSwitchMonitor()
        monitor.start()
        monitor.record_tokens(prompt_tokens=100, completion_tokens=50)
        monitor.update_gpu_usage(72.5)
        s = monitor.summary()
        assert s["total_tokens"] == 150
        assert s["hbm3e_percent"] == 72.5
        assert s["killed"] is False
        assert s["kill_reason"] is None


class TestKillSwitchConfig:
    def test_from_dict(self):
        cfg = KillSwitchConfig.from_dict({
            "max_tokens": 100000,
            "max_runtime_minutes": 60,
            "max_cost_usd": 5.0,
            "max_hbm3e_percent": 90,
        })
        assert cfg.max_tokens == 100000
        assert cfg.max_runtime_minutes == 60
        assert cfg.max_cost_usd == 5.0
        assert cfg.max_hbm3e_percent == 90

    def test_from_dict_defaults(self):
        cfg = KillSwitchConfig.from_dict({})
        assert cfg.max_tokens == 50_000
        assert cfg.max_runtime_minutes == 30.0
