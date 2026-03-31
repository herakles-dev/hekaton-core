#!/usr/bin/env python3
"""
Mission Queue Manager — concurrent mission scheduling for War Room.

Manages a queue of missions with configurable concurrency (default: 3).
Uses asyncio for non-blocking mission dispatch with staggered start times.
Tracks mission state in PostgreSQL mission_queue table.

Usage (as library):
    from mission_queue import MissionQueueManager
    mgr = MissionQueueManager(config, db_url)
    mgr.enqueue("curl", "elf-binary", priority=0)
    mgr.enqueue("nodejs", "elf-binary", priority=1)
    await mgr.run()  # blocks until all missions complete

Usage (standalone test):
    python -m zmq_broker.mission_queue --config config/war-room.yaml --dry-run
"""

import argparse
import asyncio
import json
import logging
import statistics
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

import psycopg2

logger = logging.getLogger(__name__)


def _make_mission_id() -> str:
    """Generate a mission ID in the format WR-{YYYYMMDD}-{uuid8}."""
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    short_id = str(uuid.uuid4())[:8]
    return f"WR-{date_str}-{short_id}"


class MissionQueueManager:
    """Asyncio-based concurrent mission scheduler for the War Room.

    Manages up to `max_concurrent_missions` simultaneously running missions
    (default 3, from PipeliningConfig). Missions are pulled from an asyncio
    PriorityQueue and launched as independent asyncio Tasks. A stagger delay
    is applied between consecutive starts to avoid GPU memory spikes.

    Backpressure: if an hbm3e_monitor is provided and reports memory usage
    above `backpressure_threshold * 96 GB`, the scheduler waits before
    launching the next mission.

    All queue state is mirrored to PostgreSQL (mission_queue table) so that
    the endurance_runner and external tooling can observe live status without
    coupling to in-process state.
    """

    def __init__(
        self,
        pipelining_config: Any,
        database_url: str,
        on_mission_start: Optional[Callable[[str, str], Awaitable]] = None,
        on_mission_complete: Optional[Callable[[str, bool], Awaitable]] = None,
        hbm3e_monitor: Optional[Any] = None,
    ):
        """Initialise the queue manager.

        Args:
            pipelining_config: PipeliningConfig dataclass from config_loader.
            database_url: PostgreSQL connection string.
            on_mission_start: Async callback called with (mission_id, target_name)
                when a mission slot starts.  This is where the caller hooks in the
                actual debate invocation.
            on_mission_complete: Async callback called with (mission_id, success)
                after a mission finishes (regardless of outcome).
            hbm3e_monitor: Optional monitor object that exposes a
                `memory_used_gb` attribute (or property) for backpressure.
        """
        self._cfg = pipelining_config
        self._db_url = database_url
        self._on_start = on_mission_start
        self._on_complete = on_mission_complete
        self._hbm3e_monitor = hbm3e_monitor

        # Unique worker identity for this process instance
        self._worker_id: str = str(uuid.uuid4())[:8]

        # Asyncio state (initialised lazily inside an event loop)
        self._queue: Optional[asyncio.PriorityQueue] = None
        self._active: dict[str, asyncio.Task] = {}
        self._completed: list[dict] = []
        self._running: bool = False

        # Buffer for missions enqueued *before* run() creates the asyncio queue.
        # Drained into self._queue at the top of run().
        self._pending: list[tuple] = []

        # Dedup set: tracks mission IDs currently in the queue (Sprint 5.7 L3)
        self._seen_ids: set[str] = set()

        # Protect _completed, _active, and _pending for thread-safe access
        self._lock = threading.Lock()

        # DB connection (reconnect on failure)
        self._conn: Optional[psycopg2.extensions.connection] = None
        self._conn_lock = threading.Lock()

        # Track total missions enqueued (for progress reporting)
        self._enqueued_count: int = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def enqueue(
        self,
        target_name: str,
        target_type: str,
        priority: int = 0,
        payload_path: Optional[str] = None,
    ) -> str:
        """Add a mission to the queue.

        This method is synchronous and safe to call before or during run().
        If called after run() has consumed all items and exited, the mission
        will be stored in DB but not picked up — callers should enqueue all
        missions before calling run() or use a long-running run() with a
        sentinel.

        Args:
            target_name: Human-readable target identifier (e.g. 'curl').
            target_type: Target category (e.g. 'elf-binary').
            priority: Lower numbers = higher priority (PriorityQueue semantics).
            payload_path: Optional path to pre-built Arrow payload file.

        Returns:
            mission_id string (format: WR-{YYYYMMDD}-{uuid8}).
        """
        mission_id = _make_mission_id()

        # Persist to DB immediately so observers can see it as 'queued'
        self._db_enqueue(mission_id, target_name, target_type, priority)

        # Route to the live asyncio queue (run() is active) or the pre-run buffer.
        item = (priority, mission_id, target_name, target_type, payload_path)
        with self._lock:
            if self._queue is not None:
                # run() is active — put directly into the asyncio PriorityQueue.
                # put_nowait is safe because the queue is unbounded.
                try:
                    self._queue.put_nowait(item)
                except asyncio.QueueFull:
                    logger.warning(
                        "Queue full when enqueuing %s — mission recorded in DB but "
                        "not dispatched; restart run() to pick it up.",
                        mission_id,
                    )
            else:
                # run() not yet called — buffer for later draining.
                self._pending.append(item)
            self._enqueued_count += 1
            self._seen_ids.add(mission_id)

        logger.info("Enqueued mission %s target=%s priority=%d", mission_id, target_name, priority)
        return mission_id

    async def run(self) -> list[dict]:
        """Main dispatch loop — runs until queue is drained and all active missions finish.

        Returns:
            List of result dicts, one per completed mission.
        """
        self._queue = asyncio.PriorityQueue()
        self._running = True

        logger.info(
            "MissionQueueManager starting: max_concurrent=%d stagger=%ds backpressure=%.0f%%",
            self._cfg.max_concurrent_missions,
            self._cfg.stagger_delay_s,
            self._cfg.backpressure_threshold * 100,
        )

        # Drain the pre-run buffer (missions enqueued before run() was called)
        with self._lock:
            pending_snapshot = list(self._pending)
            self._pending.clear()
        for item in pending_snapshot:
            self._queue.put_nowait(item)
        if pending_snapshot:
            logger.info("Drained %d pre-run buffered missions into asyncio queue", len(pending_snapshot))

        # Re-enqueue any missions from DB that are in 'queued' state for crash recovery.
        # The DB reload may produce duplicates with the pre-run buffer when the process
        # never crashed — _reload_queued_from_db deduplicates by mission_id.
        await self._reload_queued_from_db()

        try:
            while self._running:
                # Harvest any tasks that finished since last iteration
                await self._collect_finished()

                with self._lock:
                    active_count = len(self._active)
                    queue_empty = self._queue.empty()

                if queue_empty and active_count == 0:
                    # All work is done
                    break

                # Try to fill available slots (adaptive concurrency — Sprint 5.5)
                effective_max = await self._get_effective_concurrency()
                while active_count < effective_max and not self._queue.empty():
                    # Backpressure check
                    if not await self._check_backpressure():
                        logger.warning("Backpressure: HBM3e above threshold — waiting 5s")
                        await asyncio.sleep(5)
                        break

                    try:
                        item = self._queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break

                    _priority, mission_id, target_name, target_type, payload_path = item

                    # Stagger: if other missions are already running, wait before starting
                    if active_count > 0:
                        logger.info(
                            "Stagger delay %ds before launching %s (active=%d)",
                            self._cfg.stagger_delay_s,
                            mission_id,
                            active_count,
                        )
                        await asyncio.sleep(self._cfg.stagger_delay_s)

                    task = asyncio.create_task(
                        self._run_mission(mission_id, target_name, target_type, payload_path),
                        name=f"mission-{mission_id}",
                    )
                    with self._lock:
                        self._active[mission_id] = task
                    active_count += 1
                    logger.info("Launched mission task %s (active_count=%d)", mission_id, active_count)

                # Yield control briefly; avoid spinning
                await asyncio.sleep(1)

        except asyncio.CancelledError:
            logger.warning("MissionQueueManager.run() was cancelled — waiting for active missions")
            await self.shutdown()

        # Final harvest
        await self._collect_finished(drain=True)

        with self._lock:
            result = list(self._completed)

        logger.info(
            "MissionQueueManager finished: %d missions completed", len(result)
        )
        return result

    def cancel(self, mission_id: str) -> bool:
        """Cancel a queued or running mission.

        If the mission is currently running, its asyncio Task is cancelled.
        The DB record is updated to status='failed' with error_message='cancelled'.

        Args:
            mission_id: Mission ID to cancel.

        Returns:
            True if the mission was found and action taken; False if unknown.
        """
        with self._lock:
            task = self._active.get(mission_id)

        if task is not None:
            task.cancel()
            self._db_update_status(mission_id, "failed", error_message="cancelled")
            logger.info("Cancelled running mission %s", mission_id)
            return True

        # Not in active — may be in the asyncio queue; mark in DB and it will
        # be skipped when dequeued (we rely on DB status check in _run_mission).
        self._db_update_status(mission_id, "failed", error_message="cancelled")
        logger.info("Marked queued mission %s as cancelled in DB", mission_id)
        return True

    def status(self) -> dict:
        """Return a thread-safe snapshot of current queue state.

        Returns:
            Dict with keys: queued, active, completed, active_mission_ids,
            avg_completion_time_s, worker_id.
        """
        with self._lock:
            active_ids = list(self._active.keys())
            completed_copy = list(self._completed)
            pending_count = len(self._pending)

        # After run() starts, _queue holds the live count; before it starts,
        # report the pre-run buffer size so dry-run callers see their missions.
        if self._queue is not None:
            queue_size = self._queue.qsize()
        else:
            queue_size = pending_count

        # Compute average completion time from completed missions
        durations = [
            m.get("duration_s", 0)
            for m in completed_copy
            if m.get("duration_s") is not None
        ]
        avg_completion = sum(durations) / len(durations) if durations else None

        return {
            "worker_id": self._worker_id,
            "queued": queue_size,
            "active": len(active_ids),
            "completed": len(completed_copy),
            "active_mission_ids": active_ids,
            "avg_completion_time_s": round(avg_completion, 1) if avg_completion is not None else None,
        }

    def report_score(self, mission_id: str, auditor_score: float) -> None:
        """Record the Auditor's final score for a completed mission.

        Called by the debate loop after a mission finishes so that the
        adaptive concurrency logic can use recent scores for scaling decisions.
        """
        with self._lock:
            for result in reversed(self._completed):
                if result.get("mission_id") == mission_id:
                    result["auditor_score"] = auditor_score
                    return
        logger.debug("report_score: mission %s not found in completed list", mission_id)

    async def _get_effective_concurrency(self) -> int:
        """Return effective max concurrency based on recent Auditor scores.

        Reduces concurrency by 1 when the average of the last 3 completed
        mission scores is below 0.5 (GPU contention death spiral signal).
        Re-escalates to max when last 3 scores are all >= 0.5.
        """
        with self._lock:
            recent_scores = [
                r.get("auditor_score")
                for r in self._completed[-3:]
                if r.get("auditor_score") is not None
            ]
        if recent_scores and statistics.mean(recent_scores) < 0.5:
            reduced = max(1, self._cfg.max_concurrent_missions - 1)
            logger.info(
                "Adaptive concurrency: avg score %.2f < 0.5 — reducing to %d",
                statistics.mean(recent_scores), reduced,
            )
            return reduced
        return self._cfg.max_concurrent_missions

    async def shutdown(self) -> None:
        """Gracefully stop the queue manager.

        Stops accepting new missions, waits up to one round-trip for active
        missions to complete, then cancels any that remain.
        """
        self._running = False
        logger.info("Shutdown requested — waiting for %d active missions", len(self._active))

        # Wait up to 60s for active missions to finish naturally
        if self._active:
            tasks = list(self._active.values())
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=60.0,
                )
            except asyncio.TimeoutError:
                logger.warning("Shutdown timeout — cancelling remaining active missions")
                for task in tasks:
                    task.cancel()

        await self._collect_finished(drain=True)
        logger.info("Shutdown complete")

    # ------------------------------------------------------------------
    # Internal asyncio helpers
    # ------------------------------------------------------------------

    async def _run_mission(
        self,
        mission_id: str,
        target_name: str,
        target_type: str,
        payload_path: Optional[str],
    ) -> dict:
        """Coroutine that owns one mission's lifecycle inside the queue.

        This method does NOT run the actual debate — that is the caller's
        responsibility via on_mission_start.  This method provides the slot
        (status tracking, timing, DB updates, callbacks).

        Returns:
            Result dict with mission_id, success, duration_s, error.
        """
        # Check if cancelled before we even start (e.g. cancel() was called
        # while the item was sitting in the asyncio queue)
        if await asyncio.to_thread(self._is_cancelled_in_db, mission_id):
            logger.info("Skipping mission %s — already cancelled in DB", mission_id)
            return {"mission_id": mission_id, "success": False, "error": "cancelled", "duration_s": 0}

        started = time.monotonic()
        with self._lock:
            self._seen_ids.discard(mission_id)
        success = False
        error: Optional[str] = None

        await asyncio.to_thread(self._db_update_status, mission_id, "running")

        if self._on_start is not None:
            try:
                await self._on_start(mission_id, target_name)
            except Exception as exc:
                logger.error("on_mission_start raised for %s: %s", mission_id, exc)
                error = str(exc)

        # If on_start raised, mark failed; otherwise mark success.
        # The caller's callback is where the real work happens and it is
        # responsible for its own exception handling.  A raised exception
        # here counts as a mission failure.
        success = error is None

        duration_s = round(time.monotonic() - started, 2)
        final_status = "completed" if success else "failed"

        await asyncio.to_thread(
            self._db_update_status, mission_id, final_status,
            error_message=error,
        )

        result = {
            "mission_id": mission_id,
            "target_name": target_name,
            "target_type": target_type,
            "success": success,
            "duration_s": duration_s,
            "error": error,
        }

        if self._on_complete is not None:
            try:
                await self._on_complete(mission_id, success)
            except Exception as exc:
                logger.warning("on_mission_complete raised for %s: %s", mission_id, exc)

        logger.info(
            "Mission %s finished: success=%s duration=%.1fs",
            mission_id, success, duration_s,
        )
        return result

    async def _collect_finished(self, *, drain: bool = False) -> None:
        """Move completed asyncio Tasks from _active into _completed."""
        with self._lock:
            finished_ids = [
                mid for mid, task in self._active.items()
                if task.done()
            ]

        for mid in finished_ids:
            with self._lock:
                task = self._active.pop(mid, None)
            if task is None:
                continue
            try:
                result = task.result()
            except asyncio.CancelledError:
                result = {"mission_id": mid, "success": False, "error": "cancelled", "duration_s": None}
                await asyncio.to_thread(self._db_update_status, mid, "failed", "cancelled")
            except Exception as exc:
                result = {"mission_id": mid, "success": False, "error": str(exc), "duration_s": None}
                await asyncio.to_thread(self._db_update_status, mid, "failed", str(exc))

            with self._lock:
                self._completed.append(result)

        if drain and self._active:
            # Wait a bit more for any lingering tasks
            await asyncio.sleep(0.1)
            await self._collect_finished()

    async def _check_backpressure(self) -> bool:
        """Return True if it is safe to launch a new mission (memory OK).

        If no hbm3e_monitor is configured, always returns True.
        The monitor must expose `memory_used_gb` (attribute or property).
        """
        if self._hbm3e_monitor is None:
            return True

        try:
            used_gb = float(getattr(self._hbm3e_monitor, "memory_used_gb", 0))
        except Exception as exc:
            logger.error("HBM3e monitor read failed: %s — blocking launch (fail-safe)", exc)
            return False

        threshold_gb = self._cfg.backpressure_threshold * 96.0
        if used_gb >= threshold_gb:
            logger.warning(
                "Backpressure: HBM3e %.1f GB >= threshold %.1f GB",
                used_gb, threshold_gb,
            )
            return False
        return True

    async def _reload_queued_from_db(self) -> None:
        """Re-enqueue missions from DB that are in 'queued' status for this worker.

        Used for crash recovery: if the process restarts, any missions that
        were enqueued before run() started (and are recorded in DB but not
        in the in-memory asyncio queue) will be picked up here.

        Deduplicates against items already in the asyncio queue so that
        missions loaded from the pre-run buffer are not double-dispatched.
        """
        try:
            rows = await asyncio.to_thread(self._db_fetch_queued)
        except Exception as exc:
            logger.warning("DB queued mission reload failed: %s", exc)
            return

        if not rows:
            return

        # Use dedup set instead of accessing private queue internals (Sprint 5.7 L3)
        with self._lock:
            existing_in_queue = set(self._seen_ids)

        reloaded = 0
        for row in rows:
            mission_id, target_name, target_type, priority = row
            if mission_id in existing_in_queue:
                logger.debug("Skipping duplicate reload for %s (already in queue)", mission_id)
                continue
            self._queue.put_nowait((priority, mission_id, target_name, target_type, None))
            existing_in_queue.add(mission_id)
            reloaded += 1
            logger.debug("Reloaded queued mission %s from DB", mission_id)

        if reloaded:
            logger.info("Crash-recovery: reloaded %d missions from DB", reloaded)

    def _is_cancelled_in_db(self, mission_id: str) -> bool:
        """Check if a mission has been marked failed/cancelled in DB."""
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM mission_queue WHERE mission_id = %s",
                    (mission_id,),
                )
                row = cur.fetchone()
                if row and row[0] == "failed":
                    return True
        except Exception as exc:
            logger.warning("DB cancel check failed for %s: %s", mission_id, exc)
        return False

    # ------------------------------------------------------------------
    # DB operations (synchronous, wrapped with asyncio.to_thread by callers)
    # ------------------------------------------------------------------

    def _get_conn(self) -> psycopg2.extensions.connection:
        """Return a live DB connection, reconnecting if needed."""
        with self._conn_lock:
            if self._conn is None or self._conn.closed:
                logger.debug("Opening DB connection to %s", self._db_url)
                self._conn = psycopg2.connect(self._db_url)
                self._conn.autocommit = False
            return self._conn

    def _db_enqueue(
        self,
        mission_id: str,
        target_name: str,
        target_type: str,
        priority: int,
    ) -> None:
        """Insert a new mission row with status='queued'."""
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO mission_queue
                           (mission_id, target_name, target_type, priority, status, worker_id)
                           VALUES (%s, %s, %s, %s, 'queued', %s)""",
                        (mission_id, target_name, target_type, priority, self._worker_id),
                    )
                conn.commit()
                return
            except psycopg2.OperationalError as exc:
                logger.warning("DB enqueue attempt %d/%d failed: %s", attempt, max_attempts, exc)
                with self._conn_lock:
                    self._conn = None
                if attempt == max_attempts:
                    logger.error("DB enqueue failed after %d attempts for %s", max_attempts, mission_id)
            except psycopg2.Error as exc:
                logger.error("DB enqueue error for %s: %s", mission_id, exc)
                try:
                    self._get_conn().rollback()
                except Exception as rb_exc:
                    logger.error("DB rollback also failed for %s: %s", mission_id, rb_exc)
                    with self._conn_lock:
                        self._conn = None
                return

    def _db_update_status(
        self,
        mission_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> None:
        """Update the status of a mission row.

        Handles 'running' (sets started_at), 'completed'/'failed' (sets
        completed_at + error_message), and arbitrary other status strings.
        """
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    if status == "running":
                        cur.execute(
                            "UPDATE mission_queue SET status=%s, started_at=NOW() WHERE mission_id=%s",
                            (status, mission_id),
                        )
                    elif status in ("completed", "failed"):
                        cur.execute(
                            "UPDATE mission_queue SET status=%s, completed_at=NOW(), "
                            "error_message=%s WHERE mission_id=%s",
                            (status, error_message, mission_id),
                        )
                    else:
                        cur.execute(
                            "UPDATE mission_queue SET status=%s WHERE mission_id=%s",
                            (status, mission_id),
                        )
                conn.commit()
                return
            except psycopg2.OperationalError as exc:
                logger.warning(
                    "DB status update attempt %d/%d failed for %s: %s",
                    attempt, max_attempts, mission_id, exc,
                )
                with self._conn_lock:
                    self._conn = None
                if attempt == max_attempts:
                    logger.error(
                        "DB status update failed after %d attempts for %s -> %s",
                        max_attempts, mission_id, status,
                    )
            except psycopg2.Error as exc:
                logger.error("DB status update error for %s: %s", mission_id, exc)
                try:
                    self._get_conn().rollback()
                except Exception as rb_exc:
                    logger.error("DB rollback also failed for %s: %s", mission_id, rb_exc)
                    with self._conn_lock:
                        self._conn = None
                return

    def _db_fetch_queued(self) -> list[tuple]:
        """Return (mission_id, target_name, target_type, priority) rows in 'queued' state."""
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT mission_id, target_name, target_type, priority
                       FROM mission_queue
                       WHERE status = 'queued'
                       ORDER BY priority ASC, queued_at ASC""",
                )
                return cur.fetchall()
        except psycopg2.Error as exc:
            logger.warning("DB fetch queued failed: %s", exc)
            return []


