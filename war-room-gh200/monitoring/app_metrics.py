#!/usr/bin/env python3
"""
Hekaton Application Metrics — Prometheus exporter for War Room telemetry.

Complements DCGM-Exporter (GPU hardware metrics on :9400) with application-level
metrics: debate rounds, mission throughput, SITREP quality, queue depth, etc.

Runs on Grace CPU core 66 (LPDDR5X), not touching HBM3e.

Usage:
    numactl --cpunodebind=0 --membind=0 --physcpubind=66 \
        python -m monitoring.app_metrics --port 9401
"""

import time
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from dataclasses import dataclass, field
from typing import Optional


# Histogram bucket boundaries in seconds.
_DEBATE_LATENCY_BUCKETS = [5.0, 10.0, 30.0, 60.0]


@dataclass
class _DebateHistogram:
    """Accumulates debate round latencies for Prometheus histogram output."""

    # Cumulative counts per bucket (each bucket is a le= upper bound).
    bucket_counts: list = field(default_factory=lambda: [0] * len(_DEBATE_LATENCY_BUCKETS))
    inf_count: int = 0   # count for le="+Inf" (all observations)
    total_sum: float = 0.0
    total_count: int = 0

    def record(self, latency_seconds: float) -> None:
        self.total_sum += latency_seconds
        self.total_count += 1
        self.inf_count += 1
        # Increment only the single smallest matching bucket.
        # The renderer performs cumulative summation for Prometheus output.
        for i, le in enumerate(_DEBATE_LATENCY_BUCKETS):
            if latency_seconds <= le:
                self.bucket_counts[i] += 1
                return
        # Observation exceeds the largest finite bucket — counted in +Inf only.


class HekatonMetrics:
    """
    Singleton that holds all Hekaton application metric state.

    All public methods are thread-safe via a single lock.
    """

    _instance: Optional["HekatonMetrics"] = None
    _lock: threading.Lock = threading.Lock()

    def __new__(cls) -> "HekatonMetrics":
        # Double-checked locking for singleton construction.
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    instance = super().__new__(cls)
                    instance._init()
                    cls._instance = instance
        return cls._instance

    def _init(self) -> None:
        """Called once during singleton construction."""
        self._mu = threading.Lock()
        self._start_time = time.time()

        # Counters (monotonically increasing integers / floats).
        self._missions_pass: int = 0
        self._missions_fail: int = 0
        self._debate_rounds_total: int = 0

        # Gauges (can go up or down).
        self._active_missions: int = 0
        self._sitrep_quality: float = 0.0
        self._queue_depth: int = 0
        self._hbm3e_used_gb: float = 0.0

        # Histogram for debate round latency.
        self._debate_histogram = _DebateHistogram()

    # ------------------------------------------------------------------
    # Public update API (all thread-safe)
    # ------------------------------------------------------------------

    def record_mission_complete(self, passed: bool) -> None:
        """Increment hekaton_missions_total{status="pass"|"fail"}."""
        with self._mu:
            if passed:
                self._missions_pass += 1
            else:
                self._missions_fail += 1

    def set_active_missions(self, count: int) -> None:
        """Set hekaton_active_missions gauge."""
        with self._mu:
            self._active_missions = count

    def record_debate_round(self, latency_seconds: float) -> None:
        """Increment debate rounds counter and update latency histogram."""
        with self._mu:
            self._debate_rounds_total += 1
            self._debate_histogram.record(latency_seconds)

    def set_sitrep_quality(self, score: float) -> None:
        """Set hekaton_sitrep_quality_score gauge (expected range 0.0–1.0)."""
        with self._mu:
            self._sitrep_quality = score

    def set_queue_depth(self, depth: int) -> None:
        """Set hekaton_queue_depth gauge."""
        with self._mu:
            self._queue_depth = depth

    def set_hbm3e_used(self, gb: float) -> None:
        """Set hekaton_hbm3e_used_gb gauge (sourced from hbm3e_monitor)."""
        with self._mu:
            self._hbm3e_used_gb = gb

    # ------------------------------------------------------------------
    # Prometheus text exposition
    # ------------------------------------------------------------------

    def format_prometheus(self) -> str:
        """
        Render all metrics in Prometheus text exposition format (version 0.0.4).

        Returns a UTF-8-compatible string ending with a trailing newline.
        """
        with self._mu:
            # Snapshot all state under lock so the output is consistent.
            missions_pass = self._missions_pass
            missions_fail = self._missions_fail
            active_missions = self._active_missions
            debate_rounds_total = self._debate_rounds_total
            sitrep_quality = self._sitrep_quality
            queue_depth = self._queue_depth
            hbm3e_used_gb = self._hbm3e_used_gb
            hist = self._debate_histogram
            hist_buckets = list(hist.bucket_counts)
            hist_inf = hist.inf_count
            hist_sum = hist.total_sum
            hist_count = hist.total_count
            uptime = time.time() - self._start_time

        lines: list[str] = []

        # --- hekaton_missions_total (counter) ---
        lines += [
            "# HELP hekaton_missions_total Total missions completed",
            "# TYPE hekaton_missions_total counter",
            f'hekaton_missions_total{{status="pass"}} {missions_pass}',
            f'hekaton_missions_total{{status="fail"}} {missions_fail}',
        ]

        # --- hekaton_active_missions (gauge) ---
        lines += [
            "# HELP hekaton_active_missions Currently running missions",
            "# TYPE hekaton_active_missions gauge",
            f"hekaton_active_missions {active_missions}",
        ]

        # --- hekaton_debate_rounds_total (counter) ---
        lines += [
            "# HELP hekaton_debate_rounds_total Total debate rounds across all missions",
            "# TYPE hekaton_debate_rounds_total counter",
            f"hekaton_debate_rounds_total {debate_rounds_total}",
        ]

        # --- hekaton_debate_latency_seconds (histogram) ---
        lines += [
            "# HELP hekaton_debate_latency_seconds Debate round latency histogram",
            "# TYPE hekaton_debate_latency_seconds histogram",
        ]
        # Prometheus histograms must be cumulative (each le= bucket includes all
        # observations up to that boundary).  bucket_counts stores per-bucket
        # incremental values; we accumulate here for the wire format.
        cumulative = 0
        for i, le in enumerate(_DEBATE_LATENCY_BUCKETS):
            cumulative += hist_buckets[i]
            lines.append(
                f'hekaton_debate_latency_seconds_bucket{{le="{int(le)}"}} {cumulative}'
            )
        lines += [
            f'hekaton_debate_latency_seconds_bucket{{le="+Inf"}} {hist_inf}',
            f"hekaton_debate_latency_seconds_sum {hist_sum}",
            f"hekaton_debate_latency_seconds_count {hist_count}",
        ]

        # --- hekaton_sitrep_quality_score (gauge) ---
        lines += [
            "# HELP hekaton_sitrep_quality_score Latest SITREP quality (0-1)",
            "# TYPE hekaton_sitrep_quality_score gauge",
            f"hekaton_sitrep_quality_score {sitrep_quality}",
        ]

        # --- hekaton_queue_depth (gauge) ---
        lines += [
            "# HELP hekaton_queue_depth Current mission queue depth",
            "# TYPE hekaton_queue_depth gauge",
            f"hekaton_queue_depth {queue_depth}",
        ]

        # --- hekaton_hbm3e_used_gb (gauge) ---
        lines += [
            "# HELP hekaton_hbm3e_used_gb HBM3e usage from app monitor",
            "# TYPE hekaton_hbm3e_used_gb gauge",
            f"hekaton_hbm3e_used_gb {hbm3e_used_gb}",
        ]

        # --- hekaton_uptime_seconds (gauge) ---
        lines += [
            "# HELP hekaton_uptime_seconds Seconds since metrics server started",
            "# TYPE hekaton_uptime_seconds gauge",
            f"hekaton_uptime_seconds {uptime:.1f}",
        ]

        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------


