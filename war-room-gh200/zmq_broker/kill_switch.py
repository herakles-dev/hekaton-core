"""Kill Switch Runtime Monitor for the Hekaton War Room.

Monitors debate execution against configurable thresholds from war-room.yaml.
When any threshold is exceeded, triggers graceful shutdown of the debate loop.

Kill switch thresholds (from config/war-room.yaml security.kill_switches):
  - max_tokens: Total tokens consumed across all personas
  - max_runtime_minutes: Wall-clock time since mission start
  - max_cost_usd: Estimated API cost (for hybrid routing mode, G8+)
  - max_hbm3e_percent: GPU memory utilization ceiling
"""
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class KillReason(Enum):
    TOKENS_EXCEEDED = "max_tokens"
    RUNTIME_EXCEEDED = "max_runtime_minutes"
    COST_EXCEEDED = "max_cost_usd"
    HBM3E_EXCEEDED = "max_hbm3e_percent"
    MANUAL = "manual_kill"


@dataclass
class KillSwitchConfig:
    """Kill switch thresholds. Defaults match war-room.yaml."""
    max_tokens: int = 50_000
    max_runtime_minutes: float = 30.0
    max_cost_usd: float = 0.50
    max_hbm3e_percent: float = 95.0

    @classmethod
    def from_dict(cls, d: dict) -> "KillSwitchConfig":
        return cls(
            max_tokens=d.get("max_tokens", 50_000),
            max_runtime_minutes=d.get("max_runtime_minutes", 30.0),
            max_cost_usd=d.get("max_cost_usd", 0.50),
            max_hbm3e_percent=d.get("max_hbm3e_percent", 95.0),
        )


@dataclass
class KillSwitchState:
    """Current mission resource consumption."""
    total_tokens: int = 0
    start_time: float = field(default_factory=time.time)
    estimated_cost_usd: float = 0.0
    current_hbm3e_percent: float = 0.0
    killed: bool = False
    kill_reason: Optional[KillReason] = None


class KillSwitchMonitor:
    """Monitors debate execution against kill switch thresholds.

    Usage:
        monitor = KillSwitchMonitor(config)
        monitor.start()

        # After each round:
        monitor.record_tokens(prompt_tokens=500, completion_tokens=200)
        monitor.update_gpu_usage(92.5)

        if monitor.should_kill():
            reason = monitor.state.kill_reason
            # Trigger graceful shutdown
    """

    def __init__(self, config: Optional[KillSwitchConfig] = None):
        self.config = config or KillSwitchConfig()
        self.state = KillSwitchState()

    def start(self):
        """Mark mission start time."""
        self.state.start_time = time.time()
        self.state.killed = False
        self.state.kill_reason = None

    def record_tokens(self, prompt_tokens: int = 0, completion_tokens: int = 0):
        """Record token usage from a debate round."""
        self.state.total_tokens += prompt_tokens + completion_tokens

    def update_gpu_usage(self, hbm3e_percent: float):
        """Update current GPU memory utilization."""
        self.state.current_hbm3e_percent = hbm3e_percent

    def add_cost(self, cost_usd: float):
        """Add estimated API cost (for hybrid routing mode)."""
        self.state.estimated_cost_usd += cost_usd

    @property
    def elapsed_minutes(self) -> float:
        return (time.time() - self.state.start_time) / 60.0

    def should_kill(self) -> bool:
        """Check all kill switch thresholds. Returns True if any exceeded."""
        if self.state.killed:
            return True

        # Token limit
        if self.state.total_tokens >= self.config.max_tokens:
            self.state.killed = True
            self.state.kill_reason = KillReason.TOKENS_EXCEEDED
            return True

        # Runtime limit
        if self.elapsed_minutes >= self.config.max_runtime_minutes:
            self.state.killed = True
            self.state.kill_reason = KillReason.RUNTIME_EXCEEDED
            return True

        # Cost limit (relevant for API/hybrid mode)
        if self.state.estimated_cost_usd >= self.config.max_cost_usd:
            self.state.killed = True
            self.state.kill_reason = KillReason.COST_EXCEEDED
            return True

        # HBM3e limit
        if self.state.current_hbm3e_percent >= self.config.max_hbm3e_percent:
            self.state.killed = True
            self.state.kill_reason = KillReason.HBM3E_EXCEEDED
            return True

        return False

    def manual_kill(self):
        """Trigger manual kill."""
        self.state.killed = True
        self.state.kill_reason = KillReason.MANUAL

    def summary(self) -> dict:
        """Return current monitor state as dict."""
        return {
            "total_tokens": self.state.total_tokens,
            "max_tokens": self.config.max_tokens,
            "elapsed_minutes": round(self.elapsed_minutes, 2),
            "max_runtime_minutes": self.config.max_runtime_minutes,
            "estimated_cost_usd": round(self.state.estimated_cost_usd, 4),
            "max_cost_usd": self.config.max_cost_usd,
            "hbm3e_percent": round(self.state.current_hbm3e_percent, 1),
            "max_hbm3e_percent": self.config.max_hbm3e_percent,
            "killed": self.state.killed,
            "kill_reason": self.state.kill_reason.value if self.state.kill_reason else None,
        }

    # ------------------------------------------------------------------
    # Adaptive timeout (Track 3, Phase 5 — MetaEval integration)
    # ------------------------------------------------------------------

    def set_meta_eval(self, meta_eval) -> None:
        """Wire the MetaEval instance for adaptive behavior.

        When set, the monitor uses MetaEval quality trends to:
        - Adjust round timeout dynamically
        - Trigger OPRO prompt evolution on sustained quality drops
        """
        self._meta_eval = meta_eval

    def get_adaptive_timeout(self, base_timeout_s: int = 300) -> int:
        """Get timeout adjusted by MetaEval quality trends.

        High PASS rate → tighter timeout (save GPU time).
        Low PASS rate → longer timeout (give models breathing room).
        """
        meta = getattr(self, "_meta_eval", None)
        if meta is None:
            return base_timeout_s
        return meta.recommend_timeout(base_timeout_s)

    def check_evolution_trigger(self) -> bool:
        """Check if OPRO prompt evolution should be triggered.

        Delegates to MetaEval.should_trigger_evolution().
        Returns False if MetaEval is not wired.
        """
        meta = getattr(self, "_meta_eval", None)
        if meta is None:
            return False
        return meta.should_trigger_evolution()
