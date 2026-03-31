#!/usr/bin/env python3
"""HBM3e Memory Monitor for GH200 War Room.

Polls nvidia-smi for GPU memory usage and temperature. Emits structured
JSON-line logs and triggers callbacks when thresholds are crossed.

Designed to run on Grace CPU core 64, NUMA node 0 (LPDDR5X).

Usage:
    # Standalone
    numactl --cpunodebind=0 --membind=0 --physcpubind=64 \
        python -m monitoring.hbm3e_monitor

    # As library (imported by endurance_runner)
    from monitoring.hbm3e_monitor import Hbm3eMonitor
    monitor = Hbm3eMonitor(poll_interval=5)
    asyncio.create_task(monitor.run())
"""

import asyncio
import json
import os
import random
import shutil
import struct
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional


@dataclass
class GpuSnapshot:
    """Single GPU telemetry sample."""

    timestamp: float  # time.time()
    memory_used_mib: float
    memory_free_mib: float
    memory_total_mib: float
    gpu_utilization_pct: float
    temperature_c: float
    power_watts: float

    @property
    def memory_used_gb(self) -> float:
        return self.memory_used_mib / 1024

    @property
    def memory_free_gb(self) -> float:
        return self.memory_free_mib / 1024

    @property
    def memory_total_gb(self) -> float:
        return self.memory_total_mib / 1024

    @property
    def memory_utilization_pct(self) -> float:
        if self.memory_total_mib <= 0:
            return 0.0
        return self.memory_used_mib / self.memory_total_mib * 100


# Maximum history entries (1 hour at 5s interval)
_MAX_HISTORY = 720


