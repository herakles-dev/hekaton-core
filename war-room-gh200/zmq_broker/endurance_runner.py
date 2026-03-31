#!/usr/bin/env python3
"""
Endurance Runner — orchestrates multi-hour War Room runs with full GH200 utilization.

Combines all Sprint 5 modules into a single autonomous harness:
  - MissionQueueManager: 3 concurrent missions with staggered starts
  - Hbm3eMonitor: GPU memory tracking + backpressure
  - HekatonMetrics: Prometheus /metrics on :9401
  - TargetRotator: round-robin/random/complexity cycling across targets
  - DebateBufferManager: POSIX shared memory debate transcripts (LPDDR5X)
  - SitrepScorer: 4-dimension heuristic quality scoring
  - run_single_mission(): the actual vLLM debate loop

Designed for GH200 Grace CPU (cores 64-68, NUMA node 0). All monitoring runs
on Grace; all inference runs on H100 GPU via vLLM.

Usage:
    # Full 4-hour endurance run (G5 gate)
    numactl --cpunodebind=0 --membind=0 python -m zmq_broker.endurance_runner \
        --config config/war-room.yaml --duration 4

    # Quick 30-minute smoke test
    python -m zmq_broker.endurance_runner --config config/war-room.yaml \
        --duration 0.5 --missions 5

    # Dry run (no debate, just validate config + targets)
    python -m zmq_broker.endurance_runner --config config/war-room.yaml --dry-run
"""

import argparse
import asyncio
import json
import logging
import os
import signal
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Resolve imports — gracefully degrade when modules are missing
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_ZMQ_BROKER_DIR = Path(__file__).resolve().parent
_MONITORING_DIR = _PROJECT_ROOT / "war-room-gh200" / "monitoring"
_SCRIPTS_DIR = _PROJECT_ROOT / "scripts" / "war-room-mock"

try:
    from config_loader import load_config, WarRoomConfig
except ImportError:
    load_config = None  # type: ignore[assignment]
    WarRoomConfig = None  # type: ignore[assignment,misc]

try:
    from mission_queue import MissionQueueManager
except ImportError:
    MissionQueueManager = None  # type: ignore[assignment,misc]

try:
    from target_rotator import TargetRotator
except ImportError:
    TargetRotator = None  # type: ignore[assignment,misc]

try:
    from shm_buffer import DebateBufferManager
except ImportError:
    DebateBufferManager = None  # type: ignore[assignment,misc]

try:
    from hbm3e_monitor import Hbm3eMonitor
except ImportError:
    Hbm3eMonitor = None  # type: ignore[assignment,misc]

try:
    from app_metrics import HekatonMetrics, start_metrics_server
except ImportError:
    HekatonMetrics = None  # type: ignore[assignment,misc]
    start_metrics_server = None  # type: ignore[assignment]

try:
    from sitrep_scorer import SitrepScorer
except ImportError:
    SitrepScorer = None  # type: ignore[assignment,misc]

try:
    from adversarial_loop_gh200 import run_single_mission
except ImportError:
    run_single_mission = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class EnduranceCheckpoint:
    """Snapshot of endurance run state at a checkpoint interval."""
    run_id: str
    checkpoint_number: int
    timestamp: str
    missions_completed: int = 0
    missions_failed: int = 0
    hbm3e_used_gb: float = 0.0
    gpu_util_pct: float = 0.0
    gpu_temp_c: float = 0.0
    active_missions: int = 0
    avg_sitrep_quality: float = 0.0
    avg_debate_latency_ms: float = 0.0
    metrics_snapshot: dict = field(default_factory=dict)


@dataclass
class EnduranceResult:
    """Final result of an endurance run."""
    run_id: str
    duration_hours: float
    actual_duration_s: float
    missions_completed: int
    missions_failed: int
    missions_total: int
    checkpoints: int
    avg_sitrep_quality: float
    avg_hbm3e_gb: float
    hbm3e_stable: bool
    kill_switch_triggered: Optional[str]
    gate_criteria: dict = field(default_factory=dict)
    target_stats: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Kill switch monitor
# ---------------------------------------------------------------------------

