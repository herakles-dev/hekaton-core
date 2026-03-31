"""Prompt version store for Hekaton self-improvement scaffold.

Git-versioned prompt lineage with PostgreSQL metadata. Every persona
prompt version is tracked with its parent, mutation strategy, staging
results, and production performance.

Track 2 — Gate G10.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import psycopg2
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

# SQL for creating the prompt_versions table (idempotent).
PROMPT_VERSIONS_DDL = """\
CREATE TABLE IF NOT EXISTS prompt_versions (
    id                  SERIAL PRIMARY KEY,
    persona             VARCHAR(20) NOT NULL,
    version             INTEGER NOT NULL,
    prompt_text         TEXT NOT NULL,
    prompt_hash         VARCHAR(64) NOT NULL,
    parent_version      INTEGER,
    mutation_strategy   VARCHAR(50),
    mutation_reason     TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    promoted_at         TIMESTAMPTZ,
    retired_at          TIMESTAMPTZ,
    staging_pass_rate   FLOAT,
    staging_missions    INTEGER NOT NULL DEFAULT 0,
    production_pass_rate FLOAT,
    production_missions INTEGER NOT NULL DEFAULT 0,
    status              VARCHAR(20) NOT NULL DEFAULT 'staging',
    CONSTRAINT uq_persona_version UNIQUE (persona, version)
);

CREATE INDEX IF NOT EXISTS idx_prompt_versions_persona
    ON prompt_versions(persona);
CREATE INDEX IF NOT EXISTS idx_prompt_versions_status
    ON prompt_versions(status);
CREATE INDEX IF NOT EXISTS idx_prompt_versions_hash
    ON prompt_versions(prompt_hash);
"""

# Add prompt_version_id column to missions table (idempotent).
MISSIONS_ALTER_DDL = """\
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'missions' AND column_name = 'prompt_version_id'
    ) THEN
        ALTER TABLE missions ADD COLUMN prompt_version_id INTEGER;
    END IF;