# ---------------------------------------------------------------------------
# Module-level entry point
# ---------------------------------------------------------------------------

async def _dry_run(config_path: str, db_url: str) -> None:
    """Enqueue 3 test missions, print status, and exit without running the loop."""
    try:
        # Import relative to package if available, else try direct
        try:
            from .config_loader import load_config
        except ImportError:
            from config_loader import load_config

        config = load_config(config_path)
        pipelining = config.pipelining
    except Exception as exc:
        logger.warning("Config load failed (%s) — using defaults", exc)
        # Minimal stub so dry-run still demonstrates the queue
        from dataclasses import dataclass

        @dataclass
        class _PC:
            max_concurrent_missions: int = 3
            stagger_delay_s: int = 10
            gpu_util_target: float = 0.75
            backpressure_threshold: float = 0.90

        pipelining = _PC()

    mgr = MissionQueueManager(pipelining, db_url)

    m1 = mgr.enqueue("curl", "elf-binary", priority=0)
    m2 = mgr.enqueue("nodejs", "elf-binary", priority=1)
    m3 = mgr.enqueue("ghost", "elf-binary", priority=2)

    print(json.dumps(mgr.status(), indent=2))
    print(f"\nEnqueued: {m1}, {m2}, {m3}")
    print("(dry-run: queue manager not started, no debate loop executed)")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Mission Queue Manager standalone test")
    parser.add_argument(
        "--config",
        default="config/war-room.yaml",
        help="Path to war-room.yaml",
    )
    parser.add_argument(
        "--db-url",
        default="postgresql://hekaton@localhost:5470/hekaton",
        help="PostgreSQL connection string",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Enqueue 3 test missions, print status, and exit",
    )
    args = parser.parse_args()

    if args.dry_run:
        asyncio.run(_dry_run(args.config, args.db_url))
    else:
        # Full run: enqueue sample missions and drive the loop with no-op callbacks
        async def _full_run() -> None:
            try:
                try:
                    from .config_loader import load_config
                except ImportError:
                    from config_loader import load_config

                config = load_config(args.config)
                pipelining = config.pipelining
                db_url = args.db_url or config.storage.database_url
            except Exception as exc:
                logger.error("Config load failed: %s", exc)
                return

            async def _start(mission_id: str, target_name: str) -> None:
                logger.info("NOOP start: mission=%s target=%s", mission_id, target_name)

            async def _done(mission_id: str, success: bool) -> None:
                logger.info("NOOP done: mission=%s success=%s", mission_id, success)

            mgr = MissionQueueManager(
                pipelining, db_url,
                on_mission_start=_start,
                on_mission_complete=_done,
            )
            mgr.enqueue("curl", "elf-binary", priority=0)
            mgr.enqueue("nodejs", "elf-binary", priority=1)
            mgr.enqueue("ghost", "elf-binary", priority=2)

            results = await mgr.run()
            print(json.dumps(results, indent=2, default=str))

        asyncio.run(_full_run())
