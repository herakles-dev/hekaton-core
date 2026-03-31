"""
sandbox.py — Docker-based code execution for War Room artifacts.

Runs Sapper's code artifacts in ephemeral containers on Grace CPU cores.
Returns structured results: stdout, stderr, exit_code, test output.

Design:
  - Each execution gets a fresh container (no state leaks between runs)
  - Workspace volume mounted read-write for file I/O
  - No network access (--network=none)
  - Memory and CPU limits enforced
  - Timeout kills container after deadline
  - Grace CPU pinning via --cpuset-cpus (cores 8-15 by default)

Usage:
    sandbox = CodeSandbox(workspace_root="/workspace")
    result = await sandbox.execute(
        project_id="proj-001",
        files={"app.py": "print('hello')", "tests/test_app.py": "..."},
        command="python -m pytest tests/ -v",
        language="python",
    )
    print(result.exit_code, result.stdout, result.test_summary)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# ── Configuration ─────────────────────────────────────────────────────────────

# Docker images per language (lightweight, aarch64-compatible)
_LANGUAGE_IMAGES = {
    "python": os.environ.get("HEKATON_PYTHON_IMAGE", "hekaton-python:latest"),
    "node": os.environ.get("HEKATON_NODE_IMAGE", "hekaton-node:latest"),
    "javascript": os.environ.get("HEKATON_NODE_IMAGE", "hekaton-node:latest"),
    "go": "golang:1.22-bookworm",
    "rust": "rust:1.77-slim-bookworm",
    "bash": "ubuntu:24.04",
}

# Grace CPU cores reserved for execution (default: 8-15)
_DEFAULT_CPUSET = os.environ.get("HEKATON_EXEC_CPUSET", "8-15")

# Default environment variables injected into every sandboxed execution.
# These cover the most common application bootstrap requirements so that
# Sapper-generated code works out-of-the-box without explicit SETUP lines.
_DEFAULT_ENV: dict[str, str] = {
    "PYTHONPATH": "/app",
    "FLASK_APP": "app:app",
    "FLASK_ENV": "testing",
    "DATABASE_URL": "sqlite:///test.db",
    "SECRET_KEY": "hekaton-test-secret-key-do-not-use-in-prod",
    "JWT_SECRET_KEY": "hekaton-test-jwt-secret",
    "NODE_ENV": "test",
    "NODE_PATH": "/usr/local/lib/node_modules",
}

# Language-specific resource overrides
_LANGUAGE_LIMITS: dict[str, dict[str, int]] = {
    "node":       {"memory_mb": 1024, "timeout_s": 90},
    "javascript": {"memory_mb": 1024, "timeout_s": 90},
}

# Limits
_DEFAULT_TIMEOUT_S = int(os.environ.get("HEKATON_EXEC_TIMEOUT", "60"))
_DEFAULT_MEMORY_MB = int(os.environ.get("HEKATON_EXEC_MEMORY_MB", "512"))
_DEFAULT_WORKSPACE = os.environ.get("HEKATON_WORKSPACE_ROOT", "/workspace")


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class ExecutionResult:
    """Structured output from a sandboxed code execution."""
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_ms: float = 0.0
    test_summary: str = ""          # e.g. "5 passed, 1 failed"
    test_passed: int = 0
    test_failed: int = 0
    test_total: int = 0
    files_written: list[str] = field(default_factory=list)
    error: str = ""                 # sandbox-level error (not code error)

    @property
    def success(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.error

    def as_evidence(self, max_chars: int = 4000) -> str:
        """Format as evidence string for Auditor prompt injection.

        Prioritises the TAIL of stdout/stderr (last ``max_chars`` characters)
        because Python tracebacks and Jest failure summaries always appear at
        the end of the output, not the beginning.
        """
        parts = [f"EXIT_CODE: {self.exit_code}"]
        if self.timed_out:
            parts.append(f"TIMED_OUT: true (limit: {_DEFAULT_TIMEOUT_S}s)")
        if self.test_summary:
            parts.append(f"TESTS: {self.test_summary}")
        if self.stdout:
            if len(self.stdout) > max_chars:
                stdout_trunc = "... [truncated]\n" + self.stdout[-max_chars:]
            else:
                stdout_trunc = self.stdout
            parts.append(f"STDOUT:\n{stdout_trunc}")
        if self.stderr:
            if len(self.stderr) > max_chars:
                stderr_trunc = "... [truncated]\n" + self.stderr[-max_chars:]
            else:
                stderr_trunc = self.stderr
            parts.append(f"STDERR:\n{stderr_trunc}")
        if self.error:
            parts.append(f"SANDBOX_ERROR: {self.error}")
        return "\n".join(parts)


# ── Pytest output parser ─────────────────────────────────────────────────────

_PYTEST_SUMMARY_RE = re.compile(
    r"=+ (?:(\d+) passed)?(?:,? ?(\d+) failed)?(?:,? ?(\d+) error)? =+",
)

# Bare pytest output (no '=' delimiters — seen in some pytest versions/configs)
_PYTEST_BARE_RE = re.compile(r"^(\d+) passed(?:,\s*(\d+) failed)?(?:,\s*(\d+) error)?", re.MULTILINE)

_UNITTEST_SUMMARY_RE = re.compile(
    r"Ran (\d+) tests? in .+\n\n(OK|FAILED)",
)

_GO_TEST_RE = re.compile(r"^(ok|FAIL)\s+\S+\s+[\d.]+s", re.MULTILINE)

_NODE_TEST_RE = re.compile(r"Tests:\s+(\d+) passed(?:,\s+(\d+) failed)?", re.MULTILINE)

_JEST_SUITE_RE = re.compile(r"Test Suites:\s+(\d+) passed(?:,\s+(\d+) failed)?", re.MULTILINE)


def _parse_test_output(stdout: str, stderr: str) -> tuple[str, int, int, int]:
    """Extract test summary from combined output. Returns (summary, passed, failed, total)."""
    combined = stdout + "\n" + stderr

    # pytest (standard with '=' delimiters)
    m = _PYTEST_SUMMARY_RE.search(combined)
    if m:
        passed = int(m.group(1) or 0)
        failed = int(m.group(2) or 0)
        errors = int(m.group(3) or 0)
        total = passed + failed + errors
        return f"{passed} passed, {failed} failed, {errors} errors", passed, failed + errors, total

    # pytest (bare — no '=' delimiters)
    m = _PYTEST_BARE_RE.search(combined)
    if m:
        passed = int(m.group(1) or 0)
        failed = int(m.group(2) or 0)
        errors = int(m.group(3) or 0)
        total = passed + failed + errors
        return f"{passed} passed, {failed} failed, {errors} errors", passed, failed + errors, total

    # unittest
    m = _UNITTEST_SUMMARY_RE.search(combined)
    if m:
        total = int(m.group(1))
        ok = m.group(2) == "OK"
        passed = total if ok else 0
        failed = 0 if ok else total
        return f"{passed} passed, {failed} failed", passed, failed, total

    # go test
    matches = _GO_TEST_RE.findall(combined)
    if matches:
        passed = sum(1 for status in matches if status == "ok")
        failed = sum(1 for status in matches if status == "FAIL")
        total = passed + failed
        return f"{passed} passed, {failed} failed", passed, failed, total

    # Jest — individual tests
    m = _NODE_TEST_RE.search(combined)
    if m:
        passed = int(m.group(1))
        failed = int(m.group(2) or 0)
        total = passed + failed
        return f"{passed} passed, {failed} failed", passed, failed, total

    # Jest — test suites (fallback if individual test counts not found)
    m = _JEST_SUITE_RE.search(combined)
    if m:
        passed = int(m.group(1))
        failed = int(m.group(2) or 0)
        total = passed + failed
        return f"{passed} suites passed, {failed} suites failed", passed, failed, total

    return "", 0, 0, 0


# ── Offline sandbox helpers ───────────────────────────────────────────────────

_NETWORK_INSTALL_PATTERNS = re.compile(
    r'\b(npm\s+install|npm\s+ci|pip\s+install|yarn\s+add|yarn\s+install|apt-get\s+install)\b'
)


def _strip_network_installs(setup_cmd: str) -> Optional[str]:
    """Strip commands that require network access (npm install, pip install, etc.).

    The sandbox runs with --network=none, so package managers will hang indefinitely.
    Pre-installed packages are baked into the executor Docker images.
    """
    if not setup_cmd:
        return None
    # Split on && or ; and filter out network commands
    parts = re.split(r'\s*(?:&&|;)\s*', setup_cmd)
    safe_parts = [p.strip() for p in parts if not _NETWORK_INSTALL_PATTERNS.search(p)]
    safe_parts = [p for p in safe_parts if p]  # Remove empty strings
    return " && ".join(safe_parts) if safe_parts else None


def _ensure_force_exit(command: str, language: str) -> str:
    """Ensure Jest commands include --forceExit to prevent hanging on open handles."""
    if language in ("node", "javascript") and "jest" in command.lower():
        if "--forceExit" not in command and "--force-exit" not in command:
            command = command.rstrip()
            command += " --forceExit"
    return command


# ── Sandbox ───────────────────────────────────────────────────────────────────

class CodeSandbox:
    """Executes code in ephemeral Docker containers on Grace CPU."""

    def __init__(
        self,
        workspace_root: str = _DEFAULT_WORKSPACE,
        cpuset: str = _DEFAULT_CPUSET,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        memory_mb: int = _DEFAULT_MEMORY_MB,
    ):
        self.workspace_root = Path(workspace_root)
        self.cpuset = cpuset
        self.timeout_s = timeout_s
        self.memory_mb = memory_mb

    async def execute(
        self,
        project_id: str,
        files: dict[str, str],
        command: str,
        language: str = "python",
        env: Optional[dict[str, str]] = None,
        setup_command: Optional[str] = None,
    ) -> ExecutionResult:
        """Execute code in a sandboxed container.

        Args:
            project_id: Project identifier (used for workspace path)
            files: Dict of {relative_path: content} to write before execution
            command: Shell command to run (e.g. "python -m pytest tests/ -v")
            language: Language runtime to use (python/node/go/rust/bash)
            env: Optional environment variables
            setup_command: Optional setup command (e.g. "pip install flask")

        Returns:
            ExecutionResult with stdout, stderr, exit_code, test summary
        """
        image = _LANGUAGE_IMAGES.get(language, _LANGUAGE_IMAGES["python"])
        project_dir = self.workspace_root / project_id

        # Write files to workspace (with path traversal guard)
        # Uses to_thread to avoid blocking the event loop on file I/O
        files_written = []
        resolved_root = project_dir.resolve()
        for rel_path, content in files.items():
            fpath = (project_dir / rel_path).resolve()
            if not str(fpath).startswith(str(resolved_root)):
                logger.warning("Path traversal blocked: %s", rel_path)
                continue
            fpath.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(fpath.write_text, content)
            files_written.append(str(rel_path))

        # Auto-create __init__.py for Python packages (common LLM omission)
        if language == "python":
            for rel_path in files:
                parts = Path(rel_path).parent.parts
                for i in range(len(parts)):
                    init_path = project_dir / Path(*parts[: i + 1]) / "__init__.py"
                    if not init_path.exists():
                        init_path.write_text("")

        # Auto-generate jest.config.js for all Node/JS projects (Jest 30 requires a
        # config file to be present — it no longer works with zero configuration).
        # React projects use jsdom; everything else uses the faster node environment.
        if language in ("node", "javascript") and files:
            has_react = any(
                "react" in (content or "").lower() or path.endswith((".tsx", ".jsx"))
                for path, content in files.items()
            )
            # Check all jest config variants before writing
            jest_config_variants = [
                "jest.config.js", "jest.config.ts", "jest.config.cjs", "jest.config.mjs",
            ]
            has_jest_config = any((project_dir / v).exists() for v in jest_config_variants)
            # Also check package.json for inline jest config
            pkg_json_path = project_dir / "package.json"
            if not has_jest_config and pkg_json_path.exists():
                try:
                    has_jest_config = "jest" in json.loads(pkg_json_path.read_text())
                except Exception:
                    pass
            if not has_jest_config:
                test_env = "jsdom" if has_react else "node"
                (project_dir / "jest.config.js").write_text(
                    f'module.exports = {{ testEnvironment: "{test_env}" }};\n'
                )

        # Apply language-specific resource limits
        lang_limits = _LANGUAGE_LIMITS.get(language, {})
        effective_memory = lang_limits.get("memory_mb", self.memory_mb)
        effective_timeout = lang_limits.get("timeout_s", self.timeout_s)

        # Build Docker command
        container_name = f"hekaton-{uuid.uuid4().hex[:8]}"
        docker_cmd = [
            "docker", "run", "--rm",
            "--name", container_name,
            "--network=none",                              # no internet
            f"--cpuset-cpus={self.cpuset}",               # Grace CPU cores
            f"--memory={effective_memory}m",              # memory cap
            "--memory-swap", f"{effective_memory * 2}m",  # swap cap
            "--pids-limit=256",                        # fork bomb protection
            "--user", "nobody",                        # run as unprivileged user
            "-v", f"{project_dir}:/app:rw",            # mount workspace
            "-w", "/app",                              # working directory
        ]

        # Environment variables: merge defaults with caller-supplied env.
        # Caller values take precedence so per-mission overrides work correctly.
        merged_env: dict[str, str] = {**_DEFAULT_ENV}
        if env:
            merged_env.update(env)
        for k, v in merged_env.items():
            docker_cmd.extend(["-e", f"{k}={v}"])

        docker_cmd.append(image)

        # Build shell command: optional setup + main command
        # Strip network-dependent install commands — sandbox has --network=none
        setup_cmd = _strip_network_installs(setup_command) if setup_command else None
        command = _ensure_force_exit(command, language)
        if setup_cmd:
            shell_cmd = f"({setup_cmd}) && ({command})"
        else:
            shell_cmd = command

        docker_cmd.extend(["sh", "-c", shell_cmd])

        # Execute with timeout
        import time
        t0 = time.perf_counter()
        try:
            proc = await asyncio.create_subprocess_exec(
                *docker_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(), timeout=effective_timeout
                )
                exit_code = proc.returncode or 0
                timed_out = False
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                # Force-remove container in case --rm didn't fire (Sprint 5.7 H2)
                try:
                    cleanup = await asyncio.create_subprocess_exec(
                        "docker", "rm", "-f", container_name,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(cleanup.wait(), timeout=5)
                except Exception:
                    pass  # Best-effort cleanup
                stdout_bytes = b""
                stderr_bytes = f"EXECUTION_TIMEOUT: killed after {effective_timeout}s".encode()
                exit_code = -1
                timed_out = True

        except FileNotFoundError:
            duration_ms = (time.perf_counter() - t0) * 1000
            return ExecutionResult(
                exit_code=-1, stdout="", stderr="",
                error="Docker not available on this host",
                duration_ms=duration_ms,
                files_written=files_written,
            )
        except Exception as e:
            duration_ms = (time.perf_counter() - t0) * 1000
            return ExecutionResult(
                exit_code=-1, stdout="", stderr="",
                error=f"Sandbox error: {str(e)[:200]}",
                duration_ms=duration_ms,
                files_written=files_written,
            )

        duration_ms = (time.perf_counter() - t0) * 1000
        stdout = stdout_bytes.decode("utf-8", errors="replace")[:50000]
        stderr = stderr_bytes.decode("utf-8", errors="replace")[:10000]

        # Parse test results
        test_summary, test_passed, test_failed, test_total = _parse_test_output(stdout, stderr)

        # Detect newly created files in workspace
        new_files = []
        for p in project_dir.rglob("*"):
            if p.is_file():
                rel = str(p.relative_to(project_dir))
                if rel not in files_written:
                    new_files.append(rel)

        return ExecutionResult(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            duration_ms=duration_ms,
            test_summary=test_summary,
            test_passed=test_passed,
            test_failed=test_failed,
            test_total=test_total,
            files_written=files_written + new_files,
        )

    async def execute_existing(
        self,
        project_id: str,
        command: str,
        language: str = "python",
        env: Optional[dict[str, str]] = None,
        setup_command: Optional[str] = None,
    ) -> ExecutionResult:
        """Execute a command against existing workspace files (no new files written)."""
        return await self.execute(
            project_id=project_id,
            files={},
            command=command,
            language=language,
            env=env,
            setup_command=setup_command,
        )

    async def check_docker(self) -> bool:
        """Verify Docker is available."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "info",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
            return proc.returncode == 0
        except FileNotFoundError:
            return False

    async def pull_image(self, language: str = "python") -> bool:
        """Pre-pull a language runtime image."""
        image = _LANGUAGE_IMAGES.get(language, _LANGUAGE_IMAGES["python"])
        proc = await asyncio.create_subprocess_exec(
            "docker", "pull", image,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.wait()
        return proc.returncode == 0