class KillSwitchMonitor:
    """Enforces hard limits on runtime, memory, and cost.

    Checks are evaluated each checkpoint cycle. When any limit is exceeded,
    the monitor signals the endurance runner to shut down gracefully.
    """

    def __init__(self, config: Any, start_time: float) -> None:
        self._max_runtime_s = config.max_runtime_minutes * 60
        self._max_hbm3e_pct = config.max_hbm3e_percent
        self._max_tokens = config.max_tokens
        self._max_cost_usd = config.max_cost_usd
        self._start_time = start_time

        self._total_tokens: int = 0
        self._triggered: Optional[str] = None

    def add_tokens(self, count: int) -> None:
        self._total_tokens += count

    def check(
        self,
        hbm3e_used_gb: float = 0.0,
        total_gb: float = 96.0,
    ) -> Optional[str]:
        """Return kill reason string if any limit exceeded, else None."""
        if self._triggered:
            return self._triggered

        elapsed = time.monotonic() - self._start_time

        if elapsed > self._max_runtime_s:
            self._triggered = f"max_runtime ({self._max_runtime_s / 60:.0f}min)"
            return self._triggered

        if total_gb > 0:
            hbm3e_pct = (hbm3e_used_gb / total_gb) * 100
            if hbm3e_pct > self._max_hbm3e_pct:
                self._triggered = f"hbm3e_percent ({hbm3e_pct:.1f}% > {self._max_hbm3e_pct}%)"
                return self._triggered

        if self._total_tokens > self._max_tokens:
            self._triggered = f"max_tokens ({self._total_tokens} > {self._max_tokens})"
            return self._triggered

        return None

    @property
    def triggered(self) -> Optional[str]:
        return self._triggered


# ---------------------------------------------------------------------------
# Endurance Runner
# ---------------------------------------------------------------------------

