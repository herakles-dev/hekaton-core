"""
manager.py — Project workspace management for War Room artifacts.

Manages /workspace/{project_id}/ directories on LPDDR5X memory.
Writes Sapper artifacts to disk, reads files for context, tracks
file manifests, and maintains git history per project.

Usage:
    ws = ProjectWorkspace()
    project = ws.create_project("user-api", language="python")
    ws.write_files("user-api", {"app.py": "...", "tests/test_app.py": "..."})
    context = ws.get_project_context("user-api")
    ws.commit("user-api", "Initial implementation", round_n=1)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_DEFAULT_WORKSPACE = os.environ.get("HEKATON_WORKSPACE_ROOT", "/workspace")


@dataclass
class ProjectManifest:
    """Tracks project state across debate rounds."""
    project_id: str
    language: str
    created_at: str
    files: dict[str, dict] = field(default_factory=dict)  # path -> {size, hash, round}
    commits: list[dict] = field(default_factory=list)
    task_count: int = 0
    tasks_completed: int = 0
    current_task: str = ""
    total_rounds: int = 0
    total_passes: int = 0

    def to_json(self) -> str:
        return json.dumps(self.__dict__, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "ProjectManifest":
        data = json.loads(text)
        return cls(**data)


class ProjectWorkspace:
    """Manages project directories and file operations."""

    def __init__(self, workspace_root: str = _DEFAULT_WORKSPACE):
        self.root = Path(workspace_root)

    def create_project(
        self,
        project_id: str,
        language: str = "python",
        description: str = "",
    ) -> ProjectManifest:
        """Create a new project workspace with git init."""
        project_dir = self.root / project_id
        project_dir.mkdir(parents=True, exist_ok=True)

        # Git init
        subprocess.run(
            ["git", "init", "--initial-branch=main"],
            cwd=str(project_dir),
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Hekaton War Room"],
            cwd=str(project_dir),
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "warroom@hekaton.local"],
            cwd=str(project_dir),
            capture_output=True,
        )

        # Create manifest
        manifest = ProjectManifest(
            project_id=project_id,
            language=language,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._save_manifest(project_id, manifest)

        # Initial .gitignore
        gitignore = project_dir / ".gitignore"
        gitignore_content = {
            "python": "__pycache__/\n*.pyc\n.pytest_cache/\nvenv/\n*.egg-info/\n",
            "node": "node_modules/\ndist/\n.next/\n",
            "go": "bin/\nvendor/\n",
            "rust": "target/\n",
        }
        gitignore.write_text(gitignore_content.get(language, ""))

        return manifest

    def write_files(
        self,
        project_id: str,
        files: dict[str, str],
        round_n: int = 0,
    ) -> list[str]:
        """Write multiple files to project workspace. Returns list of paths written."""
        project_dir = self.root / project_id
        written = []

        resolved_root = project_dir.resolve()
        for rel_path, content in files.items():
            fpath = (project_dir / rel_path).resolve()
            if not str(fpath).startswith(str(resolved_root)):
                logger.warning("Path traversal blocked: %s", rel_path)
                continue
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_text(content)
            written.append(rel_path)

        # Update manifest
        manifest = self._load_manifest(project_id)
        if manifest:
            for rel_path in written:
                fpath = project_dir / rel_path
                manifest.files[rel_path] = {
                    "size": fpath.stat().st_size,
                    "round": round_n,
                    "updated": datetime.now(timezone.utc).isoformat(),
                }
            manifest.total_rounds = max(manifest.total_rounds, round_n)
            self._save_manifest(project_id, manifest)

        return written

    def read_file(self, project_id: str, rel_path: str) -> Optional[str]:
        """Read a single file from project workspace. Returns None for binary files."""
        fpath = self.root / project_id / rel_path
        if fpath.exists():
            try:
                return fpath.read_text(encoding="utf-8")
            except (UnicodeDecodeError, ValueError):
                return None  # Binary file — skip
        return None

    def list_files(self, project_id: str) -> list[str]:
        """List all files in project workspace (excluding .git)."""
        project_dir = self.root / project_id
        if not project_dir.exists():
            return []
        files = []
        _SKIP_EXT = {".pyc", ".pyo", ".so", ".o", ".db", ".sqlite", ".sqlite3", ".whl", ".egg", ".class", ".jar"}
        for p in sorted(project_dir.rglob("*")):
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts and p.suffix not in _SKIP_EXT:
                files.append(str(p.relative_to(project_dir)))
        return files

    def get_project_context(
        self,
        project_id: str,
        max_chars: int = 8000,
    ) -> str:
        """Get full project context string for LLM prompt injection.

        Two-pass strategy:
          Pass 1 (~500 chars, always included): File manifest showing all files
            with line counts so the Sapper always knows what files exist.
          Pass 2 (budget permitting): File contents, smart-truncated:
            - Files <=40 lines: full content included.
            - Files >40 lines: first 15 lines + omission marker + last 5 lines.

        This ensures large projects don't crowd out the task description while
        still giving the Sapper enough signal about existing exports/imports.
        """
        manifest = self._load_manifest(project_id)
        if not manifest:
            return ""

        files = self.list_files(project_id)

        # ── Pass 1: file manifest (always included) ────────────────────────
        header_lines = [
            f"PROJECT: {project_id} ({manifest.language})",
            f"TASKS: {manifest.tasks_completed}/{manifest.task_count} completed",
            "",
            "=== PROJECT FILES ===",
        ]
        for rel_path in files:
            content = self.read_file(project_id, rel_path)
            if content is None:
                header_lines.append(f"{rel_path} (binary)")
            else:
                line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
                header_lines.append(f"{rel_path} ({line_count} lines)")

        manifest_block = "\n".join(header_lines)
        if len(manifest_block) > max_chars:
            manifest_block = manifest_block[:max_chars - 30] + "\n... [manifest truncated]"
        total_chars = len(manifest_block)

        # ── Pass 2: file contents (budget permitting) ──────────────────────
        content_parts: list[str] = []
        _HEAD_LINES = 15
        _TAIL_LINES = 5
        _SMALL_FILE_THRESHOLD = 40

        for rel_path in files:
            content = self.read_file(project_id, rel_path)
            if content is None:
                continue

            lines = content.splitlines()
            n_lines = len(lines)

            if n_lines <= _SMALL_FILE_THRESHOLD:
                file_section = f"\n--- {rel_path} ---\n{content}\n"
            else:
                head = "\n".join(lines[:_HEAD_LINES])
                tail = "\n".join(lines[-_TAIL_LINES:])
                omitted = n_lines - _HEAD_LINES - _TAIL_LINES
                file_section = (
                    f"\n--- {rel_path} ---\n"
                    f"{head}\n"
                    f"... ({omitted} lines omitted) ...\n"
                    f"{tail}\n"
                )

            if total_chars + len(file_section) > max_chars:
                # Budget exhausted — note remaining files were skipped
                remaining_files = files[files.index(rel_path):]
                content_parts.append(
                    f"\n[{len(remaining_files)} file(s) omitted — budget exhausted]"
                )
                break

            content_parts.append(file_section)
            total_chars += len(file_section)

        if content_parts:
            return manifest_block + "".join(content_parts)
        return manifest_block

    def commit(
        self,
        project_id: str,
        message: str,
        round_n: int = 0,
        task_name: str = "",
    ) -> Optional[str]:
        """Git commit all changes in project workspace. Returns commit hash or None."""
        project_dir = self.root / project_id
        if not project_dir.exists():
            return None

        try:
            subprocess.run(
                ["git", "add", "-A"],
                cwd=str(project_dir),
                capture_output=True,
            )

            # Check if there are staged changes
            status = subprocess.run(
                ["git", "diff", "--cached", "--quiet"],
                cwd=str(project_dir),
                capture_output=True,
            )
            if status.returncode == 0:
                return None  # nothing to commit

            full_msg = f"[R{round_n}] {message}"
            if task_name:
                full_msg = f"[R{round_n}] [{task_name}] {message}"

            result = subprocess.run(
                ["git", "commit", "-m", full_msg],
                cwd=str(project_dir),
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                return None

            # Get commit hash
            hash_result = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(project_dir),
                capture_output=True,
                text=True,
            )
            commit_hash = hash_result.stdout.strip()[:12]

            # Update manifest
            manifest = self._load_manifest(project_id)
            if manifest:
                manifest.commits.append({
                    "hash": commit_hash,
                    "message": full_msg,
                    "round": round_n,
                    "task": task_name,
                    "ts": datetime.now(timezone.utc).isoformat(),
                })
                self._save_manifest(project_id, manifest)

            return commit_hash

        except Exception as exc:
            logger.error("Git commit failed for project %s: %s", project_id, exc)
            return None

    def get_manifest(self, project_id: str) -> Optional[ProjectManifest]:
        """Get project manifest."""
        return self._load_manifest(project_id)

    def update_task_progress(
        self,
        project_id: str,
        task_count: int = 0,
        tasks_completed: int = 0,
        current_task: str = "",
        passes: int = 0,
    ) -> None:
        """Update task tracking in manifest."""
        manifest = self._load_manifest(project_id)
        if manifest:
            if task_count:
                manifest.task_count = task_count
            if tasks_completed:
                manifest.tasks_completed = tasks_completed
            if current_task:
                manifest.current_task = current_task
            manifest.total_passes += passes
            self._save_manifest(project_id, manifest)

    def delete_project(self, project_id: str) -> bool:
        """Delete a project workspace entirely."""
        project_dir = self.root / project_id
        if project_dir.exists():
            shutil.rmtree(project_dir)
            return True
        return False

    def project_exists(self, project_id: str) -> bool:
        return (self.root / project_id).exists()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _manifest_path(self, project_id: str) -> Path:
        return self.root / project_id / ".hekaton-manifest.json"

    def _save_manifest(self, project_id: str, manifest: ProjectManifest) -> None:
        path = self._manifest_path(project_id)
        path.write_text(manifest.to_json())

    def _load_manifest(self, project_id: str) -> Optional[ProjectManifest]:
        path = self._manifest_path(project_id)
        if path.exists():
            try:
                return ProjectManifest.from_json(path.read_text())
            except (json.JSONDecodeError, TypeError):
                return None
        return None
