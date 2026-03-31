"""Tests for context wipe mission teardown."""
import os
import tempfile
from pathlib import Path

from context_wipe import wipe_zmq_sockets, wipe_temp_files, wipe_mission_context


class TestWipeZmqSockets:
    def test_removes_ipc_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create fake socket files
            for name in ["architect.ipc", "sapper.ipc", "auditor.ipc"]:
                (Path(tmpdir) / name).touch()

            result = wipe_zmq_sockets(tmpdir)
            assert len(result.sockets_removed) == 3
            assert not list(Path(tmpdir).glob("*.ipc"))

    def test_nonexistent_dir(self):
        result = wipe_zmq_sockets("/nonexistent/path")
        assert result.total_cleaned == 0

    def test_ignores_non_ipc_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "config.yaml").touch()
            (Path(tmpdir) / "test.ipc").touch()
            result = wipe_zmq_sockets(tmpdir)
            assert len(result.sockets_removed) == 1
            assert (Path(tmpdir) / "config.yaml").exists()


class TestWipeTempFiles:
    def test_removes_matching_patterns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for name in ["payload_001.txt", "transcript.json", "data.bin"]:
                (Path(tmpdir) / name).touch()

            result = wipe_temp_files(
                patterns=[f"{tmpdir}/*.txt", f"{tmpdir}/*.json"]
            )
            assert len(result.files_removed) == 2
            assert (Path(tmpdir) / "data.bin").exists()


class TestWipeMissionContext:
    def test_full_wipe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create IPC sockets
            (Path(tmpdir) / "test.ipc").touch()

            # Create mission-specific dir
            mission_dir = Path(tmpdir) / "test-mission-001"
            mission_dir.mkdir()
            (mission_dir / "transcript.json").write_text("{}")

            result = wipe_mission_context(
                mission_id="test-mission-001",
                ipc_dir=tmpdir,
                wipe_payloads=False,  # Skip temp patterns (they use /tmp)
            )

            assert len(result.sockets_removed) == 1
            assert len(result.dirs_removed) == 1
            assert not mission_dir.exists()
            assert result.gc_collected >= 0

    def test_wipe_without_sockets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = wipe_mission_context(
                mission_id="test",
                ipc_dir=tmpdir,
                wipe_sockets=False,
                wipe_payloads=False,
            )
            assert result.total_cleaned == 0

    def test_summary_structure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = wipe_mission_context(
                mission_id="test",
                ipc_dir=tmpdir,
                wipe_payloads=False,
            )
            s = result.summary()
            assert "files_removed" in s
            assert "dirs_removed" in s
            assert "sockets_removed" in s
            assert "gc_collected" in s
            assert "errors" in s
            assert "total_cleaned" in s
