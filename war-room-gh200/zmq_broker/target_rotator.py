#!/usr/bin/env python3
"""
Target Rotator — cycles through available binary targets for War Room missions.

Supports multiple rotation strategies for the G5 endurance run.
Maps config targets to their extracted payloads in results/payloads/.

Usage (library):
    from target_rotator import TargetRotator
    rotator = TargetRotator(config.targets, payload_dir="results/payloads")
    target = rotator.next()  # Returns TargetInfo with payload path

Usage (standalone):
    python -m zmq_broker.target_rotator --config config/war-room.yaml --list
    python -m zmq_broker.target_rotator --config config/war-room.yaml --next 5
"""

import argparse
import json
import logging
import random as _random
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Complexity ordering for complexity-ascending strategy
_COMPLEXITY_ORDER = {"low": 0, "medium": 1, "high": 2}

# Name aliases: config name -> candidate payload base names (first match wins)
_NAME_ALIASES: dict[str, list[str]] = {
    "nodejs": ["node", "nodejs"],
    "node": ["node", "nodejs"],
}


def _payload_candidates(name: str) -> list[str]:
    """Return ordered list of base names to try when looking up payload files."""
    return _NAME_ALIASES.get(name, [name])


@dataclass
class TargetInfo:
    name: str
    target_type: str
    complexity: str
    binary_path: str
    payload_path: str       # Path to {name}_payload.txt (empty string if unavailable)
    manifest_path: str      # Path to {name}_manifest.json (empty string if unavailable)
    available: bool         # True if both payload files exist (or project-build)
    goal: str = ""          # project-build: task description for Architect
    language: str = "python" # project-build: target language runtime


class TargetRotator:
    """Cycles through available War Room targets using a configurable strategy.

    Thread-safe: next() uses an internal lock so concurrent callers from the
    endurance runner's asyncio thread pool do not produce duplicate assignments.
    """

    def __init__(
        self,
        targets_config,          # TargetsConfig from config_loader
        payload_dir: str = "results/payloads",
    ) -> None:
        self._strategy: str = targets_config.rotation_strategy
        self._payload_dir = Path(payload_dir)
        self._lock = threading.Lock()
        self._index: int = 0                          # round-robin cursor
        self._missions_per_target: dict[str, int] = {}

        self._all_targets: list[TargetInfo] = []
        for entry in targets_config.available:
            info = self._resolve(entry)
            self._all_targets.append(info)
            self._missions_per_target[entry.name] = 0
            if not info.available:
                logger.warning(
                    "Target '%s': payload files not found in %s — "
                    "target will be skipped during rotation",
                    entry.name,
                    self._payload_dir,
                )

        self._available: list[TargetInfo] = [t for t in self._all_targets if t.available]

        if self._strategy == "complexity-ascending":
            self._available = sorted(
                self._available,
                key=lambda t: _COMPLEXITY_ORDER.get(t.complexity, 99),
            )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve(self, entry) -> TargetInfo:
        """Locate payload + manifest files for a TargetEntry, handling name aliases.

        Project-build targets are always available (no payload files needed).
        """
        # Project-build targets don't need binary payload files
        if getattr(entry, 'type', 'elf-binary') == "project-build":
            return TargetInfo(
                name=entry.name,
                target_type=entry.type,
                complexity=getattr(entry, 'complexity', 'low'),
                binary_path="",
                payload_path="",
                manifest_path="",
                available=True,
                goal=getattr(entry, 'goal', ''),
                language=getattr(entry, 'language', 'python'),
            )

        # Binary targets: locate payload + manifest files
        candidates = _payload_candidates(entry.name)
        payload_path = ""
        manifest_path = ""

        for candidate in candidates:
            p = self._payload_dir / f"{candidate}_payload.txt"
            m = self._payload_dir / f"{candidate}_manifest.json"
            if p.exists() and m.exists():
                payload_path = str(p)
                manifest_path = str(m)
                break
            # Accept if only payload exists (manifest optional for CLI listing)
            if p.exists():
                payload_path = str(p)
                manifest_path = str(m)  # record path even if missing
                break

        available = bool(
            payload_path
            and Path(payload_path).exists()
            and Path(manifest_path).exists()
        )

        return TargetInfo(
            name=entry.name,
            target_type=entry.type,
            complexity=getattr(entry, 'complexity', 'low'),
            binary_path=getattr(entry, 'path', ''),
            payload_path=payload_path,
            manifest_path=manifest_path,
            available=available,
            goal=getattr(entry, 'goal', ''),
            language=getattr(entry, 'language', 'python'),
        )

    def _select_round_robin(self) -> TargetInfo:
        target = self._available[self._index % len(self._available)]
        self._index += 1
        return target

    def _select_random(self) -> TargetInfo:
        return _random.choice(self._available)

    def _select_complexity_ascending(self) -> TargetInfo:
        # List is pre-sorted; just cycle through it
        target = self._available[self._index % len(self._available)]
        self._index += 1
        return target

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def next(self) -> TargetInfo:
        """Return the next available target according to the rotation strategy.

        Thread-safe. Raises RuntimeError if no targets are available.
        """
        with self._lock:
            if not self._available:
                raise RuntimeError(
                    "No available targets — ensure payload files exist in "
                    f"{self._payload_dir}"
                )

            if self._strategy == "round-robin":
                return self._select_round_robin()
            elif self._strategy == "random":
                return self._select_random()
            elif self._strategy == "complexity-ascending":
                return self._select_complexity_ascending()
            else:
                logger.warning(
                    "Unknown rotation strategy '%s', falling back to round-robin",
                    self._strategy,
                )
                return self._select_round_robin()

    def peek(self, n: int = 1) -> list[TargetInfo]:
        """Preview the next N targets without advancing the rotation cursor."""
        with self._lock:
            if not self._available:
                return []

            result: list[TargetInfo] = []
            count = len(self._available)

            if self._strategy == "random":
                result = [_random.choice(self._available) for _ in range(n)]
            else:
                # round-robin and complexity-ascending both cycle sequentially
                for i in range(n):
                    result.append(self._available[(self._index + i) % count])

        return result

    def available_targets(self) -> list[TargetInfo]:
        """Return all targets whose payload files exist."""
        return list(self._available)

    def all_targets(self) -> list[TargetInfo]:
        """Return all targets including those with missing payloads."""
        return list(self._all_targets)

    def stats(self) -> dict:
        """Return rotation statistics."""
        with self._lock:
            return {
                "total_targets": len(self._all_targets),
                "available_count": len(self._available),
                "rotation_strategy": self._strategy,
                "missions_per_target": dict(self._missions_per_target),
                "current_index": self._index,
            }

    def record_mission(self, target_name: str, success: bool) -> None:
        """Record that a mission ran against target_name.

        success is accepted for forward-compatibility (e.g. weighted strategies)
        but not yet used to influence selection.
        """
        with self._lock:
            if target_name in self._missions_per_target:
                self._missions_per_target[target_name] += 1
            else:
                logger.warning(
                    "record_mission: unknown target name '%s'", target_name
                )


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------

