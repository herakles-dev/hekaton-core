"""Immutable audit log with hash-chain integrity.

Every significant system event (mission start/complete, kill switch,
prompt evolution, rollback, config change) is recorded with a SHA-256
hash chain linking each entry to the previous one.

Track 2 — Observability Sprint 22.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_AUDIT_DDL = """\
CREATE TABLE IF NOT EXISTS audit_log (
    id              BIGSERIAL PRIMARY KEY,
    event_type      VARCHAR(50) NOT NULL,
    mission_id      VARCHAR(36),
    actor           VARCHAR(100) NOT NULL DEFAULT 'system',
    details         JSONB NOT NULL DEFAULT '{}',
    event_hash      BYTEA,
    previous_hash   BYTEA,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_audit_event_type ON audit_log(event_type);
CREATE INDEX IF NOT EXISTS idx_audit_mission ON audit_log(mission_id);
"""

# Event types
MISSION_START = "mission_start"
MISSION_COMPLETE = "mission_complete"
MISSION_FAIL = "mission_fail"
KILL_SWITCH = "kill_switch"
CONTEXT_WIPE = "context_wipe"
PROMPT_EVOLVED = "prompt_evolved"
PROMPT_PROMOTED = "prompt_promoted"
PROMPT_ROLLBACK = "prompt_rollback"
HEALTH_CHECK = "health_check"
DEPLOY_START = "deploy_start"
DEPLOY_COMPLETE = "deploy_complete"
CONFIG_CHANGE = "config_change"
COST_ALERT = "cost_alert"
HBM3E_WARNING = "hbm3e_warning"
HBM3E_CRITICAL = "hbm3e_critical"


class AuditLog:
    """Append-only audit log with hash-chain integrity.

    Each event's hash = SHA-256(previous_hash || event_type || mission_id || details || timestamp).
    This creates a tamper-evident chain — any modification to a past entry
    invalidates all subsequent hashes.

    Usage::

        audit = AuditLog(database_url)
        audit.ensure_schema()
        audit.log(MISSION_START, mission_id="abc-123", details={"target": "curl"})
        audit.log(KILL_SWITCH, details={"reason": "cost exceeded"})

        # Verify chain integrity
        valid, broken_at = audit.verify_chain()
    """

    def __init__(self, database_url: str = "postgresql://hekaton@localhost:5470/hekaton"):
        self.database_url = database_url
        self._conn = None
        self._last_hash: Optional[bytes] = None

    @property
    def conn(self):
        import psycopg2
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.database_url)
            self._conn.autocommit = True
        return self._conn

    def ensure_schema(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(_AUDIT_DDL)
        self._load_last_hash()
        logger.info("AuditLog schema ensured.")

    def _load_last_hash(self) -> None:
        from psycopg2.extras import RealDictCursor
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT event_hash FROM audit_log ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            self._last_hash = bytes(row["event_hash"]) if row and row["event_hash"] else None

    def _compute_hash(
        self,
        event_type: str,
        mission_id: Optional[str],
        details: dict,
        timestamp: str,
    ) -> bytes:
        prev = self._last_hash or b"\x00" * 32
        payload = f"{prev.hex()}|{event_type}|{mission_id or ''}|{json.dumps(details, sort_keys=True)}|{timestamp}"
        return hashlib.sha256(payload.encode("utf-8")).digest()

    def log(
        self,
        event_type: str,
        mission_id: Optional[str] = None,
        actor: str = "system",
        details: Optional[dict] = None,
    ) -> int:
        """Append an event to the audit log.

        Returns:
            The audit log entry ID.
        """
        details = details or {}
        now = datetime.now(timezone.utc)
        ts = now.isoformat()

        event_hash = self._compute_hash(event_type, mission_id, details, ts)
        previous_hash = self._last_hash

        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO audit_log
                   (event_type, mission_id, actor, details, event_hash, previous_hash, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (event_type, mission_id, actor,
                 json.dumps(details), event_hash, previous_hash, now),
            )
            entry_id = cur.fetchone()[0]

        self._last_hash = event_hash
        logger.info("Audit[%d]: %s mission=%s actor=%s", entry_id, event_type, mission_id, actor)
        return entry_id

    def verify_chain(self, limit: int = 1000) -> tuple[bool, Optional[int]]:
        """Verify hash-chain integrity.

        Returns:
            (valid, broken_at_id) — True if chain is intact, else the first broken ID.
        """
        from psycopg2.extras import RealDictCursor
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, event_type, mission_id, details, event_hash, previous_hash, created_at "
                "FROM audit_log ORDER BY id ASC LIMIT %s",
                (limit,),
            )
            rows = cur.fetchall()

        prev_hash = None
        for row in rows:
            stored_prev = bytes(row["previous_hash"]) if row["previous_hash"] else None
            if prev_hash is not None and stored_prev != prev_hash:
                return False, row["id"]

            expected = self._compute_hash(
                row["event_type"],
                row["mission_id"],
                row["details"] if isinstance(row["details"], dict) else json.loads(row["details"]),
                row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
            )
            stored = bytes(row["event_hash"]) if row["event_hash"] else None
            if stored != expected:
                return False, row["id"]

            prev_hash = stored

        return True, None

    def recent(self, limit: int = 20, event_type: Optional[str] = None) -> list[dict]:
        """Get recent audit log entries."""
        from psycopg2.extras import RealDictCursor
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            if event_type:
                cur.execute(
                    "SELECT id, event_type, mission_id, actor, details, created_at "
                    "FROM audit_log WHERE event_type = %s ORDER BY id DESC LIMIT %s",
                    (event_type, limit),
                )
            else:
                cur.execute(
                    "SELECT id, event_type, mission_id, actor, details, created_at "
                    "FROM audit_log ORDER BY id DESC LIMIT %s",
                    (limit,),
                )
            return [dict(row) for row in cur.fetchall()]

    def close(self) -> None:
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
