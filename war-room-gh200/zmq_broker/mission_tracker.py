"""Mission tracking for the Hekaton War Room.

Records mission lifecycle and individual debate rounds to PostgreSQL.
Used by the debate loop (adversarial_loop_gh200.py) to persist state.
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

import psycopg2
from psycopg2.extras import Json


class MissionTracker:
    """Tracks War Room missions and debate rounds in PostgreSQL."""

    def __init__(self, database_url: str = "postgresql://hekaton@localhost:5470/hekaton"):
        """Initialize with database connection string.

        Args:
            database_url: PostgreSQL connection string. Password from env if needed.
        """
        self.database_url = database_url
        self._conn = None

    @property
    def conn(self):
        """Lazy database connection."""
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.database_url)
            self._conn.autocommit = True
        return self._conn

    def start_mission(
        self,
        target: str,
        mode: str = "debate",
        target_type: str = "unknown",
        config: Optional[dict] = None,
        mission_id: Optional[str] = None,
    ) -> str:
        """Record a new mission start.

        Args:
            target: Target identifier (e.g., "curl", "node")
            mode: Mission mode (e.g., "debate", "analysis")
            target_type: Target classification for autonomy tracking
            config: Mission configuration dict (stored as JSONB)
            mission_id: Optional pre-generated mission ID

        Returns:
            The mission_id (UUID string).
        """
        if mission_id is None:
            mission_id = str(uuid.uuid4())

        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO missions
                   (mission_id, target, mode, phase, config, target_type, started_at)
                   VALUES (%s, %s, %s, 'debating', %s, %s, NOW())
                   ON CONFLICT (mission_id) DO NOTHING""",
                (mission_id, target, mode, Json(config or {}), target_type),
            )
        return mission_id

    def record_round(
        self,
        mission_id: str,
        round_number: int,
        persona: str,
        content: str,
        verdict: Optional[str] = None,
        score: Optional[float] = None,
        token_count: int = 0,
        latency_ms: Optional[int] = None,
        model_id: Optional[str] = None,
    ) -> int:
        """Record a single debate round.

        Args:
            mission_id: Mission UUID
            round_number: Round number (1-based)
            persona: Persona name ('architect', 'sapper', 'auditor', 'scribe')
            content: The persona's response text
            verdict: 'PASS' or 'FAIL' (Auditor only, None for others)
            score: Auditor confidence score 0.0-1.0 (None for non-Auditor)
            token_count: Number of tokens in response
            latency_ms: Response latency in milliseconds
            model_id: HuggingFace model repo ID

        Returns:
            The debate_round row ID.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO debate_rounds
                   (mission_id, round_number, persona, content, verdict, score,
                    token_count, latency_ms, model_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (mission_id, round_number, persona, content, verdict, score,
                 token_count, latency_ms, model_id),
            )
            return cur.fetchone()[0]

    def complete_mission(
        self,
        mission_id: str,
        success: bool,
        final_score: Optional[float] = None,
        rounds_count: int = 0,
    ) -> None:
        """Mark a mission as complete.

        Args:
            mission_id: Mission UUID
            success: Whether the debate achieved PASS
            final_score: Final Auditor score
            rounds_count: Total number of debate rounds
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE missions
                   SET phase = 'complete',
                       completed_at = NOW(),
                       success = %s,
                       final_auditor_score = %s,
                       debate_rounds_count = %s,
                       runtime_seconds = EXTRACT(EPOCH FROM (NOW() - started_at))::INTEGER
                   WHERE mission_id = %s""",
                (success, final_score, rounds_count, mission_id),
            )

    def get_mission_history(
        self,
        target_type: str,
        limit: int = 10,
    ) -> list[dict]:
        """Get recent missions for a target type (used by autonomy module).

        Args:
            target_type: Target classification
            limit: Max missions to return

        Returns:
            List of dicts with mission_id, success, final_auditor_score, target_type
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """SELECT mission_id, success, final_auditor_score, target_type,
                          completed_at, runtime_seconds
                   FROM missions
                   WHERE target_type = %s AND completed_at IS NOT NULL
                   ORDER BY completed_at DESC
                   LIMIT %s""",
                (target_type, limit),
            )
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def close(self):
        """Close the database connection."""
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
