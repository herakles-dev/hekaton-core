#!/usr/bin/env python3
"""
POSIX Shared Memory Debate Buffer — stores debate transcripts in LPDDR5X.

On GH200, when run via `numactl --membind=0`, POSIX shared memory pages are
backed by LPDDR5X (528 GB @ 546 GB/s), freeing HBM3e for model weights.

Provides a ring buffer of debate entries accessible across processes. Each entry
is a JSON-serialized debate event (directive, submission, verdict).

Usage (library):
    from shm_buffer import DebateBuffer
    buf = DebateBuffer(mission_id="WR-20260319-1", max_size_mb=64)
    buf.write({"actor": "sapper", "content": "...", "round": 1})
    entries = buf.read_all()
    buf.close()

Usage (standalone):
    python -m zmq_broker.shm_buffer --mission-id WR-20260319-1 --status
"""

import argparse
import atexit
import json
import logging
import os
import struct
from multiprocessing import resource_tracker as _rt
from multiprocessing.shared_memory import SharedMemory
from typing import Optional

logger = logging.getLogger(__name__)


def _unregister_shm_from_resource_tracker(name: str) -> None:
    """Remove a shared memory segment from Python's resource tracker.

    Python's multiprocessing resource tracker automatically unlinks named
    shared memory segments when the creating process exits, even when
    ``close(unlink=False)`` was called.  This is intentional for garbage
    collection but defeats cross-process handoffs where we want the segment to
    outlive the writer.

    Calling this function tells the resource tracker to stop watching the
    segment, so the OS pages survive until an explicit ``unlink()`` or
    ``cleanup_all()`` call.

    Args:
        name: The bare shared memory name (without ``/dev/shm/`` prefix).
    """
    try:
        _rt.unregister(f"/{name}", "shared_memory")
    except Exception:
        pass  # Resource tracker API is semi-private; ignore if unavailable

# ---------------------------------------------------------------------------
# Shared memory block layout
#
#  Offset   Size  Field
#  ------   ----  -----
#  0        4     entry_count  (uint32) — number of entries written
#  4        4     write_offset (uint32) — byte offset of next write position
#  8        4     version      (uint32) — format version (currently 1)
#  12       4     reserved
#  16       ...   entries, each: [uint32 length][UTF-8 JSON bytes]
# ---------------------------------------------------------------------------

_HEADER_SIZE = 16
_FORMAT_VERSION = 1

_HDR_ENTRY_COUNT  = 0   # offset into shm for uint32 entry_count
_HDR_WRITE_OFFSET = 4   # offset into shm for uint32 write_offset
_HDR_VERSION      = 8   # offset into shm for uint32 version
# bytes 12-15: reserved