class Hbm3eMonitor:
    """Async HBM3e memory monitor with threshold alerting.

    Polls nvidia-smi (or generates mock data on non-GPU machines) and
    maintains a bounded history of snapshots.
    """

    def __init__(
        self,
        poll_interval: int = 5,
        warning_threshold_gb: float = 90.0,
        critical_threshold_gb: float = 94.0,
        on_warning: Optional[Callable] = None,
        on_critical: Optional[Callable] = None,
    ):
        self.poll_interval = poll_interval
        self.warning_threshold_gb = warning_threshold_gb
        self.critical_threshold_gb = critical_threshold_gb
        self.on_warning = on_warning
        self.on_critical = on_critical

        self._history: deque[GpuSnapshot] = deque(maxlen=_MAX_HISTORY)
        self._latest: Optional[GpuSnapshot] = None
        self._running = False
        self._has_nvidia_smi = shutil.which("nvidia-smi") is not None
        self._mock_start = time.time()

    def latest(self) -> Optional[GpuSnapshot]:
        """Return last snapshot (thread-safe via GIL attribute assignment)."""
        return self._latest

    def history(self, n: int = 60) -> list[GpuSnapshot]:
        """Return last N snapshots."""
        items = list(self._history)
        return items[-n:]

    def stop(self):
        """Signal the monitor to stop."""
        self._running = False

    async def run(self):
        """Main polling loop. Never raises — catches all exceptions."""
        self._running = True
        while self._running:
            try:
                snapshot = await self._poll_once()
                if snapshot:
                    self._latest = snapshot
                    self._history.append(snapshot)
            except Exception as e:
                ts = datetime.now(timezone.utc).isoformat()
                print(
                    json.dumps(
                        {"ts": ts, "type": "hbm3e", "level": "ERROR", "error": str(e)}
                    )
                )
            try:
                await asyncio.sleep(self.poll_interval)
            except asyncio.CancelledError:
                self._running = False
                break

    async def _poll_once(self) -> Optional[GpuSnapshot]:
        """Poll nvidia-smi or generate mock data. Returns snapshot."""
        if self._has_nvidia_smi:
            return await self._poll_real()
        return self._poll_mock()

    async def _poll_real(self) -> Optional[GpuSnapshot]:
        """Run nvidia-smi and parse CSV output."""
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi",
            "--query-gpu=memory.used,memory.free,memory.total,"
            "utilization.gpu,temperature.gpu,power.draw",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        line = stdout.decode().strip()
        if not line:
            return None

        # Parse "used, free, total, util, temp, power"
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            return None

        def _float(s: str) -> float:
            try:
                return float(s)
            except (ValueError, TypeError):
                return 0.0

        snapshot = GpuSnapshot(
            timestamp=time.time(),
            memory_used_mib=_float(parts[0]),
            memory_free_mib=_float(parts[1]),
            memory_total_mib=_float(parts[2]),
            gpu_utilization_pct=_float(parts[3]),
            temperature_c=_float(parts[4]),
            power_watts=_float(parts[5]),
        )

        self._emit_log(snapshot)
        await self._check_thresholds(snapshot)
        return snapshot

    def _poll_mock(self) -> GpuSnapshot:
        """Generate synthetic data for local dev without GPU.

        Simulates memory gradually increasing from 77GB to 82GB over 10 min
        with ±0.5GB noise.
        """
        elapsed = time.time() - self._mock_start
        # Ramp from 77 to 82 GB over 600s, then plateau
        progress = min(elapsed / 600.0, 1.0)
        base_gb = 77.0 + (5.0 * progress)
        noise = random.uniform(-0.5, 0.5)
        used_gb = base_gb + noise

        total_mib = 96.0 * 1024
        used_mib = used_gb * 1024
        free_mib = total_mib - used_mib

        # Mock GPU util ramps from 25% to 65%
        gpu_util = 25.0 + (40.0 * progress) + random.uniform(-5, 5)
        temp = 55.0 + (20.0 * progress) + random.uniform(-2, 2)
        power = 300.0 + (150.0 * progress) + random.uniform(-10, 10)

        snapshot = GpuSnapshot(
            timestamp=time.time(),
            memory_used_mib=used_mib,
            memory_free_mib=free_mib,
            memory_total_mib=total_mib,
            gpu_utilization_pct=max(0, min(100, gpu_util)),
            temperature_c=max(30, min(90, temp)),
            power_watts=max(100, min(700, power)),
        )

        self._emit_log(snapshot)
        # Note: don't await in sync mock — thresholds checked synchronously
        if snapshot.memory_used_gb >= self.critical_threshold_gb:
            if self.on_critical:
                self.on_critical(snapshot)
        elif snapshot.memory_used_gb >= self.warning_threshold_gb:
            if self.on_warning:
                self.on_warning(snapshot)

        return snapshot

    def _emit_log(self, snap: GpuSnapshot):
        """Print structured JSON log line."""
        if snap.memory_used_gb >= self.critical_threshold_gb:
            level = "CRITICAL"
        elif snap.memory_used_gb >= self.warning_threshold_gb:
            level = "WARNING"
        else:
            level = "OK"

        ts = datetime.now(timezone.utc).isoformat()
        line = json.dumps({
            "ts": ts,
            "type": "hbm3e",
            "used_gb": round(snap.memory_used_gb, 2),
            "free_gb": round(snap.memory_free_gb, 2),
            "total_gb": round(snap.memory_total_gb, 2),
            "util_pct": round(snap.gpu_utilization_pct, 1),
            "temp_c": round(snap.temperature_c, 1),
            "power_w": round(snap.power_watts, 1),
            "level": level,
            "mock": not self._has_nvidia_smi,
        })
        print(line)

    async def _check_thresholds(self, snap: GpuSnapshot):
        """Fire callbacks when thresholds crossed."""
        if snap.memory_used_gb >= self.critical_threshold_gb:
            if self.on_critical:
                try:
                    result = self.on_critical(snap)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    pass
        elif snap.memory_used_gb >= self.warning_threshold_gb:
            if self.on_warning:
                try:
                    result = self.on_warning(snap)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    pass


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="HBM3e Memory Monitor for GH200 War Room"
    )
    parser.add_argument("--interval", type=int, default=5,
                        help="Poll interval in seconds")
    parser.add_argument("--warning", type=float, default=90.0,
                        help="Warning threshold in GB")
    parser.add_argument("--critical", type=float, default=94.0,
                        help="Critical threshold in GB")
    args = parser.parse_args()

    monitor = Hbm3eMonitor(
        poll_interval=args.interval,
        warning_threshold_gb=args.warning,
        critical_threshold_gb=args.critical,
    )

    print(f"HBM3e Monitor starting (interval={args.interval}s, "
          f"warn={args.warning}GB, crit={args.critical}GB, "
          f"mock={not monitor._has_nvidia_smi})")

    try:
        asyncio.run(monitor.run())
    except KeyboardInterrupt:
        monitor.stop()
        print("\nMonitor stopped.")