class MetricsHandler(BaseHTTPRequestHandler):
    """Minimal HTTP handler that serves /metrics in Prometheus text format."""

    metrics: HekatonMetrics = None  # Set by start_metrics_server before use.

    def do_GET(self) -> None:
        if self.path == "/metrics":
            body = self.metrics.format_prometheus().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args) -> None:  # noqa: A002
        pass  # Suppress per-request logging noise.


def start_metrics_server(
    port: int = 9401,
) -> tuple["HekatonMetrics", HTTPServer]:
    """
    Start the Prometheus metrics HTTP server on *port* in a daemon thread.

    Returns the (HekatonMetrics singleton, HTTPServer) so the caller can
    record metrics and, if needed, shut the server down cleanly.

    The daemon thread means the server exits automatically when the main
    process terminates — no explicit cleanup required for normal shutdown.
    """
    metrics = HekatonMetrics()

    # Wire the singleton into the handler class before creating the server.
    MetricsHandler.metrics = metrics

    server = HTTPServer(("", port), MetricsHandler)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    return metrics, server


# ---------------------------------------------------------------------------
# Standalone entry point
# ---------------------------------------------------------------------------


def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        description="Hekaton application metrics exporter"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=9401,
        help="Port to expose /metrics on (default: 9401)",
    )
    args = parser.parse_args()

    metrics, _server = start_metrics_server(port=args.port)

    print(f"[app_metrics] Prometheus metrics server listening on :{args.port}/metrics")
    print("[app_metrics] Grace CPU core 66 | LPDDR5X | no HBM3e touch")

    # Keep the main thread alive — daemon thread handles requests.
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        print("[app_metrics] Shutting down.")


if __name__ == "__main__":
    _main()
