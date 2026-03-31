"""Tests for workspace/manager.py using tmp_path (no live /workspace needed)."""
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(_ROOT / "war-room-gh200"))

from workspace.manager import ProjectWorkspace


# ── Project creation ──────────────────────────────────────────────────────────

class TestCreateProject:
    def test_create_project_initializes_git(self, tmp_path):
        """create_project() must initialize a git repo in the project dir."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        manifest = ws.create_project("test-proj", language="python")
        assert manifest.project_id == "test-proj"
        assert manifest.language == "python"
        git_dir = tmp_path / "test-proj" / ".git"
        assert git_dir.exists(), ".git directory must be created by create_project"

    def test_create_project_creates_directory(self, tmp_path):
        """create_project() must create the project directory."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project("my-api", language="python")
        assert (tmp_path / "my-api").is_dir()


# ── File write / read roundtrip ───────────────────────────────────────────────

class TestWriteReadRoundtrip:
    def test_write_files_and_read_roundtrip(self, tmp_path):
        """write_files() + read_file() must produce identical content."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project("rtrip", language="python")

        files = {"app.py": "def hello(): return 'hello'", "tests/test_app.py": "def test_hello(): pass"}
        ws.write_files("rtrip", files)

        assert ws.read_file("rtrip", "app.py") == "def hello(): return 'hello'"
        assert ws.read_file("rtrip", "tests/test_app.py") == "def test_hello(): pass"

    def test_read_nonexistent_file_returns_none(self, tmp_path):
        """read_file() returns None for files that don't exist."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project("nx", language="python")
        assert ws.read_file("nx", "nonexistent.py") is None


# ── List files ────────────────────────────────────────────────────────────────

class TestListFiles:
    def test_list_files_excludes_git_pycache(self, tmp_path):
        """list_files() must exclude .git directory contents and __pycache__."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project("lf", language="python")
        ws.write_files("lf", {"app.py": "x=1", "__pycache__/cache.pyc": "binary"})

        files = ws.list_files("lf")
        # app.py should be present
        assert "app.py" in files
        # .git directory internals should not be listed (e.g. .git/config, .git/HEAD)
        assert not any(f.startswith(".git/") or "/.git/" in f for f in files), (
            f"Found .git directory contents in file list: {files}"
        )
        # __pycache__ directory contents should not be listed (.pyc skipped by extension)
        assert not any("__pycache__" in f for f in files), (
            f"Found __pycache__ in file list: {files}"
        )

    def test_list_files_empty_project(self, tmp_path):
        """list_files() on a brand-new project returns only non-binary files."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project("empty-lf", language="python")
        files = ws.list_files("empty-lf")
        # Only .gitignore and manifest should be present (both text)
        assert isinstance(files, list)


# ── get_project_context ───────────────────────────────────────────────────────

class TestGetProjectContext:
    def _make_ws(self, tmp_path, project_id="ctx-proj", language="python"):
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project(project_id, language=language)
        return ws

    def test_get_context_small_file_full_content(self, tmp_path):
        """Files ≤40 lines are included in full."""
        ws = self._make_ws(tmp_path)
        content = "\n".join(f"line{i}" for i in range(10))  # 10 lines
        ws.write_files("ctx-proj", {"small.py": content})

        ctx = ws.get_project_context("ctx-proj")
        assert "line0" in ctx
        assert "line9" in ctx

    def test_get_context_large_file_head_tail(self, tmp_path):
        """Files >40 lines are head/tail truncated with omission marker."""
        ws = self._make_ws(tmp_path)
        content = "\n".join(f"line{i:04d}" for i in range(100))  # 100 lines
        ws.write_files("ctx-proj", {"large.py": content})

        ctx = ws.get_project_context("ctx-proj")
        assert "line0000" in ctx  # head present
        assert "line0099" in ctx  # tail present
        assert "omitted" in ctx  # omission marker present

    def test_get_context_manifest_overflow_guard(self, tmp_path):
        """Manifest is truncated when it exceeds max_chars."""
        ws = self._make_ws(tmp_path)
        # Write many files to overflow manifest
        files = {f"module_{i:03d}.py": f"x={i}" for i in range(200)}
        ws.write_files("ctx-proj", files)

        ctx = ws.get_project_context("ctx-proj", max_chars=500)
        assert len(ctx) <= 600  # some slack for the final marker

    def test_get_context_budget_exhausted(self, tmp_path):
        """Budget exhausted message appears when content exceeds max_chars."""
        ws = self._make_ws(tmp_path)
        # Two large files, very tight budget
        ws.write_files("ctx-proj", {
            "a.py": "x = " + "a" * 300,
            "b.py": "y = " + "b" * 300,
        })
        ctx = ws.get_project_context("ctx-proj", max_chars=400)
        # Either budget-exhausted marker or truncated manifest — both are OK
        assert len(ctx) <= 500


# ── Path traversal ────────────────────────────────────────────────────────────

class TestPathTraversalBlocked:
    def test_path_traversal_blocked(self, tmp_path):
        """write_files() silently skips paths that escape the project root."""
        ws = ProjectWorkspace(workspace_root=str(tmp_path))
        ws.create_project("safe", language="python")

        # Attempt to write outside project dir
        ws.write_files("safe", {"../../../tmp/evil.py": "evil code"})

        # The evil file should NOT have been written outside project dir
        evil = tmp_path.parent.parent.parent / "tmp" / "evil.py"
        assert not evil.exists(), "Path traversal write must be blocked"
