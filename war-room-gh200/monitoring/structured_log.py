"""Structured JSON logging with mission_id correlation.

Replaces ad-hoc logging across all War Room modules with a unified
JSON format that includes correlation IDs for tracing events across
the debate loop.

Track 2 — Observability Sprint 22.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Optional


# Thread-local storage for correlation context
_context = threading.local()


def set_mission_context(
    mission_id: Optional[str] = None,
    persona: Optional[str] = None,
    round_number: Optional[int] = None,
    gate: Optional[str] = None,
) -> None:
    """Set correlation context for the current thread.

    All subsequent log messages on this thread will include these fields.
    """
    if mission_id is not None:
        _context.mission_id = mission_id
    if persona is not None:
        _context.persona = persona
    if round_number is not None:
        _context.round_number = round_number
    if gate is not None:
        _context.gate = gate


def clear_mission_context() -> None:
    """Clear all correlation context."""
    for attr in ("mission_id", "persona", "round_number", "gate"):
        if hasattr(_context, attr):
            delattr(_context, attr)


def get_mission_context() -> dict:
    """Get current correlation context."""
    ctx = {}
    for attr in ("mission_id", "persona", "round_number", "gate"):
        val = getattr(_context, attr, None)
        if val is not None:
            ctx[attr] = val
    return ctx


class JSONFormatter(logging.Formatter):
    """JSON log formatter with correlation context injection.

    Output format::

        {
            "ts": "2026-03-23T16:00:00.000Z",
            "level": "INFO",
            "logger": "self_improve.controller",
            "message": "Evolution IMPROVED for sapper",
            "mission_id": "abc-123",
            "persona": "sapper",
            "module": "controller",
            "line": 247
        }
    """

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "line": record.lineno,
        }

        # Inject correlation context
        ctx = get_mission_context()
        entry.update(ctx)

        # Include exception info if present
        if record.exc_info and record.exc_info[0]:
            entry["exception"] = self.formatException(record.exc_info)

        # Include any extra fields passed via logger.info("msg", extra={...})
        for key in ("mission_id", "persona", "round_number", "gate",
                     "cost_usd", "tokens", "latency_ms", "version",
                     "pass_rate", "event_type"):
            val = getattr(record, key, None)
            if val is not None and key not in entry:
                entry[key] = val

        return json.dumps(entry, default=str)


def configure_logging(
    level: int = logging.INFO,
    stream=None,
    json_format: bool = True,
) -> None:
    """Configure all War Room loggers with structured JSON output.

    Call once at process startup (e.g., in gh200-deploy or referee init).

    Args:
        level: Logging level (default INFO).
        stream: Output stream (default stderr).
        json_format: Use JSON formatter (default True). False for human-readable.
    """
    root = logging.getLogger()
    root.setLevel(level)

    # Remove existing handlers
    root.handlers.clear()

    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setLevel(level)

    if json_format:
        handler.setFormatter(JSONFormatter())
    else:
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
            datefmt="%H:%M:%S",
        ))

    root.addHandler(handler)

    # Rotating file handler — 50MB per file, 3 backups = max 200MB on disk
    try:
        file_handler = RotatingFileHandler(
            "/tmp/hekaton-war-room.log", maxBytes=50_000_000, backupCount=3
        )
        file_handler.setLevel(level)
        if json_format:
            file_handler.setFormatter(JSONFormatter())
        else:
            file_handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
                datefmt="%H:%M:%S",
            ))
        root.addHandler(file_handler)
    except OSError:
        pass  # /tmp may not be writable in all environments — degrade gracefully

    # Quiet noisy libraries
    for lib in ("httpx", "httpcore", "urllib3", "asyncio"):
        logging.getLogger(lib).setLevel(logging.WARNING)
