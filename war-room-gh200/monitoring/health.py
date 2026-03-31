"""Unified health endpoint for Hekaton War Room.

Aggregates component health into a single HTTP GET /health response.
Components: PostgreSQL, vLLM models, ZMQ broker, metrics server, HBM3e.

Track 2 — Observability Sprint 22.
"""

from __future__ import annotations

import json
import logging
import socket
import subprocess
import threading
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Optional

logger = logging.getLogger(__name__)


def _check_postgres(database_url: str) -> dict:
    """Check PostgreSQL connectivity."""
    try:
        import psycopg2
        conn = psycopg2.connect(database_url, connect_timeout=3)
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM missions")
            count = cur.fetchone()[0]
        conn.close()
        return {"status": "ok", "missions": count}
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:200]}


def _check_vllm(ports: list[int], host: str = "localhost") -> dict:
    """Check vLLM model endpoints."""
    results = {}
    for port in ports:
        try:
            import urllib.request
            req = urllib.request.Request(
                f"http://{host}:{port}/health",
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                results[port] = {"status": "ok", "code": resp.status}
        except Exception as exc:
            results[port] = {"status": "error", "error": str(exc)[:100]}
    return results


def _check_gpu() -> dict:
    """Check GPU status via nvidia-smi."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            return {"status": "error", "error": result.stderr[:200]}
        parts = result.stdout.strip().split(", ")
        if len(parts) >= 4:
            used_mb, total_mb = int(parts[0]), int(parts[1])
            return {
                "status": "ok",
                "memory_used_gb": round(used_mb / 1024, 1),
                "memory_total_gb": round(total_mb / 1024, 1),
                "memory_pct": round(used_mb / total_mb * 100, 1) if total_mb > 0 else 0,
                "gpu_util_pct": int(parts[2]),
                "temp_c": int(parts[3]),
            }
        return {"status": "ok", "raw": result.stdout.strip()}
    except FileNotFoundError:
        return {"status": "unavailable", "error": "nvidia-smi not found"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:200]}


def _check_port(port: int, host: str = "localhost") -> bool:
    """Check if a port is listening."""
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except (ConnectionRefusedError, TimeoutError, OSError):
        return False


def get_health(
    database_url: str = "postgresql://hekaton@localhost:5470/hekaton",
    vllm_ports: Optional[list[int]] = None,
    vllm_host: str = "localhost",
) -> dict:
    """Get aggregated health status.

    Returns:
        Dict with component health and overall status.
    """
    if vllm_ports is None:
        vllm_ports = [8000, 8001, 8002]

    health = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "components": {},
        "overall": "ok",
    }

    # PostgreSQL
    health["components"]["postgres"] = _check_postgres(database_url)

    # vLLM models
    health["components"]["vllm"] = _check_vllm(vllm_ports, vllm_host)

    # GPU
    health["components"]["gpu"] = _check_gpu()

    # Metrics server
    health["components"]["metrics"] = {
        "status": "ok" if _check_port(9401) else "down",
        "port": 9401,
    }

    # DCGM exporter
    health["components"]["dcgm"] = {
        "status": "ok" if _check_port(9400) else "down",
        "port": 9400,
    }

    # Determine overall status
    errors = []
    for name, comp in health["components"].items():
        if isinstance(comp, dict):
            status = comp.get("status", "unknown")
            if status == "error":
                errors.append(name)
            elif isinstance(comp, dict) and any(
                v.get("status") == "error" for v in comp.values() if isinstance(v, dict)
            ):
                errors.append(name)

    if errors:
        health["overall"] = "degraded"
        health["errors"] = errors

    return health


class HealthHandler(BaseHTTPRequestHandler):
    """HTTP handler for /health endpoint."""

    database_url = "postgresql://hekaton@localhost:5470/hekaton"
    vllm_ports = [8000, 8001, 8002]
    vllm_host = "localhost"

    def do_GET(self):
        if self.path == "/health" or self.path == "/":
            health = get_health(
                database_url=self.database_url,
                vllm_ports=self.vllm_ports,
                vllm_host=self.vllm_host,
            )
            status = 200 if health["overall"] == "ok" else 503
            body = json.dumps(health, indent=2).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        # Suppress default HTTP logging
        pass


def start_health_server(
    port: int = 9402,
    database_url: str = "postgresql://hekaton@localhost:5470/hekaton",
    vllm_ports: Optional[list[int]] = None,
    vllm_host: str = "localhost",
) -> HTTPServer:
    """Start the health check HTTP server in a daemon thread.

    Args:
        port: Port to listen on (default 9402).
        database_url: PostgreSQL connection string.
        vllm_ports: vLLM API ports to check.
        vllm_host: vLLM host.

    Returns:
        The HTTPServer instance.
    """
    HealthHandler.database_url = database_url
    HealthHandler.vllm_ports = vllm_ports or [8000, 8001, 8002]
    HealthHandler.vllm_host = vllm_host

    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health endpoint started on :%d", port)
    return server