END $$;
"""


@dataclass
class PromptVersion:
    """A single prompt version record."""

    id: int
    persona: str
    version: int
    prompt_text: str
    prompt_hash: str
    parent_version: Optional[int]
    mutation_strategy: Optional[str]
    mutation_reason: Optional[str]
    created_at: datetime
    promoted_at: Optional[datetime]
    retired_at: Optional[datetime]
    staging_pass_rate: Optional[float]
    staging_missions: int
    production_pass_rate: Optional[float]
    production_missions: int
    status: str


def _hash_prompt(text: str) -> str:
    """SHA-256 hash of prompt text for deduplication."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PromptStore:
    """CRUD for persona prompt versions in PostgreSQL.

    Usage::

        store = PromptStore(database_url="postgresql://hekaton@localhost:5470/hekaton")
        store.ensure_schema()

        # Save a new version
        version = store.save_version(
            persona="sapper",
            prompt_text="You are the Sapper...",
            parent_version=1,
            mutation_strategy="targeted_fix",
            mutation_reason="Address ModuleNotFoundError in Node.js tasks",
        )

        # Promote after staging
        store.promote(persona="sapper", version=version.version)

        # Get active prompt
        active = store.get_active("sapper")

        # Rollback
        store.rollback("sapper")
    """

    def __init__(self, database_url: str = "postgresql://hekaton@localhost:5470/hekaton"):
        self.database_url = database_url
        self._conn: Optional[psycopg2.extensions.connection] = None

    @property
    def conn(self) -> psycopg2.extensions.connection:
        """Lazy database connection."""
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.database_url)
            self._conn.autocommit = True
        return self._conn

    def ensure_schema(self) -> None:
        """Create prompt_versions table and missions alter if not exists."""
        with self.conn.cursor() as cur:
            cur.execute(PROMPT_VERSIONS_DDL)
            cur.execute(MISSIONS_ALTER_DDL)
        logger.info("PromptStore schema ensured.")

    def save_version(
        self,
        persona: str,
        prompt_text: str,
        parent_version: Optional[int] = None,
        mutation_strategy: Optional[str] = None,
        mutation_reason: Optional[str] = None,
        staging_pass_rate: Optional[float] = None,
        staging_missions: int = 0,
    ) -> PromptVersion:
        """Save a new prompt version.

        Auto-increments the version number per persona.

        Args:
            persona: Persona name (architect/sapper/auditor).
            prompt_text: Full system prompt text.
            parent_version: Version number this was derived from.
            mutation_strategy: How this was generated (targeted_fix/generalize/combine/simplify).
            mutation_reason: Why this mutation was triggered.
            staging_pass_rate: PASS rate from staging evaluation.
            staging_missions: Number of staging missions run.

        Returns:
            The created PromptVersion record.
        """
        prompt_hash = _hash_prompt(prompt_text)

        # Check for duplicate (same persona + same hash).
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id FROM prompt_versions WHERE persona = %s AND prompt_hash = %s",
                (persona, prompt_hash),
            )
            if cur.fetchone():
                logger.warning(
                    "Duplicate prompt hash for %s — skipping save.", persona
                )
                # Return the existing version.
                cur.execute(
                    "SELECT * FROM prompt_versions WHERE persona = %s AND prompt_hash = %s",
                    (persona, prompt_hash),
                )
                row = cur.fetchone()
                return PromptVersion(**row)

            # Get next version number.
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM prompt_versions WHERE persona = %s",
                (persona,),
            )
            next_version = cur.fetchone()["coalesce"]

            cur.execute(
                """INSERT INTO prompt_versions
                   (persona, version, prompt_text, prompt_hash, parent_version,
                    mutation_strategy, mutation_reason, staging_pass_rate, staging_missions)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING *""",
                (
                    persona,
                    next_version,
                    prompt_text,
                    prompt_hash,
                    parent_version,
                    mutation_strategy,
                    mutation_reason,
                    staging_pass_rate,
                    staging_missions,
                ),
            )
            row = cur.fetchone()

        logger.info(
            "Saved prompt version %s v%d (strategy=%s, hash=%s…).",
            persona,
            next_version,
            mutation_strategy,
            prompt_hash[:12],
        )
        return PromptVersion(**row)

    def promote(self, persona: str, version: int) -> None:
        """Promote a version to active production status.

        Retires the current active version and promotes the specified one.

        Args:
            persona: Persona name.
            version: Version number to promote.
        """
        now = datetime.now(timezone.utc)

        with self.conn.cursor() as cur:
            # Retire currently active version.
            cur.execute(
                """UPDATE prompt_versions
                   SET status = 'retired', retired_at = %s
                   WHERE persona = %s AND status = 'active'""",
                (now, persona),
            )
            retired = cur.rowcount

            # Promote the new version.
            cur.execute(
                """UPDATE prompt_versions
                   SET status = 'active', promoted_at = %s
                   WHERE persona = %s AND version = %s""",
                (now, persona, version),
            )
            if cur.rowcount == 0:
                raise ValueError(
                    f"No prompt version {persona} v{version} found to promote."
                )

        logger.info(
            "Promoted %s v%d to active (retired %d previous).", persona, version, retired
        )

    def rollback(self, persona: str) -> Optional[PromptVersion]:
        """Rollback to the previous active version.

        Retires the current active version and re-activates the most recent
        retired version.

        Returns:
            The re-activated PromptVersion, or None if no previous version exists.
        """
        now = datetime.now(timezone.utc)

        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Retire current active.
            cur.execute(
                """UPDATE prompt_versions
                   SET status = 'retired', retired_at = %s
                   WHERE persona = %s AND status = 'active'
                   RETURNING version""",
                (now, persona),
            )
            retired_row = cur.fetchone()
            if retired_row:
                logger.info("Retired %s v%d for rollback.", persona, retired_row["version"])

            # Find most recent retired version.
            cur.execute(
                """SELECT * FROM prompt_versions
                   WHERE persona = %s AND status = 'retired'
                   ORDER BY version DESC LIMIT 1""",
                (persona,),
            )
            prev = cur.fetchone()
            if not prev:
                logger.warning("No previous version to rollback to for %s.", persona)
                return None

            # Re-activate it.
            cur.execute(
                """UPDATE prompt_versions
                   SET status = 'active', promoted_at = %s, retired_at = NULL
                   WHERE id = %s
                   RETURNING *""",
                (now, prev["id"]),
            )
            row = cur.fetchone()

        logger.info("Rolled back %s to v%d.", persona, row["version"])
        return PromptVersion(**row)

    def reject(self, persona: str, version: int, reason: str = "") -> None:
        """Mark a version as rejected (failed staging or degenerate checks).

        Args:
            persona: Persona name.
            version: Version number to reject.
            reason: Why it was rejected.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE prompt_versions
                   SET status = 'rejected',
                       mutation_reason = COALESCE(mutation_reason, '') || ' [REJECTED: ' || %s || ']'
                   WHERE persona = %s AND version = %s""",
                (reason, persona, version),
            )
        logger.info("Rejected %s v%d: %s", persona, version, reason)

    def get_active(self, persona: str) -> Optional[PromptVersion]:
        """Get the currently active prompt version for a persona.

        Returns:
            The active PromptVersion, or None if no active version.
        """
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM prompt_versions WHERE persona = %s AND status = 'active'",
                (persona,),
            )
            row = cur.fetchone()
        return PromptVersion(**row) if row else None

    def get_version(self, persona: str, version: int) -> Optional[PromptVersion]:
        """Get a specific version.

        Returns:
            The PromptVersion, or None if not found.
        """
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM prompt_versions WHERE persona = %s AND version = %s",
                (persona, version),
            )
            row = cur.fetchone()
        return PromptVersion(**row) if row else None

    def get_lineage(self, persona: str, limit: int = 10) -> list[PromptVersion]:
        """Get version history for a persona, newest first.

        Args:
            persona: Persona name.
            limit: Max versions to return.

        Returns:
            List of PromptVersion records.
        """
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """SELECT * FROM prompt_versions
                   WHERE persona = %s
                   ORDER BY version DESC
                   LIMIT %s""",
                (persona, limit),
            )
            rows = cur.fetchall()
        return [PromptVersion(**row) for row in rows]

    def get_top_versions(
        self,
        persona: str,
        limit: int = 3,
        min_staging_missions: int = 3,
    ) -> list[PromptVersion]:
        """Get top-performing versions by staging pass rate.

        Used by the prompt generator to show trajectory history in the OPRO meta-prompt.

        Args:
            persona: Persona name.
            limit: Max versions to return.
            min_staging_missions: Minimum staging missions for a version to qualify.

        Returns:
            List of PromptVersion records sorted by staging_pass_rate DESC.
        """
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """SELECT * FROM prompt_versions
                   WHERE persona = %s
                     AND staging_missions >= %s
                     AND staging_pass_rate IS NOT NULL
                   ORDER BY staging_pass_rate DESC
                   LIMIT %s""",
                (persona, min_staging_missions, limit),
            )
            rows = cur.fetchall()
        return [PromptVersion(**row) for row in rows]

    def update_staging_results(
        self,
        persona: str,
        version: int,
        pass_rate: float,
        missions: int,
    ) -> None:
        """Update staging evaluation results for a version.

        Args:
            persona: Persona name.
            version: Version number.
            pass_rate: Staging PASS rate (0.0-1.0).
            missions: Number of staging missions evaluated.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE prompt_versions
                   SET staging_pass_rate = %s, staging_missions = %s
                   WHERE persona = %s AND version = %s""",
                (pass_rate, missions, persona, version),
            )

    def update_production_results(
        self,
        persona: str,
        version: int,
        pass_rate: float,
        missions: int,
    ) -> None:
        """Update production performance metrics for a version.

        Called periodically to track how a promoted version performs in real missions.

        Args:
            persona: Persona name.
            version: Version number.
            pass_rate: Production PASS rate (0.0-1.0).
            missions: Total production missions since promotion.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """UPDATE prompt_versions
                   SET production_pass_rate = %s, production_missions = %s
                   WHERE persona = %s AND version = %s""",
                (pass_rate, missions, persona, version),
            )

    def close(self) -> None:
        """Close the database connection."""
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