def _payload_size_str(path: str) -> str:
    """Return human-readable payload size, or '(missing)' if file absent."""
    p = Path(path)
    if not path or not p.exists():
        return "(missing)"
    size = p.stat().st_size
    return f"{size:,} chars"


def _build_rotator_from_args(args) -> Optional[TargetRotator]:
    """Load config and build a TargetRotator, or return None on error."""
    try:
        from config_loader import load_config  # type: ignore
    except ImportError:
        print("ERROR: cannot import config_loader -- run from project root or install package")
        return None

    try:
        cfg = load_config(args.config)
    except Exception as exc:
        print(f"ERROR loading config '{args.config}': {exc}")
        return None

    if args.strategy:
        cfg.targets.rotation_strategy = args.strategy

    return TargetRotator(cfg.targets, payload_dir=args.payload_dir)


def _cmd_list(rotator: TargetRotator) -> None:
    all_t = rotator.all_targets()
    avail = {t.name for t in rotator.available_targets()}

    print("Available Targets:")
    for t in all_t:
        mark = "v" if t.available else "x"
        size = _payload_size_str(t.payload_path) if t.available else "(missing payload)"
        payload_display = t.payload_path if t.payload_path else "(none found)"
        print(
            f"  [{mark}] {t.name:<10} | {t.target_type:<10} | {t.complexity:<6} | "
            f"{payload_display} ({size})"
        )

    print()
    print(f"Strategy: {rotator.stats()['rotation_strategy']}")


def _cmd_next(rotator: TargetRotator, n: int) -> None:
    targets = rotator.peek(n)
    if not targets:
        print("No available targets.")
        return
    names = " -> ".join(t.name for t in targets)
    print(f"Next {n} target{'s' if n != 1 else ''}: {names}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Target Rotator — inspect and simulate War Room target cycling"
    )
    parser.add_argument(
        "--config",
        default="config/war-room.yaml",
        help="Path to war-room.yaml (default: config/war-room.yaml)",
    )
    parser.add_argument(
        "--payload-dir",
        default="results/payloads",
        help="Directory containing *_payload.txt files (default: results/payloads)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all targets with availability status",
    )
    parser.add_argument(
        "--next",
        type=int,
        default=0,
        metavar="N",
        help="Show next N targets in rotation order",
    )
    parser.add_argument(
        "--strategy",
        choices=["round-robin", "random", "complexity-ascending"],
        help="Override the rotation strategy from config",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    rotator = _build_rotator_from_args(args)
    if rotator is None:
        raise SystemExit(1)

    if args.list:
        _cmd_list(rotator)

    if args.next > 0:
        if args.list:
            print()
        _cmd_next(rotator, args.next)

    if not args.list and args.next == 0:
        parser.print_help()


if __name__ == "__main__":
    main()
