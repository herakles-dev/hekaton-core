"""Project memory store — Tier 6 of Hekaton memory system.

Persistent context across missions within the same project:
  - Project registry (lifecycle tracking)
  - File manifests (what files exist, which are load-bearing)
  - Dependency graphs (import/require relationships)
  - Decision log (architectural decisions with rationale)
  - Test coverage map (which tests cover which source files)

Uses psycopg2 with the same connection pattern as MemoryStore.
Tables defined in config/init.sql (Track 3, Phase 4).
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import psycopg2
from psycopg2.extras import Json

logger = logging.getLogger(__name__)

_DEFAULT_DB_URL = "postgresql://hekaton@localhost:5470/hekaton"


class ProjectStore:
    """Read/write API for project-level persistent memory (Tier 6).

    Usage::

        store = ProjectStore()
        store.ensure_project("flask-jwt-api", "Flask JWT API", "python")
        store.write_file("flask-jwt-api", "src/app.py", "source", "python", 45)
        store.write_dependency("flask-jwt-api", "src/app.py", "flask", "import", is_external=True)
        store.write_decision("flask-jwt-api", "WR-001", "architecture", "architect",
                            "Use Flask Blueprint pattern", "Better modularity for 3+ route files")
        store.close()
    """

    def __init__(self, database_url: str = _DEFAULT_DB_URL) -> None:
        self.database_url = database_url
        self._conn = None

    @property
    def conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.database_url)
            self._conn.autocommit = True
        return self._conn

    def close(self):
        if self._conn and not self._conn.closed:
            self._conn.close()

    # ------------------------------------------------------------------
    # Project Registry
    # ------------------------------------------------------------------

    def ensure_project(
        self,
        project_id: str,
        name: str,
        language: str = "python",
        description: str | None = None,
    ) -> int:
        """Create or update a project. Returns project row id."""
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO projects (project_id, name, language, description)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (project_id) DO UPDATE SET
                   name = EXCLUDED.name,
                   updated_at = NOW()
               RETURNING id""",
            (project_id, name, language, description),
        )
        row_id = cur.fetchone()[0]
        cur.close()
        return row_id

    def get_project(self, project_id: str) -> dict | None:
        cur = self.conn.cursor()
        cur.execute(
            """SELECT project_id, name, language, description, status,
                      task_count, pass_count, total_rounds, created_at, updated_at
               FROM projects WHERE project_id = %s""",
            (project_id,),
        )
        row = cur.fetchone()
        cur.close()
        if not row:
            return None
        return {
            "project_id": row[0], "name": row[1], "language": row[2],
            "description": row[3], "status": row[4], "task_count": row[5],
            "pass_count": row[6], "total_rounds": row[7],
            "created_at": row[8], "updated_at": row[9],
        }

    def update_project_stats(
        self, project_id: str, task_count: int, pass_count: int, total_rounds: int
    ):
        cur = self.conn.cursor()
        cur.execute(
            """UPDATE projects SET task_count = %s, pass_count = %s,
                      total_rounds = %s, updated_at = NOW()
               WHERE project_id = %s""",
            (task_count, pass_count, total_rounds, project_id),
        )
        cur.close()

    def list_projects(self, status: str = "active") -> list[dict]:
        cur = self.conn.cursor()
        cur.execute(
            """SELECT project_id, name, language, status, task_count, pass_count,
                      created_at, updated_at
               FROM projects WHERE status = %s ORDER BY updated_at DESC""",
            (status,),
        )
        rows = cur.fetchall()
        cur.close()
        return [
            {"project_id": r[0], "name": r[1], "language": r[2], "status": r[3],
             "task_count": r[4], "pass_count": r[5], "created_at": r[6], "updated_at": r[7]}
            for r in rows
        ]

    # ------------------------------------------------------------------
    # File Manifest
    # ------------------------------------------------------------------

    def write_file(
        self,
        project_id: str,
        file_path: str,
        file_type: str = "source",
        language: str | None = None,
        line_count: int | None = None,
        content_hash: str | None = None,
        mission_id: str | None = None,
        is_load_bearing: bool = False,
        load_bearing_reason: str | None = None,
    ) -> int:
        """Upsert a file in the project manifest."""
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO project_files
                   (project_id, file_path, file_type, language, line_count,
                    content_hash, last_mission_id, is_load_bearing, load_bearing_reason)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (project_id, file_path) DO UPDATE SET
                   file_type = EXCLUDED.file_type,
                   language = EXCLUDED.language,
                   line_count = EXCLUDED.line_count,
                   content_hash = EXCLUDED.content_hash,
                   last_mission_id = EXCLUDED.last_mission_id,
                   is_load_bearing = COALESCE(EXCLUDED.is_load_bearing, project_files.is_load_bearing),
                   load_bearing_reason = COALESCE(EXCLUDED.load_bearing_reason, project_files.load_bearing_reason),
                   updated_at = NOW()
               RETURNING id""",
            (project_id, file_path, file_type, language, line_count,
             content_hash, mission_id, is_load_bearing, load_bearing_reason),
        )
        row_id = cur.fetchone()[0]
        cur.close()
        return row_id

    def get_project_files(self, project_id: str) -> list[dict]:
        cur = self.conn.cursor()
        cur.execute(
            """SELECT file_path, file_type, language, line_count, content_hash,
                      is_load_bearing, load_bearing_reason, last_mission_id, updated_at
               FROM project_files WHERE project_id = %s ORDER BY file_path""",
            (project_id,),
        )
        rows = cur.fetchall()
        cur.close()
        return [
            {"file_path": r[0], "file_type": r[1], "language": r[2], "line_count": r[3],
             "content_hash": r[4], "is_load_bearing": r[5], "load_bearing_reason": r[6],
             "last_mission_id": r[7], "updated_at": r[8]}
            for r in rows
        ]

    def get_load_bearing_files(self, project_id: str) -> list[dict]:
        """Get files annotated as load-bearing (critical, don't delete)."""
        cur = self.conn.cursor()
        cur.execute(
            """SELECT file_path, load_bearing_reason, last_mission_id
               FROM project_files
               WHERE project_id = %s AND is_load_bearing = TRUE
               ORDER BY file_path""",
            (project_id,),
        )
        rows = cur.fetchall()
        cur.close()
        return [
            {"file_path": r[0], "reason": r[1], "last_mission_id": r[2]}
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Dependency Graph
    # ------------------------------------------------------------------

    def write_dependency(
        self,
        project_id: str,
        source_file: str,
        target_file: str,
        dependency_type: str = "import",
        import_name: str | None = None,
        is_external: bool = False,
    ) -> int:
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO file_dependencies
                   (project_id, source_file, target_file, dependency_type, import_name, is_external)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (project_id, source_file, target_file, import_name)
                   DO NOTHING
               RETURNING id""",
            (project_id, source_file, target_file, dependency_type, import_name, is_external),
        )
        row = cur.fetchone()
        cur.close()
        return row[0] if row else 0

    def get_dependencies(self, project_id: str, source_file: str | None = None) -> list[dict]:
        """Get dependency edges. Optionally filter by source file."""
        cur = self.conn.cursor()
        if source_file:
            cur.execute(
                """SELECT source_file, target_file, dependency_type, import_name, is_external
                   FROM file_dependencies
                   WHERE project_id = %s AND source_file = %s
                   ORDER BY source_file, target_file""",
                (project_id, source_file),
            )
        else:
            cur.execute(
                """SELECT source_file, target_file, dependency_type, import_name, is_external
                   FROM file_dependencies WHERE project_id = %s
                   ORDER BY source_file, target_file""",
                (project_id,),
            )
        rows = cur.fetchall()
        cur.close()
        return [
            {"source": r[0], "target": r[1], "type": r[2], "import_name": r[3], "is_external": r[4]}
            for r in rows
        ]

    def get_dependents(self, project_id: str, target_file: str) -> list[dict]:
        """Get files that depend on (import) a given file — reverse graph lookup."""
        cur = self.conn.cursor()
        cur.execute(
            """SELECT source_file, dependency_type, import_name
               FROM file_dependencies
               WHERE project_id = %s AND target_file = %s""",
            (project_id, target_file),
        )
        rows = cur.fetchall()
        cur.close()
        return [{"file": r[0], "type": r[1], "import_name": r[2]} for r in rows]

    # ------------------------------------------------------------------
    # Decision Log
    # ------------------------------------------------------------------

    def write_decision(
        self,
        project_id: str,
        mission_id: str | None,
        decision_type: str,
        persona: str,
        decision: str,
        rationale: str | None = None,
        alternatives: list[str] | None = None,
        context: str | None = None,
        round_number: int | None = None,
    ) -> int:
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO decision_log
                   (project_id, mission_id, decision_type, persona, decision,
                    rationale, alternatives, context, round_number)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (project_id, mission_id, decision_type, persona, decision,
             rationale, alternatives, context, round_number),
        )
        row_id = cur.fetchone()[0]
        cur.close()
        return row_id

    def get_decisions(
        self, project_id: str, decision_type: str | None = None, limit: int = 50
    ) -> list[dict]:
        cur = self.conn.cursor()
        if decision_type:
            cur.execute(
                """SELECT mission_id, decision_type, persona, decision, rationale,
                          alternatives, context, round_number, created_at
                   FROM decision_log
                   WHERE project_id = %s AND decision_type = %s
                   ORDER BY created_at DESC LIMIT %s""",
                (project_id, decision_type, limit),
            )
        else:
            cur.execute(
                """SELECT mission_id, decision_type, persona, decision, rationale,
                          alternatives, context, round_number, created_at
                   FROM decision_log WHERE project_id = %s
                   ORDER BY created_at DESC LIMIT %s""",
                (project_id, limit),
            )
        rows = cur.fetchall()
        cur.close()
        return [
            {"mission_id": r[0], "type": r[1], "persona": r[2], "decision": r[3],
             "rationale": r[4], "alternatives": r[5], "context": r[6],
             "round_number": r[7], "created_at": r[8]}
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Test Coverage Map
    # ------------------------------------------------------------------

    def write_test_coverage(
        self,
        project_id: str,
        test_file: str,
        source_file: str,
        function_name: str | None = None,
        passed: bool = True,
        mission_id: str | None = None,
    ) -> int:
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO test_coverage_map
                   (project_id, test_file, source_file, function_name,
                    test_count, pass_count, fail_count, last_mission_id, last_run_at)
               VALUES (%s, %s, %s, %s, 1, %s, %s, %s, NOW())
               ON CONFLICT (project_id, test_file, source_file, function_name) DO UPDATE SET
                   test_count = test_coverage_map.test_count + 1,
                   pass_count = test_coverage_map.pass_count + %s,
                   fail_count = test_coverage_map.fail_count + %s,
                   last_mission_id = EXCLUDED.last_mission_id,
                   last_run_at = NOW()
               RETURNING id""",
            (project_id, test_file, source_file, function_name,
             1 if passed else 0, 0 if passed else 1, mission_id,
             1 if passed else 0, 0 if passed else 1),
        )
        row_id = cur.fetchone()[0]
        cur.close()
        return row_id

    def get_test_coverage(self, project_id: str, source_file: str | None = None) -> list[dict]:
        cur = self.conn.cursor()
        if source_file:
            cur.execute(
                """SELECT test_file, source_file, function_name,
                          test_count, pass_count, fail_count, last_run_at
                   FROM test_coverage_map
                   WHERE project_id = %s AND source_file = %s
                   ORDER BY test_file""",
                (project_id, source_file),
            )
        else:
            cur.execute(
                """SELECT test_file, source_file, function_name,
                          test_count, pass_count, fail_count, last_run_at
                   FROM test_coverage_map WHERE project_id = %s
                   ORDER BY source_file, test_file""",
                (project_id,),
            )
        rows = cur.fetchall()
        cur.close()
        return [
            {"test_file": r[0], "source_file": r[1], "function_name": r[2],
             "test_count": r[3], "pass_count": r[4], "fail_count": r[5], "last_run_at": r[6]}
            for r in rows
        ]

    def get_untested_files(self, project_id: str) -> list[str]:
        """Get source files with no test coverage."""
        cur = self.conn.cursor()
        cur.execute(
            """SELECT pf.file_path FROM project_files pf
               WHERE pf.project_id = %s AND pf.file_type = 'source'
               AND NOT EXISTS (
                   SELECT 1 FROM test_coverage_map tc
                   WHERE tc.project_id = pf.project_id AND tc.source_file = pf.file_path
               )
               ORDER BY pf.file_path""",
            (project_id,),
        )
        rows = cur.fetchall()
        cur.close()
        return [r[0] for r in rows]

    # ------------------------------------------------------------------
    # Context Generation (for prompt injection)
    # ------------------------------------------------------------------

    def get_project_context(self, project_id: str, max_tokens: int = 500) -> str:
        """Generate a context block for prompt injection.

        Includes: file manifest, load-bearing warnings, recent decisions,
        untested files, and dependency highlights. Truncated to max_tokens.
        """
        parts = []

        # Project info
        proj = self.get_project(project_id)
        if proj:
            parts.append(
                f"PROJECT: {proj['name']} ({proj['language']}) — "
                f"{proj['task_count']} tasks, {proj['pass_count']} passed"
            )

        # Load-bearing files (always include — these are critical)
        lb_files = self.get_load_bearing_files(project_id)
        if lb_files:
            parts.append("LOAD-BEARING FILES (DO NOT DELETE):")
            for f in lb_files[:5]:
                parts.append(f"  - {f['file_path']}: {f['reason']}")

        # Recent decisions (last 3)
        decisions = self.get_decisions(project_id, limit=3)
        if decisions:
            parts.append("RECENT DECISIONS:")
            for d in decisions:
                parts.append(f"  - [{d['type']}] {d['decision']}")
                if d['rationale']:
                    parts.append(f"    Why: {d['rationale'][:100]}")

        # Untested files (warn Sapper/Auditor)
        untested = self.get_untested_files(project_id)
        if untested:
            parts.append(f"UNTESTED FILES ({len(untested)}): {', '.join(untested[:5])}")

        # File count summary
        files = self.get_project_files(project_id)
        if files:
            by_type = {}
            for f in files:
                ft = f.get("file_type", "unknown")
                by_type[ft] = by_type.get(ft, 0) + 1
            type_str = ", ".join(f"{v} {k}" for k, v in by_type.items())
            parts.append(f"FILES: {len(files)} total ({type_str})")

        context = "\n".join(parts)

        # Rough token truncation (4 chars per token)
        max_chars = max_tokens * 4
        if len(context) > max_chars:
            context = context[:max_chars] + "\n... [truncated]"

        return context