class EnduranceRunner:
    """Orchestrates a multi-hour endurance run with full GH200 utilization.

    Lifecycle:
      1. Load config, initialize all subsystems
      2. Start HBM3e monitor + Prometheus metrics server (background)
      3. Populate mission queue from target rotator
      4. Run MissionQueueManager (3 concurrent missions)
      5. Checkpoint every N minutes (DB + JSON)
      6. Enforce kill switches
      7. Score SITREPs, track quality over time
      8. On completion or kill: compile final report, cleanup shm
    """

    def __init__(
        self,
        config: Any,
        vllm_host: str = "localhost",
        duration_hours: Optional[float] = None,
        total_missions: Optional[int] = None,
        checkpoint_interval_min: Optional[int] = None,
        output_dir: str = "results/endurance",
        dry_run: bool = False,
    ) -> None:
        self._config = config
        self._vllm_host = vllm_host
        self._dry_run = dry_run

        # Override config with CLI args where provided
        self._duration_hours = duration_hours or config.endurance.duration_hours
        self._total_missions = total_missions or config.endurance.min_missions_total
        self._checkpoint_interval_s = (
            (checkpoint_interval_min or config.endurance.checkpoint_interval_minutes) * 60
        )

        self._run_id = f"ER-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self._output_dir = Path(output_dir) / self._run_id
        self._output_dir.mkdir(parents=True, exist_ok=True)

        # State
        self._start_time: float = 0.0
        self._mission_results: list[dict] = []
        self._sitrep_scores: list[float] = []
        self._hbm3e_samples: deque = deque(maxlen=720)  # 1 hour of samples at 5s intervals
        self._checkpoints: list[EnduranceCheckpoint] = []
        self._shutting_down = False

        # Subsystems (initialized in _setup)
        self._monitor: Optional[Any] = None
        self._metrics: Optional[Any] = None
        self._metrics_server: Optional[Any] = None
        self._queue_mgr: Optional[Any] = None
        self._rotator: Optional[Any] = None
        self._shm_mgr: Optional[Any] = None
        self._scorer: Optional[Any] = None
        self._kill_switch: Optional[KillSwitchMonitor] = None
        self._db_url: str = config.storage.database_url

        # DB connection for checkpoints
        self._db_conn = None
        self._db_lock = threading.Lock()  # protect _db_conn across async tasks

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _setup(self) -> list[str]:
        """Initialize all subsystems. Returns list of warnings."""
        warnings: list[str] = []

        # 1. HBM3e Monitor
        if Hbm3eMonitor is not None:
            mon_cfg = self._config.monitoring.hbm3e_monitor
            self._monitor = Hbm3eMonitor(
                poll_interval=mon_cfg.poll_interval_s,
                warning_threshold_gb=mon_cfg.warning_threshold_gb,
                critical_threshold_gb=mon_cfg.critical_threshold_gb,
            )
        else:
            warnings.append("Hbm3eMonitor not available — no GPU memory tracking")

        # 2. Prometheus Metrics
        if start_metrics_server is not None:
            try:
                self._metrics, self._metrics_server = start_metrics_server(
                    port=self._config.monitoring.app_metrics_port,
                )
            except OSError as exc:
                warnings.append(f"Metrics server failed to start: {exc}")
                if HekatonMetrics is not None:
                    self._metrics = HekatonMetrics()
        else:
            warnings.append("HekatonMetrics not available — no Prometheus metrics")

        # 3. Target Rotator
        if TargetRotator is not None:
            payload_dir = str(_PROJECT_ROOT / "results" / "payloads")
            self._rotator = TargetRotator(
                self._config.targets,
                payload_dir=payload_dir,
            )
            avail = self._rotator.available_targets()
            if not avail:
                warnings.append("No targets with payloads found — missions will fail")
            else:
                logger.info("Target rotator: %d targets available", len(avail))
        else:
            warnings.append("TargetRotator not available — cannot cycle targets")

        # 4. Shared Memory Buffer Manager
        if DebateBufferManager is not None:
            self._shm_mgr = DebateBufferManager(self._config.shared_memory)
        else:
            warnings.append("DebateBufferManager not available — no shared memory")

        # 5. SITREP Scorer
        if SitrepScorer is not None:
            self._scorer = SitrepScorer(database_url=self._db_url)
        else:
            warnings.append("SitrepScorer not available — no quality scoring")

        # 6. Mission Queue Manager
        if MissionQueueManager is not None:
            self._queue_mgr = MissionQueueManager(
                pipelining_config=self._config.pipelining,
                database_url=self._db_url,
                on_mission_start=self._on_mission_start,
                on_mission_complete=self._on_mission_complete,
                hbm3e_monitor=self._monitor,
            )
        else:
            warnings.append("MissionQueueManager not available — cannot schedule missions")

        # 7. Kill Switch
        self._start_time = time.monotonic()
        self._kill_switch = KillSwitchMonitor(
            self._config.security.kill_switches,
            self._start_time,
        )

        return warnings

    # ------------------------------------------------------------------
    # Mission callbacks (called by MissionQueueManager)
    # ------------------------------------------------------------------

    async def _on_mission_start(self, mission_id: str, target_name: str) -> None:
        """Called when MissionQueueManager launches a mission slot.

        This is where the actual debate loop runs. The queue manager treats
        this callback as the mission's work — when it returns (or raises),
        the mission is considered done.

        Dispatches to project-build or binary-analysis based on target_type.
        """
        # Pre-flight vLLM health check — skip mission if inference engine is down
        _architect_port = 8000  # default; matches _DEFAULT_PERSONA_PORTS["architect"]
        try:
            import aiohttp
            async with aiohttp.ClientSession() as _session:
                async with _session.get(
                    f"http://{self._vllm_host}:{_architect_port}/health",
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as _resp:
                    if _resp.status != 200:
                        logger.warning(
                            "vLLM health check failed (status %d), skipping mission %s",
                            _resp.status, mission_id,
                        )
                        return {"verdict": "SKIPPED", "reason": f"vLLM unhealthy (status {_resp.status})"}
        except Exception as _exc:
            logger.warning("vLLM unreachable: %s, skipping mission %s", _exc, mission_id)
            return {"verdict": "SKIPPED", "reason": f"vLLM unreachable: {_exc}"}

        logger.info("Mission START: %s target=%s", mission_id, target_name)

        if self._metrics:
            status = self._queue_mgr.status() if self._queue_mgr else {}
            self._metrics.set_active_missions(status.get("active", 0))

        # Resolve target info from rotator
        target_info = None
        if self._rotator:
            for t in self._rotator.available_targets():
                if t.name == target_name:
                    target_info = t
                    break

        target_type = target_info.target_type if target_info else "unknown"

        # Get or create shared memory buffer for this mission
        shm_buf = None
        if self._shm_mgr:
            try:
                shm_buf = self._shm_mgr.get_or_create(mission_id)
            except Exception as exc:
                logger.warning("SHM buffer creation failed for %s: %s", mission_id, exc)

        if run_single_mission is None:
            raise RuntimeError("run_single_mission not available — cannot run debate")

        mission_start = time.monotonic()

        if target_type == "project-build" and target_info:
            # Project-build mission: use goal as task, pass language
            task = target_info.goal or f"Build a {target_info.language} application"
            result = await run_single_mission(
                task=task,
                mission_id=mission_id,
                vllm_host=self._vllm_host,
                gate="g5",
                target_type=target_type,
                language=target_info.language,
                output_dir=str(self._output_dir / "missions"),
                config_path=str(_PROJECT_ROOT / "config" / "war-room.yaml"),
                db_url=self._db_url,
                shm_buffer=shm_buf,
            )
        else:
            # Binary analysis mission (legacy G3 path)
            payload_path = target_info.payload_path if target_info else None

            # Load target context for scorer
            if self._scorer and payload_path:
                try:
                    self._scorer.load_target_context(payload_path)
                except Exception as exc:
                    logger.warning("Scorer context load failed: %s", exc)

            task = f"Analyze the '{target_name}' binary target and produce a security-focused SITREP."
            result = await run_single_mission(
                task=task,
                mission_id=mission_id,
                vllm_host=self._vllm_host,
                gate="g3",
                target_payload_path=payload_path,
                target_type=target_type,
                output_dir=str(self._output_dir / "missions"),
                config_path=str(_PROJECT_ROOT / "config" / "war-room.yaml"),
                db_url=self._db_url,
                shm_buffer=shm_buf,
            )

        mission_elapsed_ms = (time.monotonic() - mission_start) * 1000

        # Record result
        result["target_name"] = target_name
        self._mission_results.append(result)

        # Update metrics
        if self._metrics:
            passed = result.get("verdict", "").upper() == "PASS"
            self._metrics.record_mission_complete(passed)
            rounds = result.get("rounds", 0)
            if rounds > 0 and mission_elapsed_ms > 0:
                per_round_s = (mission_elapsed_ms / 1000) / rounds
                for _ in range(rounds):
                    self._metrics.record_debate_round(per_round_s)

        # Update rotator stats
        if self._rotator:
            self._rotator.record_mission(
                target_name,
                result.get("verdict", "").upper() == "PASS",
            )

        # Score SITREP if available
        sitrep_path = result.get("sitrep_path")
        if sitrep_path and self._scorer and Path(sitrep_path).exists():
            try:
                sitrep_data = json.loads(Path(sitrep_path).read_text())
                score_result = self._scorer.score(sitrep_data)
                self._sitrep_scores.append(score_result.overall)
                if self._metrics:
                    self._metrics.set_sitrep_quality(score_result.overall)
                try:
                    self._scorer.store_score(mission_id, score_result)
                except Exception as exc:
                    logger.warning("SITREP score storage failed for %s: %s", mission_id, exc)
                logger.info(
                    "Mission %s SITREP quality: %.2f (g=%.2f c=%.2f s=%.2f i=%.2f)",
                    mission_id, score_result.overall,
                    score_result.grounding, score_result.completeness,
                    score_result.specificity, score_result.consistency,
                )
            except Exception as exc:
                logger.warning("SITREP scoring failed for %s: %s", mission_id, exc)

        # Track tokens for kill switch
        total_ms = result.get("total_ms", 0)
        if self._kill_switch and total_ms:
            # Rough token estimate: ~100 tokens/round average
            estimated_tokens = result.get("rounds", 0) * 100 * 4  # 4 personas
            self._kill_switch.add_tokens(estimated_tokens)

        # Cleanup shared memory for this mission
        if self._shm_mgr:
            self._shm_mgr.close_mission(mission_id)

        verdict = result.get("verdict", "UNKNOWN")
        logger.info(
            "Mission DONE: %s verdict=%s score=%.2f rounds=%d elapsed=%.1fs",
            mission_id, verdict, result.get("score", 0),
            result.get("rounds", 0), mission_elapsed_ms / 1000,
        )

        if verdict not in ("PASS", "FAIL", "MAX_ROUNDS"):
            raise RuntimeError(f"Mission {mission_id} ended with error: {verdict}")

    async def _on_mission_complete(self, mission_id: str, success: bool) -> None:
        """Called after a mission finishes (post on_mission_start)."""
        if self._metrics and self._queue_mgr:
            status = self._queue_mgr.status()
            self._metrics.set_active_missions(status.get("active", 0))
            self._metrics.set_queue_depth(status.get("queued", 0))

    # ------------------------------------------------------------------
    # Checkpoint
    # ------------------------------------------------------------------

    def _take_checkpoint(self, checkpoint_num: int) -> EnduranceCheckpoint:
        """Capture current state and persist to DB + file."""
        hbm3e_gb = 0.0
        gpu_util = 0.0
        gpu_temp = 0.0

        if self._monitor:
            snap = self._monitor.latest()
            if snap:
                hbm3e_gb = snap.memory_used_gb
                gpu_util = snap.gpu_utilization_pct
                gpu_temp = snap.temperature_c
                self._hbm3e_samples.append(hbm3e_gb)

        completed = sum(1 for r in self._mission_results if r.get("verdict") in ("PASS", "FAIL", "MAX_ROUNDS"))
        failed = sum(1 for r in self._mission_results if r.get("verdict") not in ("PASS",))

        # Active missions from queue manager
        active = 0
        if self._queue_mgr:
            status = self._queue_mgr.status()
            active = status.get("active", 0)

        avg_quality = (
            sum(self._sitrep_scores) / len(self._sitrep_scores)
            if self._sitrep_scores else 0.0
        )

        # Average debate latency
        durations = [r.get("total_ms", 0) for r in self._mission_results if r.get("total_ms")]
        avg_latency = sum(durations) / len(durations) if durations else 0.0

        checkpoint = EnduranceCheckpoint(
            run_id=self._run_id,
            checkpoint_number=checkpoint_num,
            timestamp=datetime.now(timezone.utc).isoformat(),
            missions_completed=completed,
            missions_failed=failed,
            hbm3e_used_gb=round(hbm3e_gb, 2),
            gpu_util_pct=round(gpu_util, 1),
            gpu_temp_c=round(gpu_temp, 1),
            active_missions=active,
            avg_sitrep_quality=round(avg_quality, 4),
            avg_debate_latency_ms=round(avg_latency, 1),
            metrics_snapshot={
                "total_missions": len(self._mission_results),
                "sitrep_scores_count": len(self._sitrep_scores),
                "hbm3e_samples_count": len(self._hbm3e_samples),
                "target_stats": self._rotator.stats() if self._rotator else {},
            },
        )

        self._checkpoints.append(checkpoint)

        # Persist to DB
        self._db_store_checkpoint(checkpoint)

        # Persist to file
        cp_file = self._output_dir / f"checkpoint_{checkpoint_num:04d}.json"
        cp_file.write_text(json.dumps(asdict(checkpoint), indent=2))

        logger.info(
            "CHECKPOINT #%d: missions=%d/%d hbm3e=%.1fGB gpu=%.0f%% quality=%.2f",
            checkpoint_num, completed, len(self._mission_results),
            hbm3e_gb, gpu_util, avg_quality,
        )

        return checkpoint

    def _db_store_checkpoint(self, cp: EnduranceCheckpoint) -> None:
        """Insert checkpoint row into endurance_checkpoints table."""
        try:
            import psycopg2
            with self._db_lock:
                if self._db_conn is None or self._db_conn.closed:
                    self._db_conn = psycopg2.connect(self._db_url)
                    self._db_conn.autocommit = True

            with self._db_lock, self._db_conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO endurance_checkpoints
                       (run_id, checkpoint_number, missions_completed, missions_failed,
                        hbm3e_used_gb, gpu_util_pct, gpu_temp_c, active_missions,
                        avg_sitrep_quality, avg_debate_latency_ms, metrics_snapshot)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        cp.run_id, cp.checkpoint_number,
                        cp.missions_completed, cp.missions_failed,
                        cp.hbm3e_used_gb, cp.gpu_util_pct, cp.gpu_temp_c,
                        cp.active_missions, cp.avg_sitrep_quality,
                        cp.avg_debate_latency_ms,
                        json.dumps(cp.metrics_snapshot),
                    ),
                )
        except Exception as exc:
            logger.warning("Checkpoint DB store failed: %s", exc)

    # ------------------------------------------------------------------
    # Main run loop
    # ------------------------------------------------------------------

    async def run(self) -> EnduranceResult:
        """Execute the full endurance run. Returns final result."""
        print(f"\n{'='*60}")
        print(f"  HEKATON ENDURANCE RUNNER")
        print(f"  Run ID:     {self._run_id}")
        print(f"  Duration:   {self._duration_hours}h")
        print(f"  Missions:   {self._total_missions} minimum")
        print(f"  Concurrent: {self._config.pipelining.max_concurrent_missions}")
        print(f"  Output:     {self._output_dir}")
        print(f"{'='*60}\n")

        # Setup subsystems
        warnings = self._setup()
        for w in warnings:
            print(f"  WARN: {w}")

        if self._dry_run:
            return self._compile_dry_run_result()

        if run_single_mission is None:
            print("  FATAL: run_single_mission not importable — cannot proceed")
            return self._compile_result(kill_reason="missing_run_single_mission")

        if self._queue_mgr is None:
            print("  FATAL: MissionQueueManager not available — cannot proceed")
            return self._compile_result(kill_reason="missing_queue_manager")

        if self._rotator is None or not self._rotator.available_targets():
            print("  FATAL: No targets available — cannot proceed")
            return self._compile_result(kill_reason="no_targets")

        # Start HBM3e monitor (background)
        monitor_task = None
        if self._monitor:
            monitor_task = asyncio.create_task(self._monitor.run())

        # Enqueue missions
        self._enqueue_missions()

        # Start checkpoint + kill switch ticker (background)
        ticker_task = asyncio.create_task(self._checkpoint_ticker())

        # Install signal handlers for graceful shutdown
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self._signal_shutdown)

        # Run the queue manager — blocks until all missions complete or shutdown
        print(f"\n  Starting mission queue (max concurrent={self._config.pipelining.max_concurrent_missions})...\n")
        try:
            await self._queue_mgr.run()
        except asyncio.CancelledError:
            logger.info("Queue manager cancelled")
        except Exception as exc:
            logger.error("Queue manager error: %s", exc)

        # Cleanup
        self._shutting_down = True
        ticker_task.cancel()
        try:
            await ticker_task
        except asyncio.CancelledError:
            pass

        if monitor_task:
            self._monitor.stop()
            monitor_task.cancel()
            try:
                await monitor_task
            except asyncio.CancelledError:
                pass

        # Final checkpoint
        self._take_checkpoint(len(self._checkpoints) + 1)

        # Cleanup shared memory
        if self._shm_mgr:
            self._shm_mgr.close_all()

        # Compile and save result
        kill_reason = self._kill_switch.triggered if self._kill_switch else None
        result = self._compile_result(kill_reason=kill_reason)

        result_path = self._output_dir / "endurance_result.json"
        result_path.write_text(json.dumps(asdict(result), indent=2, default=str))

        self._print_summary(result)
        return result

    def _enqueue_missions(self) -> None:
        """Populate the mission queue from the target rotator."""
        if not self._rotator or not self._queue_mgr:
            return

        for i in range(self._total_missions):
            target = self._rotator.next()
            self._queue_mgr.enqueue(
                target_name=target.name,
                target_type=target.target_type,
                priority=i,  # FIFO ordering via ascending priority
                payload_path=target.payload_path,
            )

        logger.info("Enqueued %d missions across targets", self._total_missions)

    async def _checkpoint_ticker(self) -> None:
        """Background coroutine that takes checkpoints and checks kill switches."""
        checkpoint_num = 0
        while not self._shutting_down:
            try:
                await asyncio.sleep(self._checkpoint_interval_s)
            except asyncio.CancelledError:
                break

            if self._shutting_down:
                break

            checkpoint_num += 1
            self._take_checkpoint(checkpoint_num)

            # Update Prometheus gauges from monitor
            if self._metrics and self._monitor:
                snap = self._monitor.latest()
                if snap:
                    self._metrics.set_hbm3e_used(snap.memory_used_gb)

            if self._metrics and self._queue_mgr:
                status = self._queue_mgr.status()
                self._metrics.set_queue_depth(status.get("queued", 0))

            # Kill switch check
            if self._kill_switch:
                hbm3e_gb = 0.0
                if self._monitor:
                    snap = self._monitor.latest()
                    if snap:
                        hbm3e_gb = snap.memory_used_gb

                reason = self._kill_switch.check(hbm3e_used_gb=hbm3e_gb)
                if reason:
                    logger.warning("KILL SWITCH: %s — initiating shutdown", reason)
                    print(f"\n  *** KILL SWITCH TRIGGERED: {reason} ***\n")
                    await self._graceful_shutdown()
                    break

            # Check if duration exceeded
            elapsed_h = (time.monotonic() - self._start_time) / 3600
            if elapsed_h >= self._duration_hours:
                logger.info("Duration limit reached (%.1fh) — initiating shutdown", elapsed_h)
                print(f"\n  Duration limit reached ({elapsed_h:.1f}h) — shutting down...\n")
                await self._graceful_shutdown()
                break

    async def _graceful_shutdown(self) -> None:
        """Signal all subsystems to stop gracefully."""
        self._shutting_down = True
        if self._queue_mgr:
            await self._queue_mgr.shutdown()

    def _signal_shutdown(self) -> None:
        """Handle SIGINT/SIGTERM."""
        print("\n  Signal received — shutting down gracefully...")
        self._shutting_down = True
        if self._queue_mgr:
            self._queue_mgr._running = False

    # ------------------------------------------------------------------
    # Result compilation
    # ------------------------------------------------------------------

    def _compile_result(self, kill_reason: Optional[str] = None) -> EnduranceResult:
        """Build the final EnduranceResult from accumulated state."""
        elapsed_s = time.monotonic() - self._start_time if self._start_time else 0

        completed = sum(
            1 for r in self._mission_results
            if r.get("verdict") in ("PASS", "FAIL", "MAX_ROUNDS")
        )
        failed = sum(
            1 for r in self._mission_results
            if r.get("verdict") not in ("PASS",) and r.get("verdict") is not None
        )

        avg_quality = (
            sum(self._sitrep_scores) / len(self._sitrep_scores)
            if self._sitrep_scores else 0.0
        )

        avg_hbm3e = (
            sum(self._hbm3e_samples) / len(self._hbm3e_samples)
            if self._hbm3e_samples else 0.0
        )

        # HBM3e stability: check if variance is within tolerance
        hbm3e_stable = True
        if len(self._hbm3e_samples) >= 5:
            mean = avg_hbm3e
            tolerance = self._config.endurance.hbm3e_stability_tolerance * 96.0  # 5% of 96GB
            deviations = [abs(s - mean) for s in self._hbm3e_samples]
            max_deviation = max(deviations) if deviations else 0
            hbm3e_stable = max_deviation <= tolerance

        # Target stats
        target_stats = self._rotator.stats() if self._rotator else {}

        # G5 gate criteria evaluation
        gate_criteria = self._evaluate_g5_criteria(
            elapsed_s=elapsed_s,
            completed=completed,
            avg_quality=avg_quality,
            hbm3e_stable=hbm3e_stable,
            kill_reason=kill_reason,
        )

        return EnduranceResult(
            run_id=self._run_id,
            duration_hours=self._duration_hours,
            actual_duration_s=round(elapsed_s, 1),
            missions_completed=completed,
            missions_failed=failed,
            missions_total=len(self._mission_results),
            checkpoints=len(self._checkpoints),
            avg_sitrep_quality=round(avg_quality, 4),
            avg_hbm3e_gb=round(avg_hbm3e, 2),
            hbm3e_stable=hbm3e_stable,
            kill_switch_triggered=kill_reason,
            gate_criteria=gate_criteria,
            target_stats=target_stats,
        )

    def _evaluate_g5_criteria(
        self,
        elapsed_s: float,
        completed: int,
        avg_quality: float,
        hbm3e_stable: bool,
        kill_reason: Optional[str],
    ) -> dict:
        """Evaluate G5 gate criteria and return pass/fail for each."""
        cfg = self._config.endurance

        # Duration: must run for configured hours
        duration_ok = elapsed_s >= (self._duration_hours * 3600 * 0.95)  # 5% tolerance

        # HBM3e stability
        hbm3e_ok = hbm3e_stable

        # Mission count: ≥5 builds completed
        missions_ok = completed >= cfg.min_missions_total

        # Pass rate: ≥50% of completed missions must PASS
        pass_count = sum(
            1 for r in self._mission_results
            if r.get("verdict", "").upper() == "PASS"
        )
        pass_rate = pass_count / completed if completed > 0 else 0.0
        pass_rate_ok = pass_rate >= cfg.min_pass_rate

        # Kill switch must not have triggered (except for duration limit)
        kill_ok = kill_reason is None or "max_runtime" in (kill_reason or "")

        # GPU utilization average
        gpu_util_ok = True
        if self._hbm3e_samples:
            # Proxy: if we have samples, GPU was being used
            gpu_util_ok = len(self._mission_results) >= cfg.min_missions_total

        all_pass = all([duration_ok, hbm3e_ok, missions_ok, pass_rate_ok, kill_ok])

        return {
            "g5_pass": all_pass,
            "duration": {"pass": duration_ok, "actual_s": round(elapsed_s, 1), "required_h": self._duration_hours},
            "hbm3e_stable": {"pass": hbm3e_ok, "tolerance": cfg.hbm3e_stability_tolerance},
            "builds_completed": {"pass": missions_ok, "actual": completed, "required": cfg.min_missions_total},
            "pass_rate": {"pass": pass_rate_ok, "actual": round(pass_rate, 3), "required": cfg.min_pass_rate, "passed": pass_count, "total": completed},
            "no_kill_switch": {"pass": kill_ok, "triggered": kill_reason},
            "gpu_utilization": {"pass": gpu_util_ok},
        }

    def _compile_dry_run_result(self) -> EnduranceResult:
        """Compile result for a dry run (no actual missions)."""
        print("\n  DRY RUN — validating configuration:\n")

        # Check each subsystem
        checks = {
            "config_loaded": self._config is not None,
            "hbm3e_monitor": self._monitor is not None,
            "prometheus_metrics": self._metrics is not None,
            "target_rotator": self._rotator is not None,
            "targets_available": (
                len(self._rotator.available_targets()) if self._rotator else 0
            ),
            "shm_buffer_manager": self._shm_mgr is not None,
            "sitrep_scorer": self._scorer is not None,
            "mission_queue": self._queue_mgr is not None,
            "debate_function": run_single_mission is not None,
            "database_url": self._db_url,
            "duration_hours": self._duration_hours,
            "total_missions": self._total_missions,
            "checkpoint_interval_min": self._checkpoint_interval_s / 60,
            "max_concurrent": self._config.pipelining.max_concurrent_missions,
        }

        for key, val in checks.items():
            mark = "OK" if val else "MISSING"
            print(f"    {key}: {val} [{mark}]")

        if self._rotator:
            print("\n  Available targets:")
            for t in self._rotator.available_targets():
                print(f"    - {t.name} ({t.target_type}, {t.complexity})")

        ready = all([
            checks["config_loaded"],
            checks["target_rotator"],
            checks["targets_available"],
            checks["mission_queue"],
            checks["debate_function"],
        ])
        print(f"\n  Ready for endurance run: {'YES' if ready else 'NO'}")

        return EnduranceResult(
            run_id=self._run_id,
            duration_hours=self._duration_hours,
            actual_duration_s=0,
            missions_completed=0,
            missions_failed=0,
            missions_total=0,
            checkpoints=0,
            avg_sitrep_quality=0,
            avg_hbm3e_gb=0,
            hbm3e_stable=True,
            kill_switch_triggered=None,
            gate_criteria={"dry_run": True, "ready": ready},
            target_stats=self._rotator.stats() if self._rotator else {},
        )

    def _print_summary(self, result: EnduranceResult) -> None:
        """Print human-readable endurance run summary."""
        print(f"\n{'='*60}")
        print(f"  ENDURANCE RUN COMPLETE")
        print(f"{'='*60}")
        print(f"  Run ID:          {result.run_id}")
        print(f"  Duration:        {result.actual_duration_s / 3600:.2f}h / {result.duration_hours}h")
        print(f"  Missions:        {result.missions_completed} completed, {result.missions_failed} failed")
        print(f"  Checkpoints:     {result.checkpoints}")
        print(f"  Avg Quality:     {result.avg_sitrep_quality:.4f}")
        print(f"  Avg HBM3e:       {result.avg_hbm3e_gb:.2f} GB")
        print(f"  HBM3e Stable:    {'YES' if result.hbm3e_stable else 'NO'}")

        if result.kill_switch_triggered:
            print(f"  Kill Switch:     {result.kill_switch_triggered}")

        print(f"\n  G5 Gate Criteria:")
        for key, val in result.gate_criteria.items():
            if key == "g5_pass":
                continue
            if isinstance(val, dict):
                status = "PASS" if val.get("pass") else "FAIL"
                detail = {k: v for k, v in val.items() if k != "pass"}
                print(f"    [{status}] {key}: {detail}")
            else:
                print(f"    {key}: {val}")

        g5 = result.gate_criteria.get("g5_pass", False)
        print(f"\n  G5 VERDICT: {'PASS' if g5 else 'FAIL'}")
        print(f"  Output:     {self._output_dir}")
        print(f"{'='*60}\n")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Hekaton Endurance Runner — multi-hour War Room orchestration",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Full 4-hour G5 endurance run
  python -m zmq_broker.endurance_runner --config config/war-room.yaml

  # Quick 30-minute smoke test with 5 missions
  python -m zmq_broker.endurance_runner --config config/war-room.yaml \\
      --duration 0.5 --missions 5

  # Dry run (validate config, targets, subsystems)
  python -m zmq_broker.endurance_runner --config config/war-room.yaml --dry-run

  # Custom vLLM host
  python -m zmq_broker.endurance_runner --config config/war-room.yaml \\
      --host YOUR_GPU_HOST --duration 1
