"""Directive Receiver — ZMQ interface for Command model to dispatch tasks.

Bridges the Command layer (running as a vLLM actor in The Hive) with
project_runner (multi-task project builder). Listens on a ZMQ PULL socket
for task_assignment messages from the Command actor, translates them into
project_runner.run_project() calls, and returns results via PUSH.

This replaces the CLI entry point for autonomous operation.

Architecture:
    Command Actor (ZMQ PUSH) → DirectiveReceiver (ZMQ PULL)
        → project_runner.run_project()
        → Result (ZMQ PUSH) → Command Actor (ZMQ PULL)

Usage:
    receiver = DirectiveReceiver(vllm_host="localhost")
    await receiver.listen()  # Blocks, processes directives as they arrive
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_IPC_DIR = os.environ.get("HEKATON_IPC_DIR", "/tmp/hekaton")

try:
    import zmq
    import zmq.asyncio
except ImportError:
    zmq = None


@dataclass
class Directive:
    """A task directive from the Command model."""
    goal: str
    language: str = "python"
    formation: str = "precision-strike"
    phase_number: int = 0
    phase_name: str = ""
    project_id: str = ""
    max_rounds: int = 5
    budget_remaining_usd: float = 1.00

    @classmethod
    def from_json(cls, text: str) -> "Directive":
        d = json.loads(text)
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def to_json(self) -> str:
        return json.dumps(self.__dict__)


@dataclass
class DirectiveResult:
    """Result sent back to the Command model."""
    phase_number: int
    status: str  # completed, failed, budget_exceeded
    tasks_passed: int = 0
    tasks_failed: int = 0
    total_rounds: int = 0
    total_ms: float = 0.0
    files_created: list[str] = None
    error: str = ""

    def __post_init__(self):
        if self.files_created is None:
            self.files_created = []

    def to_json(self) -> str:
        return json.dumps(self.__dict__)


class DirectiveReceiver:
    """Listens for Command model directives and executes them via project_runner."""

    def __init__(
        self,
        vllm_host: str = "localhost",
        recv_addr: str = f"ipc://{_IPC_DIR}/command_to_runner.ipc",
        send_addr: str = f"ipc://{_IPC_DIR}/runner_to_command.ipc",
    ):
        self.vllm_host = vllm_host
        self.recv_addr = recv_addr
        self.send_addr = send_addr

    async def listen(self, max_directives: int = 50):
        """Listen for directives and execute them.

        Blocks until max_directives are processed or the socket closes.
        """
        if zmq is None:
            raise RuntimeError("pyzmq is required for DirectiveReceiver")

        ctx = zmq.asyncio.Context()
        receiver = ctx.socket(zmq.PULL)
        sender = ctx.socket(zmq.PUSH)

        # Clean stale sockets
        for addr in (self.recv_addr, self.send_addr):
            ipc_path = addr.replace("ipc://", "")
            if os.path.exists(ipc_path):
                os.unlink(ipc_path)

        receiver.bind(self.recv_addr)
        sender.connect(self.send_addr)

        logger.info("DirectiveReceiver listening on %s", self.recv_addr)

        processed = 0
        while processed < max_directives:
            try:
                msg = await asyncio.wait_for(receiver.recv_string(), timeout=300)
            except asyncio.TimeoutError:
                logger.info("DirectiveReceiver: no directive in 5min, shutting down")
                break

            try:
                directive = Directive.from_json(msg)
                logger.info(
                    "Received directive: phase=%d goal=%s",
                    directive.phase_number, directive.goal[:60],
                )

                result = await self._execute(directive)
                await sender.send_string(result.to_json())
                processed += 1

            except Exception as exc:
                logger.error("Directive execution failed: %s", exc)
                error_result = DirectiveResult(
                    phase_number=0, status="failed", error=str(exc),
                )
                await sender.send_string(error_result.to_json())

        receiver.close()
        sender.close()
        ctx.destroy()
        logger.info("DirectiveReceiver: processed %d directives", processed)

    async def _execute(self, directive: Directive) -> DirectiveResult:
        """Execute a single directive via project_runner."""
        os.environ["HEKATON_FORMATION"] = directive.formation

        try:
            from project_runner import run_project

            project_result = await run_project(
                goal=directive.goal,
                vllm_host=self.vllm_host,
                language=directive.language,
                project_id=directive.project_id or None,
                max_rounds=directive.max_rounds,
            )

            return DirectiveResult(
                phase_number=directive.phase_number,
                status="completed" if project_result.success else "failed",
                tasks_passed=project_result.tasks_passed,
                tasks_failed=project_result.tasks_failed,
                total_rounds=sum(tr.rounds for tr in project_result.task_results),
                total_ms=project_result.total_ms,
                files_created=project_result.files_created[:20],
            )

        except Exception as exc:
            return DirectiveResult(
                phase_number=directive.phase_number,
                status="failed",
                error=str(exc),
            )


async def main():
    """Run the directive receiver as a standalone process."""
    import argparse
    parser = argparse.ArgumentParser(description="Command Layer Directive Receiver")
    parser.add_argument("--vllm-host", default="localhost")
    parser.add_argument("--max-directives", type=int, default=50)
    args = parser.parse_args()

    receiver = DirectiveReceiver(vllm_host=args.vllm_host)
    await receiver.listen(max_directives=args.max_directives)


if __name__ == "__main__":
    asyncio.run(main())
