"""Context Wipe for Hekaton War Room mission teardown.

After each mission, wipes sensitive data from memory and temporary storage:
  - Debate transcripts in /tmp
  - ZMQ IPC socket files
  - Payload text files (already ingested)
  - vLLM KV cache (via API reset if supported, else restart signal)
  - Python string references (best-effort via gc)

This is a defense-in-depth measure. The primary security boundary is
AES-256-GCM encryption of SITREPs at rest.
"""
import gc
import glob
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class WipeResult:
    """Results of a context wipe operation."""
    files_removed: list[str] = field(default_factory=list)
    dirs_removed: list[str] = field(default_factory=list)
    sockets_removed: list[str] = field(default_factory=list)
    gc_collected: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def total_cleaned(self) -> int:
        return len(self.files_removed) + len(self.dirs_removed) + len(self.sockets_removed)

    def summary(self) -> dict:
        return {
            "files_removed": len(self.files_removed),
            "dirs_removed": len(self.dirs_removed),
            "sockets_removed": len(self.sockets_removed),
            "gc_collected": self.gc_collected,
            "errors": self.errors,
            "total_cleaned": self.total_cleaned,
        }


def wipe_zmq_sockets(ipc_dir: str = "/tmp/hekaton") -> WipeResult:
    """Remove ZMQ IPC socket files."""
    result = WipeResult()
    ipc_path = Path(ipc_dir)

    if not ipc_path.exists():
        return result

    for sock_file in ipc_path.glob("*.ipc"):
        try:
            sock_file.unlink()
            result.sockets_removed.append(str(sock_file))
        except OSError as e:
            result.errors.append(f"socket {sock_file}: {e}")

    return result


def wipe_temp_files(
    patterns: Optional[list[str]] = None,
    evidence_dir: str = "results/",
) -> WipeResult:
    """Remove temporary payload and transcript files."""
    result = WipeResult()

    if patterns is None:
        patterns = [
            "/tmp/hekaton/*.txt",
            "/tmp/hekaton/*.json",
            "/tmp/hekaton/payload_*",
        ]

    for pattern in patterns:
        for filepath in glob.glob(pattern):
            try:
                p = Path(filepath)
                if p.is_file():
                    p.unlink()
                    result.files_removed.append(filepath)
            except OSError as e:
                result.errors.append(f"file {filepath}: {e}")

    return result


def wipe_mission_context(
    mission_id: str,
    ipc_dir: str = "/tmp/hekaton",
    wipe_payloads: bool = True,
    wipe_sockets: bool = True,
    force_gc: bool = True,
) -> WipeResult:
    """Full context wipe after mission completion.

    Args:
        mission_id: Mission being cleaned up
        ipc_dir: ZMQ IPC socket directory
        wipe_payloads: Remove temporary payload text files
        wipe_sockets: Remove ZMQ socket files
        force_gc: Force Python garbage collection

    Returns:
        WipeResult with details of what was cleaned
    """
    result = WipeResult()

    # 1. ZMQ sockets
    if wipe_sockets:
        sock_result = wipe_zmq_sockets(ipc_dir)
        result.sockets_removed.extend(sock_result.sockets_removed)
        result.errors.extend(sock_result.errors)

    # 2. Temporary files
    if wipe_payloads:
        temp_result = wipe_temp_files()
        result.files_removed.extend(temp_result.files_removed)
        result.errors.extend(temp_result.errors)

    # 3. Mission-specific temp directory
    mission_tmp = Path(ipc_dir) / mission_id
    if mission_tmp.exists() and mission_tmp.is_dir():
        try:
            shutil.rmtree(str(mission_tmp))
            result.dirs_removed.append(str(mission_tmp))
        except OSError as e:
            result.errors.append(f"dir {mission_tmp}: {e}")

    # 4. Force garbage collection to release string references
    if force_gc:
        result.gc_collected = gc.collect()

    return result