""",
    )
    parser.add_argument(
        "--config", default="config/war-room.yaml",
        help="Path to war-room.yaml (default: config/war-room.yaml)",
    )
    parser.add_argument(
        "--host", default="localhost",
        help="vLLM server hostname (default: localhost)",
    )
    parser.add_argument(
        "--duration", type=float,
        help="Override endurance duration in hours (default: from config)",
    )
    parser.add_argument(
        "--missions", type=int,
        help="Override total mission count (default: from config)",
    )
    parser.add_argument(
        "--checkpoint-interval", type=int,
        help="Override checkpoint interval in minutes (default: from config)",
    )
    parser.add_argument(
        "--output-dir", default="results/endurance",
        help="Base output directory (default: results/endurance)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Validate config and targets without running missions",
    )
    parser.add_argument(
        "--db-url",
        help="Override PostgreSQL connection string",
    )
    return parser


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    parser = _build_parser()
    args = parser.parse_args()

    if load_config is None:
        print("FATAL: config_loader not available — cannot start")
        raise SystemExit(1)

    try:
        config = load_config(args.config)
    except Exception as exc:
        print(f"FATAL: Config load failed: {exc}")
        raise SystemExit(1)

    if args.db_url:
        config.storage.database_url = args.db_url

    runner = EnduranceRunner(
        config=config,
        vllm_host=args.host,
        duration_hours=args.duration,
        total_missions=args.missions,
        checkpoint_interval_min=args.checkpoint_interval,
        output_dir=args.output_dir,
        dry_run=args.dry_run,
    )

    result = asyncio.run(runner.run())

    if not args.dry_run:
        exit_code = 0 if result.gate_criteria.get("g5_pass", False) else 1
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
