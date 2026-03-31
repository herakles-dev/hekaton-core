#!/usr/bin/env python3
"""Generate DCGM-Exporter docker run command for GH200 deployment.

DCGM-Exporter is an NVIDIA-maintained container that exposes 25+ GPU telemetry
metrics on port 9400 in Prometheus text format. This helper:

  - Generates the correct docker run invocation for the GH200 War Room
    (ARM64, SYS_ADMIN, Grace CPU core 65, port 9400).
  - Provides a health-check that parses the live /metrics response.

Usage:
    # Print docker command
    python -m monitoring.dcgm_launcher

    # Check if a running DCGM instance is healthy
    python -m monitoring.dcgm_launcher --check

    # Override defaults
    python -m monitoring.dcgm_launcher --port 9400 --cpuset 65
"""


def generate_dcgm_command(
    port: int = 9400,
    cpuset: str = "65",
    image: str = "nvcr.io/nvidia/k8s/dcgm-exporter:4.5.2-4.8.1-distroless",
) -> str:
    """
    Return the docker run command string for DCGM-Exporter on GH200.

    Args:
        port:    Host port to bind the Prometheus /metrics endpoint.
        cpuset:  Grace CPU core(s) to pin DCGM to (core 65 per research/32).
        image:   DCGM-Exporter container image (ARM64 multi-arch distroless).

    Returns:
        A single-line docker run command string, ready to execute in a shell.
    """
    return (
        f"docker run -d --name hekaton-dcgm "
        f"--gpus all --cap-add SYS_ADMIN "
        f"--cpuset-cpus={cpuset} "
        f"-p {port}:{port} "
        f"{image}"
    )


def check_dcgm_health(port: int = 9400) -> dict:
    """
    Check if DCGM-Exporter is running and returning well-formed Prometheus metrics.

    Performs a synchronous HTTP GET to http://localhost:{port}/metrics and
    counts non-comment, non-empty lines as a proxy for live metric delivery.

    Returns a dict with keys:
        healthy (bool)       — True if metrics were successfully retrieved.
        metric_count (int)   — Number of data lines returned (healthy only).
        port (int)           — Port that was checked.
        error (str)          — Error description (unhealthy only).
    """
    import urllib.request

    url = f"http://localhost:{port}/metrics"
    try:
        resp = urllib.request.urlopen(url, timeout=5)
        body = resp.read().decode("utf-8", errors="replace")
        metric_count = sum(
            1
            for line in body.splitlines()
            if line.strip() and not line.startswith("#")
        )
        return {"healthy": True, "metric_count": metric_count, "port": port}
    except Exception as exc:
        return {"healthy": False, "error": str(exc), "port": port}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(
        description="DCGM-Exporter launcher / health-check helper for GH200"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=9400,
        help="DCGM-Exporter port (default: 9400)",
    )
    parser.add_argument(
        "--cpuset",
        default="65",
        help="Grace CPU core(s) for DCGM container (default: 65)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Health-check a running DCGM instance instead of printing a launch command",
    )
    args = parser.parse_args()

    if args.check:
        result = check_dcgm_health(args.port)
        print(json.dumps(result, indent=2))
    else:
        print(generate_dcgm_command(args.port, args.cpuset))
