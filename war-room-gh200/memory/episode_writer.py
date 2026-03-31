"""Episode writer for Hekaton 6-tier memory system.

Converts mission results (from the War Room debate loop) into episodic
memory entries stored in Tier 1 (memory_episodes).

Sits between the ZMQ broker / sitrep pipeline and the MemoryStore:

    project_runner.py / sitrep_pipeline.py
        └── EpisodeWriter.write_mission_episode()
                ├── EmbeddingEngine.embed_text()   (Grace CPU)
                └── MemoryStore.write_episode()    (PostgreSQL)

Track 2 — Gate G7+.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .embedding import EmbeddingEngine
    from .store import MemoryStore

logger = logging.getLogger(__name__)

# Maximum characters for the transcript_summary field stored in the DB.
_MAX_SUMMARY_CHARS = 1000

# Maximum number of key findings to keep.
_MAX_FINDINGS = 10

# Maximum characters for a single finding string.
_MAX_FINDING_CHARS = 200


def _extract_error_hint(test_summary: str) -> str:
    """Extract an actionable hint from a test/execution summary string.

    Looks for common failure patterns (ModuleNotFoundError, ImportError,
    SyntaxError, etc.) and returns a short, actionable lesson string.
    Returns empty string if no recognizable pattern found.
    """
    if not test_summary:
        return ""

    lower = test_summary.lower()

    # ModuleNotFoundError / ImportError — most common sandbox issue.
    for pattern in ("modulenotfounderror", "no module named", "importerror"):
        if pattern in lower:
            # Try to extract the module name.
            for line in test_summary.splitlines():
                if pattern.replace("error", "Error") in line or pattern in line.lower():
                    # Trim to actionable length.
                    clean = line.strip()[:100]
                    return f"Avoid: {clean}"
            return "Import/module error — check sandbox packages"

    # SyntaxError.
    if "syntaxerror" in lower:
        return "SyntaxError in generated code — validate syntax"

    # PermissionError / FileNotFoundError.
    if "permissionerror" in lower:
        return "PermissionError — check file/dir access in sandbox"
    if "filenotfounderror" in lower:
        return "FileNotFoundError — ensure all files created before tests"

    # Test assertion failures.
    if "assertionerror" in lower or ("assert" in lower and "failed" in lower):
        return "Test assertions failed — logic errors in implementation"

    # Timeout.
    if "timeout" in lower or "timed out" in lower:
        return "Execution timed out — simplify or add timeouts"

    # Generic non-zero exit.
    if "error" in lower or "traceback" in lower:
        # Return first error-like line.
        for line in test_summary.splitlines():
            stripped = line.strip()
            if stripped and ("error" in stripped.lower() or "traceback" in stripped.lower()):
                return stripped[:100]

    return ""


def _extract_error_pattern(debate_rounds: list) -> str:
    """Extract the dominant error pattern from debate rounds.

    Scans Auditor and Executor messages in ``debate_rounds`` for common
    error keywords and returns the most frequently occurring error type
    as a short label string.

    Args:
        debate_rounds: List of debate event dicts (actor/kind/payload or
                       role/content format).

    Returns:
        Error type label such as "ImportError", "SyntaxError",
        "TestFailure", or "" if no recognisable pattern is found.
    """
    # (error_label, keywords_that_trigger_it)
    _PATTERNS: list[tuple[str, tuple[str, ...]]] = [
        ("ImportError",    ("modulenotfounderror", "importerror", "no module named")),
        ("SyntaxError",    ("syntaxerror",)),
        ("PermissionError", ("permissionerror",)),
        ("FileNotFoundError", ("filenotfounderror",)),
        ("TimeoutError",   ("timeout", "timed out")),
        ("AssertionError", ("assertionerror",)),
        ("TestFailure",    ("failed", "test_failed",)),
        ("RuntimeError",   ("runtimeerror", "traceback")),
    ]

    counts: dict[str, int] = {}

    for event in debate_rounds:
        if not isinstance(event, dict):
            continue
        # Support both actor/kind/payload and role/content formats.
        actor = str(event.get("actor", event.get("role", ""))).lower()
        kind = str(event.get("kind", ""))
        payload = event.get("payload", {})

        # Gather text to scan.
        text_parts: list[str] = []
        if isinstance(payload, dict):
            text_parts.append(str(payload.get("test_summary", "")))
            text_parts.append(str(payload.get("trace_preview", "")))
        text_parts.append(str(event.get("content", "")))
        combined = " ".join(text_parts).lower()

        if not combined.strip():
            continue

        for label, keywords in _PATTERNS:
            for kw in keywords:
                if kw in combined:
                    counts[label] = counts.get(label, 0) + 1
                    break  # count each label once per event

    if not counts:
        return ""

    # Return the label with the highest frequency.
    return max(counts, key=lambda k: counts[k])


def _extract_fix_applied(debate_rounds: list) -> str:
    """Extract a brief description of what fix was applied in the final passing round.

    If the final Auditor verdict is PASS, summarises the change by comparing
    the final Executor execution result with previous failure hints.

    Args:
        debate_rounds: List of debate event dicts.

    Returns:
        A short description of the fix, e.g. "added missing import",
        or "" if indeterminate.
    """
    verdicts: list[dict] = []
    executions: list[dict] = []

    for event in debate_rounds:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind", ""))
        actor = str(event.get("actor", event.get("role", ""))).lower()
        payload = event.get("payload", {})
        if not isinstance(payload, dict):
            continue

        if kind == "verdict" and "auditor" in actor:
            verdicts.append(payload)
        elif kind == "execution" and "executor" in actor:
            executions.append(payload)

    if not verdicts:
        return ""

    final_verdict = str(verdicts[-1].get("verdict", "")).upper()
    if final_verdict != "PASS":
        return ""

    # Look for the last execution result (should be exit_code 0 on PASS).
    if executions:
        last_exec = executions[-1]
        exit_code = last_exec.get("exit_code", -1)
        passed = last_exec.get("test_passed", 0)
        failed = last_exec.get("test_failed", 0)
        if exit_code == 0 and failed == 0:
            # Check whether earlier rounds had failures to determine what changed.
            had_prior_failures = any(
                e.get("exit_code", 0) != 0 or e.get("test_failed", 0) > 0
                for e in executions[:-1]
            )
            had_import_error = any(
                "modulenotfounderror" in str(e.get("test_summary", "")).lower()
                or "importerror" in str(e.get("test_summary", "")).lower()
                for e in executions[:-1]
            )
            had_syntax_error = any(
                "syntaxerror" in str(e.get("test_summary", "")).lower()
                for e in executions[:-1]
            )
            had_assertion = any(
                "assertionerror" in str(e.get("test_summary", "")).lower()
                or "assert" in str(e.get("test_summary", "")).lower()
                for e in executions[:-1]
            )

            if had_import_error:
                return "added missing import"
            if had_syntax_error:
                return "fixed syntax error"
            if had_assertion:
                return "fixed failing assertions"
            if had_prior_failures:
                return f"resolved errors ({passed} tests passing)"
            return f"first-pass success ({passed} tests passing)"

    # Fallback: use final auditor trace.
    trace = str(verdicts[-1].get("trace_preview", ""))
    return trace[:80] if trace else ""


def _extract_library_used(goal: str, files: dict) -> str:
    """Detect the primary library/framework from goal text and file contents.

    Uses simple keyword matching — checks both the mission goal string and
    any file content strings provided.  Returns the first match found.

    Args:
        goal:  The original mission task/goal string.
        files: Dict mapping filename → file content string.  May be empty.

    Returns:
        Library name as a lowercase string, e.g. "flask", "pytest",
        "numpy", or "" if nothing recognised.
    """
    # Ordered list: (label, keywords).  Earlier entries win on ties.
    _LIBRARIES: list[tuple[str, tuple[str, ...]]] = [
        ("flask",     ("flask",)),
        ("fastapi",   ("fastapi", "fast api")),
        ("django",    ("django",)),
        ("numpy",     ("numpy", "import numpy", "np.")),
        ("pandas",    ("pandas", "import pandas", "pd.")),
        ("pytest",    ("pytest", "import pytest")),
        ("requests",  ("requests", "import requests")),
        ("sqlalchemy", ("sqlalchemy",)),
        ("asyncio",   ("asyncio", "async def", "await ")),
        ("aiohttp",   ("aiohttp",)),
        ("pydantic",  ("pydantic",)),
        ("torch",     ("torch", "pytorch", "import torch")),
        ("tensorflow", ("tensorflow", "import tensorflow", "import tf")),
        ("sklearn",   ("sklearn", "scikit-learn", "from sklearn")),
        ("click",     ("click", "import click")),
        ("typer",     ("typer", "import typer")),
        ("redis",     ("redis", "import redis")),
        ("celery",    ("celery", "import celery")),
        ("grpc",      ("grpc", "import grpc")),
        ("zmq",       ("zmq", "import zmq", "zeromq")),
    ]

    search_text = goal.lower()
    for content in files.values():
        if isinstance(content, str):
            search_text += " " + content.lower()

    for label, keywords in _LIBRARIES:
        for kw in keywords:
            if kw in search_text:
                return label

    return ""


class EpisodeWriter:
    """Convert War Room mission results into episodic memory entries.

    Wraps MemoryStore.write_episode() with domain-specific logic for
    building transcript summaries, findings, lessons, and embeddings
    from raw debate data.

    Usage::

        writer = EpisodeWriter(store=store, embedding_engine=engine)
        episode_id = writer.write_mission_episode(
            mission_id="m-001",
            task="Build a Flask REST API",
            target_name="flask-api",
            target_type="python-app",
            final_verdict="PASS",
            final_score=0.92,
            rounds_taken=2,
            debate_events=[...],
        )
    """

    def __init__(self, store: "MemoryStore", embedding_engine: "EmbeddingEngine") -> None:
        self._store = store
        self._embedding_engine = embedding_engine

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def write_mission_episode(
        self,
        mission_id: str,
        task: str,
        target_name: str,
        target_type: str,
        final_verdict: str,
        final_score: float,
        rounds_taken: int,
        debate_events: list[dict],
        scribe_summary: str | None = None,
        scribe_findings: list[str] | None = None,
        files: dict | None = None,
    ) -> int:
        """Convert mission results into an episodic memory entry.

        Args:
            mission_id:      UUID / string key for the mission (FK to missions).
            task:            Original task description sent to the Architect.
            target_name:     Human-readable name for the target (e.g. 'flask-api').
            target_type:     Target classification (e.g. 'python-app', 'binary').
            final_verdict:   "PASS" or "FAIL".
            final_score:     Auditor confidence score 0.0–1.0.
            rounds_taken:    Total debate rounds consumed.
            debate_events:   Raw events list from DebateSitrep (each is a dict
                             with at minimum 'role' and 'content' keys).
            scribe_summary:  Optional compressed summary (compiled by referee; Scribe deprecated Sprint 17).
            scribe_findings: Optional list of findings (compiled by referee; Scribe deprecated Sprint 17).
            files:           Optional dict mapping filename → content string for
                             library detection via _extract_library_used.

        Returns:
            The new episode row ID, or -1 if a duplicate already exists.
        """
        transcript_summary = self._build_transcript_summary(
            debate_events=debate_events,
            scribe_summary=scribe_summary,
        )
        key_findings = self._build_key_findings(
            debate_events=debate_events,
            scribe_findings=scribe_findings,
        )

        # Extract structured metadata fields (informational; never crash).
        error_pattern = _extract_error_pattern(debate_events)
        fix_applied = _extract_fix_applied(debate_events)
        library_used = _extract_library_used(task, files or {})

        lessons_learned = self._build_lessons_learned(
            final_verdict=final_verdict,
            final_score=final_score,
            rounds_taken=rounds_taken,
            debate_events=debate_events,
            error_pattern=error_pattern,
            fix_applied=fix_applied,
            library_used=library_used,
        )

        embedding = self._generate_embedding(
            target_type=target_type,
            key_findings=key_findings,
            transcript_summary=transcript_summary,
        )
        if embedding is None:
            # Embedding failed — skip the episode (graceful degradation).
            return -1

        mission_pass = final_verdict.upper() == "PASS"

        episode_id = self._store.write_episode(
            mission_id=mission_id,
            target_name=target_name,
            target_type=target_type,
            mission_pass=mission_pass,
            final_score=final_score,
            debate_round_count=rounds_taken,
            transcript_summary=transcript_summary,
            key_findings=key_findings,
            lessons_learned=lessons_learned,
            embedding=embedding,
        )

        if episode_id == -1:
            logger.debug(
                "Episode already exists for mission %s — skipped (duplicate).",
                mission_id,
            )
        else:
            logger.info(
                "Episode %d written for mission %s (verdict=%s, score=%.2f, rounds=%d).",
                episode_id,
                mission_id,
                final_verdict,
                final_score,
                rounds_taken,
            )

        return episode_id

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _build_transcript_summary(
        self,
        debate_events: list[dict],
        scribe_summary: str | None,
    ) -> str:
        """Return a structured transcript summary capped at _MAX_SUMMARY_CHARS.

        Extracts round-by-round progression from debate events rather than
        storing raw Scribe JSON.  The summary is designed to be *actionable*
        when retrieved and injected into a future Sapper prompt — it tells a
        future mission what happened (scores, exec results) not what the LLM
        literally said.
        """
        parts: list[str] = []

        # Collect structured data from events.
        verdicts: list[dict] = []
        executions: list[dict] = []
        parse_failures = 0

        for event in debate_events:
            actor = str(event.get("actor", event.get("role", ""))).lower()
            kind = str(event.get("kind", ""))
            payload = event.get("payload", {})
            if not isinstance(payload, dict):
                continue

            if kind == "verdict" and "auditor" in actor:
                verdicts.append(payload)
            elif kind == "execution" and "executor" in actor:
                executions.append(payload)
            elif kind == "submission" and "sapper" in actor:
                if not payload.get("parse_ok", True):
                    parse_failures += 1

        # Round-by-round score progression.
        if verdicts:
            scores = []
            for v in verdicts:
                rnd = v.get("round", "?")
                sc = v.get("score", 0)
                vrd = str(v.get("verdict", "?")).upper()
                scores.append(f"R{rnd}:{vrd}({sc:.1f})" if isinstance(sc, (int, float)) else f"R{rnd}:{vrd}")
            parts.append("Scores: " + " -> ".join(scores))

        # Execution results (what actually happened when code ran).
        for ex in executions:
            rnd = ex.get("round", "?")
            exit_code = ex.get("exit_code", -1)
            timed_out = ex.get("timed_out", False)
            passed = ex.get("test_passed", 0)
            failed = ex.get("test_failed", 0)
            summary = str(ex.get("test_summary", ""))[:80]

            if timed_out:
                parts.append(f"R{rnd} exec: TIMEOUT")
            elif exit_code != 0:
                parts.append(f"R{rnd} exec: exit={exit_code} tests={passed}ok/{failed}fail {summary}")
            else:
                parts.append(f"R{rnd} exec: OK tests={passed}ok/{failed}fail")

        if parse_failures:
            parts.append(f"Parse failures: {parse_failures}")

        # Auditor trace from final verdict (the most actionable feedback).
        if verdicts:
            final_trace = str(verdicts[-1].get("trace_preview", ""))
            if final_trace:
                parts.append(f"Final feedback: {final_trace[:120]}")

        if not parts:
            # Fallback: use referee summary if structured extraction found nothing.
            if scribe_summary:
                return scribe_summary[:_MAX_SUMMARY_CHARS]
            return ""

        return " | ".join(parts)[:_MAX_SUMMARY_CHARS]

    def _build_key_findings(
        self,
        debate_events: list[dict],
        scribe_findings: list[str] | None,
    ) -> list[str]:
        """Return a list of key findings, capped at _MAX_FINDINGS items.

        Each finding is truncated to _MAX_FINDING_CHARS characters.

        Preference order:
        1. scribe_findings (trusted; compiled by referee since Sprint 17).
        2. Extract from the last sapper submission in debate_events — split
           on newlines, treat non-empty lines as candidate findings.
        """
        if scribe_findings is not None:
            findings = [f[:_MAX_FINDING_CHARS] for f in scribe_findings]
            return findings[:_MAX_FINDINGS]

        # Fallback: extract from last sapper submission.
        last_sapper_content: str = ""
        for event in reversed(debate_events):
            role = str(event.get("role", event.get("from", ""))).lower()
            content = str(event.get("content", "")).strip()
            if "sapper" in role and content:
                last_sapper_content = content
                break

        if not last_sapper_content:
            return []

        lines = [line.strip() for line in last_sapper_content.splitlines() if line.strip()]
        findings = [line[:_MAX_FINDING_CHARS] for line in lines]
        return findings[:_MAX_FINDINGS]

    @staticmethod
    def _build_lessons_learned(
        final_verdict: str,
        final_score: float,
        rounds_taken: int,
        debate_events: list[dict] | None = None,
        error_pattern: str = "",
        fix_applied: str = "",
        library_used: str = "",
    ) -> str:
        """Extract actionable lessons from debate events and outcome metrics.

        Instead of generic templates, this inspects execution results and
        auditor feedback to produce lessons a future Sapper can act on, e.g.:
        - "Use in-memory dict instead of SQLAlchemy (not in sandbox)"
        - "Include conftest.py with proper fixtures"
        - "Tests must import from correct module path"

        Structured metadata fields (error_pattern, fix_applied, library_used)
        are appended as a compact block so they can be recovered from the
        lessons_learned TEXT column without requiring a schema change.
        """
        verdict_upper = final_verdict.upper()
        lessons: list[str] = []

        # Header with outcome metrics.
        lessons.append(
            f"{verdict_upper} (score {final_score:.2f}, {rounds_taken} rounds)."
        )

        if not debate_events:
            debate_events = []

        # Extract actionable signals from events.
        exec_failures: list[str] = []
        auditor_traces: list[str] = []
        score_trend: list[float] = []

        for event in debate_events:
            actor = str(event.get("actor", event.get("role", ""))).lower()
            kind = str(event.get("kind", ""))
            payload = event.get("payload", {})
            if not isinstance(payload, dict):
                continue

            if kind == "execution":
                exit_code = payload.get("exit_code", 0)
                timed_out = payload.get("timed_out", False)
                test_failed = payload.get("test_failed", 0)
                test_summary = str(payload.get("test_summary", ""))

                if timed_out:
                    exec_failures.append("Code execution timed out")
                elif exit_code != 0:
                    # Extract the most informative part of test_summary.
                    hint = _extract_error_hint(test_summary)
                    if hint:
                        exec_failures.append(hint)
                    elif test_failed:
                        exec_failures.append(f"{test_failed} test(s) failed")

            elif kind == "verdict" and "auditor" in actor:
                trace = str(payload.get("trace_preview", ""))
                score = payload.get("score")
                if isinstance(score, (int, float)):
                    score_trend.append(float(score))
                if trace:
                    auditor_traces.append(trace)

        # Lesson: execution problems (most actionable).
        seen = set()
        for failure in exec_failures:
            if failure not in seen:
                lessons.append(failure)
                seen.add(failure)
            if len(lessons) >= 4:
                break

        # Lesson: score improvement trend.
        if len(score_trend) >= 2:
            if score_trend[-1] > score_trend[0]:
                lessons.append(
                    f"Score improved {score_trend[0]:.1f} -> {score_trend[-1]:.1f} across rounds"
                )
            elif score_trend[-1] < score_trend[0]:
                lessons.append(
                    f"Score degraded {score_trend[0]:.1f} -> {score_trend[-1]:.1f} — revisions hurt"
                )

        # Lesson: final auditor feedback (truncated).
        if auditor_traces:
            final_trace = auditor_traces[-1][:120]
            lessons.append(f"Auditor: {final_trace}")

        base = " | ".join(lessons)

        # Append structured metadata block for error_pattern, fix_applied,
        # library_used.  Stored inline in lessons_learned TEXT so no schema
        # change is required.  Format: " [meta: error=X fix=Y lib=Z]"
        meta_parts: list[str] = []
        if error_pattern:
            meta_parts.append(f"error={error_pattern}")
        if fix_applied:
            meta_parts.append(f"fix={fix_applied}")
        if library_used:
            meta_parts.append(f"lib={library_used}")

        if meta_parts:
            base = base + " [meta: " + " ".join(meta_parts) + "]"

        return base[:_MAX_SUMMARY_CHARS]

    def _generate_embedding(
        self,
        target_type: str,
        key_findings: list[str],
        transcript_summary: str,
    ) -> list[float] | None:
        """Generate a 384-dim embedding for the episode.

        Composite input:
            "{target_type}: {finding1} {finding2} ... {findingN} {summary[:500]}"

        Returns None (and logs a warning) if the embedding engine raises.
        """
        findings_str = " ".join(key_findings[:5])
        composite = f"{target_type}: {findings_str} {transcript_summary[:_MAX_SUMMARY_CHARS]}"

        try:
            return self._embedding_engine.embed_text(composite)
        except Exception as exc:
            logger.warning(
                "EmbeddingEngine raised during episode write — skipping episode. "
                "Error: %s",
                exc,
            )
            return None