class DebateBuffer:
    """Single-mission POSIX shared memory debate transcript buffer.

    Writer creates the segment (create=True); readers attach (create=False).
    The Python GIL provides adequate safety for the single-writer / multi-reader
    pattern assumed here — struct.pack_into is atomic at the C level within one
    Python thread, and the GIL prevents concurrent Python writes.

    Args:
        mission_id:   Unique mission identifier.  The shm segment name is
                      ``hekaton_{mission_id}``.
        max_size_mb:  Buffer capacity in mebibytes.  Default 64 MiB.
        create:       True to allocate a new segment (writer); False to attach
                      to an existing one (reader / second writer).
    """

    def __init__(
        self,
        mission_id: str,
        max_size_mb: int = 64,
        create: bool = True,
    ) -> None:
        self.mission_id = mission_id
        self._max_size = max_size_mb * 1024 * 1024
        self._create = create
        self._name = f"hekaton_{mission_id}"

        if create:
            # Allocate fresh segment and write header
            self._shm = SharedMemory(
                name=self._name,
                create=True,
                size=self._max_size,
            )
            # Tell Python's resource tracker to leave this segment alone so it
            # survives the writer process and can be read by Scribe / readers.
            # Explicit close(unlink=True) or cleanup_all() is responsible for
            # actual OS cleanup.
            _unregister_shm_from_resource_tracker(self._name)
            self._init_header()
        else:
            # Attach to existing segment
            try:
                self._shm = SharedMemory(name=self._name, create=False)
            except FileNotFoundError:
                raise FileNotFoundError(
                    f"Shared memory segment '{self._name}' not found. "
                    "Start the writer process first (create=True)."
                )
            # Readers also unregister so the tracker does not double-unlink
            _unregister_shm_from_resource_tracker(self._name)

        # Register cleanup so the OS segment is removed when the process exits
        atexit.register(self._atexit_cleanup)

    # ------------------------------------------------------------------
    # Header helpers
    # ------------------------------------------------------------------

    def _init_header(self) -> None:
        """Zero the buffer and write the initial header."""
        # Clear all bytes first
        self._shm.buf[:_HEADER_SIZE] = b'\x00' * _HEADER_SIZE
        struct.pack_into("I", self._shm.buf, _HDR_ENTRY_COUNT, 0)
        struct.pack_into("I", self._shm.buf, _HDR_WRITE_OFFSET, _HEADER_SIZE)
        struct.pack_into("I", self._shm.buf, _HDR_VERSION, _FORMAT_VERSION)

    def _read_header(self) -> tuple[int, int, int]:
        """Return (entry_count, write_offset, version) from the header."""
        entry_count  = struct.unpack_from("I", self._shm.buf, _HDR_ENTRY_COUNT)[0]
        write_offset = struct.unpack_from("I", self._shm.buf, _HDR_WRITE_OFFSET)[0]
        version      = struct.unpack_from("I", self._shm.buf, _HDR_VERSION)[0]
        return entry_count, write_offset, version

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def write(self, entry: dict) -> int:
        """Serialize *entry* to JSON and append it to the buffer.

        Args:
            entry: Any JSON-serializable dict (e.g. debate event).

        Returns:
            Zero-based index of the written entry.

        Raises:
            BufferError: When the remaining capacity is insufficient.
        """
        payload = json.dumps(entry, ensure_ascii=False).encode("utf-8")
        record_size = 4 + len(payload)  # length-prefix + body

        entry_count, write_offset, _ = self._read_header()

        if write_offset + record_size > self._max_size:
            raise BufferError(
                f"DebateBuffer '{self._name}' is full "
                f"(write_offset={write_offset}, needed={record_size}, "
                f"max={self._max_size}). "
                "Increase max_size_mb or start a new mission buffer."
            )

        # Write length-prefixed record
        struct.pack_into("I", self._shm.buf, write_offset, len(payload))
        self._shm.buf[write_offset + 4 : write_offset + 4 + len(payload)] = payload

        # Update header atomically (GIL-safe single writer)
        struct.pack_into("I", self._shm.buf, _HDR_WRITE_OFFSET, write_offset + record_size)
        struct.pack_into("I", self._shm.buf, _HDR_ENTRY_COUNT, entry_count + 1)

        return entry_count  # return the index of what we just wrote

    def read_all(self) -> list[dict]:
        """Read every entry from the buffer.

        Returns:
            Ordered list of dicts, one per written entry.

        Raises:
            RuntimeError: If more than 50% of entries are corrupted.
        """
        _, write_offset, _ = self._read_header()
        entries: list[dict] = []
        corruption_count = 0
        total_read = 0
        cursor = _HEADER_SIZE

        while cursor < write_offset:
            if cursor + 4 > write_offset:
                break  # Truncated length prefix — stop gracefully
            length = struct.unpack_from("I", self._shm.buf, cursor)[0]
            cursor += 4
            if cursor + length > write_offset:
                break  # Truncated body — stop gracefully
            raw = bytes(self._shm.buf[cursor : cursor + length])
            total_read += 1
            try:
                entries.append(json.loads(raw.decode("utf-8")))
            except (json.JSONDecodeError, UnicodeDecodeError):
                corruption_count += 1
            cursor += length

        if corruption_count > 0:
            logger.warning(
                "SHM buffer '%s': %d/%d entries corrupted",
                self._name, corruption_count, total_read,
            )
        if total_read > 0 and corruption_count / total_read > 0.5:
            raise RuntimeError(
                f"SHM buffer '{self._name}' corruption rate "
                f"{corruption_count}/{total_read} exceeds 50%"
            )

        return entries

    def read_entry(self, index: int) -> Optional[dict]:
        """Read a single entry by zero-based index.

        Args:
            index: Zero-based position of the desired entry.

        Returns:
            Parsed dict, or None if the index is out of range.
        """
        entry_count, write_offset, _ = self._read_header()
        if index < 0 or index >= entry_count:
            return None

        cursor = _HEADER_SIZE
        current_index = 0

        while cursor < write_offset:
            if cursor + 4 > write_offset:
                break
            length = struct.unpack_from("I", self._shm.buf, cursor)[0]
            cursor += 4
            if cursor + length > write_offset:
                break
            if current_index == index:
                raw = bytes(self._shm.buf[cursor : cursor + length])
                try:
                    return json.loads(raw.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return None
            cursor += length
            current_index += 1

        return None

    def entry_count(self) -> int:
        """Return the number of entries written so far."""
        return struct.unpack_from("I", self._shm.buf, _HDR_ENTRY_COUNT)[0]

    def bytes_used(self) -> int:
        """Return the current write offset (total bytes consumed, including header)."""
        return struct.unpack_from("I", self._shm.buf, _HDR_WRITE_OFFSET)[0]

    def close(self, unlink: bool = True) -> None:
        """Detach from the shared memory segment.

        Args:
            unlink: If True (default), also remove the OS segment so the
                    backing pages are released.  Pass False when you want
                    other processes to keep reading after this handle closes.
        """
        try:
            self._shm.close()
            if unlink:
                self._shm.unlink()
        except Exception:
            pass  # Best-effort — segment may already be gone

    # ------------------------------------------------------------------
    # Static / class-level utilities
    # ------------------------------------------------------------------

    @staticmethod
    def cleanup_all(prefix: str = "hekaton_") -> list[str]:
        """Unlink all shared memory segments whose name starts with *prefix*.

        Scans ``/dev/shm/`` for matching files and removes each one.

        Args:
            prefix: Segment name prefix to match.  Defaults to ``"hekaton_"``.

        Returns:
            List of segment names that were removed.
        """
        removed: list[str] = []
        shm_dir = "/dev/shm"
        if not os.path.exists(shm_dir):
            return removed

        for filename in os.listdir(shm_dir):
            if filename.startswith(prefix):
                try:
                    _unregister_shm_from_resource_tracker(filename)
                    shm = SharedMemory(name=filename, create=False)
                    _unregister_shm_from_resource_tracker(filename)
                    shm.close()
                    shm.unlink()
                    removed.append(filename)
                except Exception:
                    # Already gone or permissions issue — skip
                    pass

        return removed

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _atexit_cleanup(self) -> None:
        """Registered with atexit; only closes handle — does not unlink.

        We do not unlink at atexit because the buffer may still be needed by
        other processes (e.g. the Scribe persona reading after the referee
        process exits).  Explicit close(unlink=True) or cleanup_all() must be
        called to free the OS segment.
        """
        try:
            self._shm.close()
        except Exception:
            pass

    def __repr__(self) -> str:
        count = self.entry_count()
        used  = self.bytes_used()
        return (
            f"DebateBuffer(name={self._name!r}, "
            f"entries={count}, bytes_used={used}, max={self._max_size})"
        )


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class DebateBufferManager:
    """Manages shared memory debate buffers for multiple concurrent missions.

    Splits the total ``debate_buffer_mb`` evenly among up to 3 concurrent
    missions (matching ``pipelining.max_concurrent_missions``).

    Args:
        config: A :class:`~config_loader.SharedMemoryConfig` instance loaded
                from ``war-room.yaml``.
    """

    def __init__(self, config: "SharedMemoryConfig") -> None:  # type: ignore[name-defined]
        self.prefix = config.prefix
        # Divide the pool equally among up to 3 concurrent missions
        self.per_mission_mb: int = max(1, config.debate_buffer_mb // 3)
        self._buffers: dict[str, DebateBuffer] = {}

    def get_or_create(self, mission_id: str) -> DebateBuffer:
        """Return the existing buffer for *mission_id*, or create a new one.

        Args:
            mission_id: Unique mission identifier.

        Returns:
            A :class:`DebateBuffer` in writer mode (create=True on first call).
        """
        if mission_id not in self._buffers:
            self._buffers[mission_id] = DebateBuffer(
                mission_id=mission_id,
                max_size_mb=self.per_mission_mb,
                create=True,
            )
        return self._buffers[mission_id]

    def close_mission(self, mission_id: str) -> None:
        """Close and unlink the buffer for a completed mission.

        Args:
            mission_id: Mission whose buffer should be released.
        """
        if mission_id in self._buffers:
            self._buffers[mission_id].close(unlink=True)
            del self._buffers[mission_id]

    def close_all(self) -> None:
        """Close and unlink all managed buffers."""
        for buf in self._buffers.values():
            buf.close(unlink=True)
        self._buffers.clear()

    def status(self) -> dict:
        """Return a snapshot of all active buffers.

        Returns:
            Dict mapping mission_id to ``{"entries": int, "bytes_used": int}``.
        """
        return {
            mid: {
                "entries": buf.entry_count(),
                "bytes_used": buf.bytes_used(),
            }
            for mid, buf in self._buffers.items()
        }

    def __repr__(self) -> str:
        return (
            f"DebateBufferManager(prefix={self.prefix!r}, "
            f"per_mission_mb={self.per_mission_mb}, "
            f"active_missions={list(self._buffers.keys())})"
        )


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------


def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="POSIX Shared Memory Debate Buffer — inspect or test hekaton_ segments.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Write 5 test entries then exit without unlinking (so --read can see them)
  python -m zmq_broker.shm_buffer --write-test --mission-id smoke-test

  # Read back the entries written above
  python -m zmq_broker.shm_buffer --read --mission-id smoke-test

  # Show all hekaton_ segments currently in /dev/shm
  python -m zmq_broker.shm_buffer --status

  # Remove all hekaton_ segments
  python -m zmq_broker.shm_buffer --cleanup
""",
    )
    parser.add_argument("--mission-id", default="test-mission", help="Mission ID for the buffer name")
    parser.add_argument("--status",     action="store_true",    help="List hekaton_ segments in /dev/shm")
    parser.add_argument("--cleanup",    action="store_true",    help="Unlink all hekaton_ shm segments")
    parser.add_argument("--write-test", action="store_true",    help="Write 5 test entries and print bytes used")
    parser.add_argument("--read",       action="store_true",    help="Read and print all entries from --mission-id")
    args = parser.parse_args()

    if args.cleanup:
        removed = DebateBuffer.cleanup_all()
        if removed:
            for name in removed:
                print(f"  removed: {name}")
        else:
            print("  no hekaton_ segments found")

    elif args.write_test:
        buf = DebateBuffer(mission_id=args.mission_id, max_size_mb=16, create=True)
        for i in range(5):
            buf.write({"actor": "test", "round": i, "content": f"Test entry {i}"})
        print(f"Wrote 5 entries, {buf.bytes_used()} bytes used")
        buf.close(unlink=False)  # Keep the segment alive for --read

    elif args.read:
        try:
            buf = DebateBuffer(mission_id=args.mission_id, create=False)
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}")
            return
        entries = buf.read_all()
        if not entries:
            print("  (no entries)")
        for entry in entries:
            print(json.dumps(entry))
        buf.close(unlink=False)

    elif args.status:
        shm_dir = "/dev/shm"
        if not os.path.exists(shm_dir):
            print("  /dev/shm not available (not Linux)")
            return
        found = False
        for filename in sorted(os.listdir(shm_dir)):
            if filename.startswith("hekaton_"):
                size = os.path.getsize(os.path.join(shm_dir, filename))
                print(f"  {filename}: {size} bytes")
                found = True
        if not found:
            print("  no hekaton_ segments in /dev/shm")

    else:
        parser.print_help()


if __name__ == "__main__":
    _cli()
