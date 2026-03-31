#!/usr/bin/env python3
"""
Hekaton Mission Report Generator
Generates Markdown or HTML mission reports from PostgreSQL or JSONL debate logs.
"""

import argparse
import glob
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

class RoundData:
    def __init__(
        self,
        round_number: int,
        architect_preview: str = "",
        architect_latency_ms: int = 0,
        architect_tokens: int = 0,
        sapper_preview: str = "",
        sapper_latency_ms: int = 0,
        sapper_tokens: int = 0,
        sapper_verdict: str = "",
        auditor_preview: str = "",
        auditor_latency_ms: int = 0,
        auditor_tokens: int = 0,
        auditor_verdict: str = "",
        auditor_score: float = 0.0,
        executor_exit_code: Optional[int] = None,
        executor_test_summary: str = "",
    ):
        self.round_number = round_number
        self.architect_preview = architect_preview
        self.architect_latency_ms = architect_latency_ms
        self.architect_tokens = architect_tokens
        self.sapper_preview = sapper_preview
        self.sapper_latency_ms = sapper_latency_ms
        self.sapper_tokens = sapper_tokens
        self.sapper_verdict = sapper_verdict
        self.auditor_preview = auditor_preview
        self.auditor_latency_ms = auditor_latency_ms
        self.auditor_tokens = auditor_tokens
        self.auditor_verdict = auditor_verdict
        self.auditor_score = auditor_score
        self.executor_exit_code = executor_exit_code
        self.executor_test_summary = executor_test_summary


class MissionData:
    def __init__(self):
        self.mission_id: str = "unknown"
        self.target: str = ""
        self.formation: str = ""
        self.result: str = "UNKNOWN"
        self.final_score: float = 0.0
        self.rounds_count: int = 0
        self.runtime_seconds: float = 0.0
        self.started_at: Optional[datetime] = None
        self.gate: str = ""
        self.config: dict = {}
        self.rounds: list[RoundData] = []
        self.sitrep: dict = {}
        self.memory: dict = {}
        self.raw_transcript: str = ""
        self.scribe_summary: str = ""
        self.task: str = ""
        self.source: str = "unknown"  # "db" or "jsonl" or "evidence"


# ---------------------------------------------------------------------------
# Cost estimation
# ---------------------------------------------------------------------------

# Rough token cost estimates: local models = ~$0.0002/1K tokens (GPU amortized)
# Gemini Flash API = $0.00015/1K input, $0.0006/1K output
LOCAL_COST_PER_1K = 0.0002
GEMINI_COST_PER_1K_IN = 0.00015
GEMINI_COST_PER_1K_OUT = 0.0006


def estimate_cost(mission: MissionData) -> float:
    """Estimate API/GPU cost for a mission based on token counts."""
    total_tokens = sum(
        (r.architect_tokens or 0) + (r.sapper_tokens or 0) + (r.auditor_tokens or 0)
        for r in mission.rounds
    )
    if total_tokens == 0:
        # Fall back to rough estimate from runtime
        total_tokens = int(mission.runtime_seconds * 40)  # ~40 tokens/sec avg
    return total_tokens * LOCAL_COST_PER_1K / 1000


# ---------------------------------------------------------------------------
# Score bar renderer
# ---------------------------------------------------------------------------

def score_bar(score: float, width: int = 10) -> str:
    """Render a text progress bar for a score 0.0–1.0."""
    filled = math.floor(score * width)
    empty = width - filled
    return "█" * filled + "░" * empty


# ---------------------------------------------------------------------------
# PostgreSQL loader
# ---------------------------------------------------------------------------

def load_from_db(mission_id: str, db_url: str) -> Optional[MissionData]:
    """Load mission data from PostgreSQL. Returns None on failure."""
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError:
        return None

    try:
        conn = psycopg2.connect(db_url)
        conn.autocommit = True
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        # Core mission row
        cur.execute(
            """
            SELECT mission_id, target, mode, success, final_auditor_score,
                   debate_rounds_count, runtime_seconds, started_at, completed_at,
                   formations, config, phase
            FROM missions
            WHERE mission_id = %s
            LIMIT 1
            """,
            (mission_id,),
        )
        row = cur.fetchone()
        if row is None:
            conn.close()
            return None

        md = MissionData()
        md.source = "db"
        md.mission_id = row["mission_id"]
        md.target = (row["target"] or "")[:120]
        md.formation = ", ".join(row["formations"] or []) or "default"
        md.result = "PASS" if row["success"] else "FAIL"
        md.final_score = float(row["final_auditor_score"] or 0.0)
        md.rounds_count = int(row["debate_rounds_count"] or 0)
        md.runtime_seconds = float(row["runtime_seconds"] or 0.0)
        md.started_at = row["started_at"]
        md.gate = row["phase"] or ""
        md.config = row["config"] or {}

        # Debate rounds
        cur.execute(
            """
            SELECT round_number, persona, content, verdict, score,
                   token_count, latency_ms, model_id
            FROM debate_rounds
            WHERE mission_id = %s
            ORDER BY round_number, persona
            """,
            (mission_id,),
        )
        raw_rounds = cur.fetchall()

        # Group by round_number
        rounds_map: dict[int, RoundData] = {}
        for r in raw_rounds:
            rn = int(r["round_number"])
            if rn not in rounds_map:
                rounds_map[rn] = RoundData(round_number=rn)
            rd = rounds_map[rn]
            persona = (r["persona"] or "").lower()
            content = (r["content"] or "")
            latency = int(r["latency_ms"] or 0)
            tokens = int(r["token_count"] or 0)
            verdict = (r["verdict"] or "").upper()
            score = float(r["score"] or 0.0)

            if "architect" in persona:
                rd.architect_preview = content[:500]
                rd.architect_latency_ms = latency
                rd.architect_tokens = tokens
            elif "sapper" in persona:
                rd.sapper_preview = content[:1000]
                rd.sapper_latency_ms = latency
                rd.sapper_tokens = tokens
                rd.sapper_verdict = verdict
            elif "auditor" in persona:
                rd.auditor_preview = content[:500]
                rd.auditor_latency_ms = latency
                rd.auditor_tokens = tokens
                rd.auditor_verdict = verdict
                rd.auditor_score = score

        md.rounds = [rounds_map[k] for k in sorted(rounds_map.keys())]

        # SITREP scores
        cur.execute(
            """
            SELECT overall_score, grounding_score, completeness_score,
                   specificity_score, consistency_score
            FROM sitrep_scores
            WHERE mission_id = %s
            ORDER BY scored_at DESC
            LIMIT 1
            """,
            (mission_id,),
        )
        sitrep_row = cur.fetchone()
        if sitrep_row:
            md.sitrep = dict(sitrep_row)

        # Memory episode
        cur.execute(
            """
            SELECT transcript_summary, key_findings, lessons_learned
            FROM memory_episodes
            WHERE mission_id = %s
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (mission_id,),
        )
        mem_row = cur.fetchone()
        if mem_row:
            md.memory = {
                "transcript_summary": mem_row["transcript_summary"] or "",
                "key_findings": mem_row["key_findings"] or [],
                "lessons_learned": mem_row["lessons_learned"] or "",
            }

        conn.close()
        return md

    except Exception as exc:
        sys.stderr.write(f"[DB] Error loading mission {mission_id}: {exc}\n")
        return None


def list_missions_from_db(db_url: str, since: Optional[str] = None, until: Optional[str] = None) -> list[dict]:
    """Return a list of missions as dicts for --list and --batch modes."""
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError:
        return []

    try:
        conn = psycopg2.connect(db_url)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        where_clauses = []
        params = []
        if since:
            where_clauses.append("started_at >= %s")
            params.append(since)
        if until:
            where_clauses.append("started_at <= %s")
            params.append(until + " 23:59:59")

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        cur.execute(
            f"""
            SELECT mission_id, target, success, final_auditor_score,
                   debate_rounds_count, runtime_seconds, started_at, phase
            FROM missions
            {where_sql}
            ORDER BY started_at DESC
            """,
            params,
        )
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows
    except Exception as exc:
        sys.stderr.write(f"[DB] Error listing missions: {exc}\n")
        return []


# ---------------------------------------------------------------------------
# JSONL loader
# ---------------------------------------------------------------------------

def load_from_jsonl(jsonl_path: str) -> Optional[MissionData]:
    """
    Parse a debate JSONL file and reconstruct mission data.
    Optionally loads a matching evidence_*.json in the same directory.
    """
    path = Path(jsonl_path)
    if not path.exists():
        sys.stderr.write(f"[JSONL] File not found: {jsonl_path}\n")
        return None

    md = MissionData()
    md.source = "jsonl"

    events = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError as exc:
        sys.stderr.write(f"[JSONL] Cannot read {jsonl_path}: {exc}\n")
        return None

    if not events:
        sys.stderr.write(f"[JSONL] Empty file: {jsonl_path}\n")
        return None

    # Try to locate a matching evidence file in the same directory
    ts_suffix = path.stem.replace("debate_", "")  # e.g. 20260323T041036Z
    evidence_candidates = sorted(path.parent.glob(f"evidence_{ts_suffix}*.json"))
    if not evidence_candidates:
        # Try any evidence file in same dir as fallback
        evidence_candidates = sorted(path.parent.glob("evidence_*.json"))

    evidence: dict = {}
    if evidence_candidates:
        try:
            with open(evidence_candidates[0]) as fh:
                evidence = json.load(fh)
        except Exception:
            pass

    # Parse events into structured rounds
    rounds_map: dict[int, RoundData] = {}
    current_round = 1
    debate_start_ts: Optional[datetime] = None
    debate_end_ts: Optional[datetime] = None
    gate = ""

    # Track per-round LLM timing: keyed by (actor_lower, round)
    request_ts: dict[tuple, datetime] = {}

    def parse_ts(ts_str: str) -> Optional[datetime]:
        if not ts_str:
            return None
        try:
            return datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        except Exception:
            return None

    for ev in events:
        actor = ev.get("actor", "")
        actor_lower = actor.lower()
        event_name = ev.get("event", "")
        ts = parse_ts(ev.get("ts", ""))
        gate = ev.get("gate", gate)

        if event_name == "DEBATE_START":
            debate_start_ts = ts
            md.task = ev.get("task_preview", "")
            # Extract mission_id-like from IPC addresses if available
            addr = ev.get("addr_sapper_in", "")
            if addr:
                # e.g. ipc:///tmp/hekaton/g8_001_sapper.ipc → g8_001
                base = Path(addr).stem  # g8_001_sapper
                parts = base.rsplit("_", 1)
                if len(parts) == 2:
                    md.mission_id = parts[0]

        elif event_name == "DEBATE_END":
            debate_end_ts = ts
            outcome = ev.get("outcome", "UNKNOWN").upper()
            md.result = "PASS" if outcome == "PASS" else outcome
            md.final_score = float(ev.get("score", 0.0))
            md.rounds_count = int(ev.get("rounds", 0))
            total_ms = float(ev.get("total_ms", 0))
            md.runtime_seconds = total_ms / 1000.0
            if debate_start_ts and ts:
                md.started_at = debate_start_ts

        elif event_name == "LLM_REQUEST":
            if ts:
                request_ts[(actor_lower, current_round)] = ts

        elif event_name == "LLM_RESPONSE":
            latency_ms = int(ev.get("latency_ms", 0))
            response_tokens = int(ev.get("response_tokens", 0))
            if actor_lower not in rounds_map:
                pass  # handled below per DIRECTIVE_SENT / SUBMISSION / VERDICT

        elif event_name == "DIRECTIVE_SENT":
            # Architect sent directive — round 1 always
            preview = ev.get("preview", "")
            rn = 1
            if rn not in rounds_map:
                rounds_map[rn] = RoundData(round_number=rn)
            rd = rounds_map[rn]
            rd.architect_preview = preview[:500]
            # Compute latency from preceding LLM_REQUEST
            req_key = ("architect", rn)
            if req_key in request_ts and ts:
                delta_ms = int((ts - request_ts[req_key]).total_seconds() * 1000)
                rd.architect_latency_ms = delta_ms

        elif event_name == "SUBMISSION":
            rn = int(ev.get("round", current_round))
            current_round = rn
            if rn not in rounds_map:
                rounds_map[rn] = RoundData(round_number=rn)
            rd = rounds_map[rn]
            rd.sapper_preview = ev.get("artifact_preview", ev.get("preview", ""))[:1000]
            rd.sapper_verdict = ev.get("verdict", "").upper()
            req_key = ("sapper", rn)
            if req_key in request_ts and ts:
                delta_ms = int((ts - request_ts[req_key]).total_seconds() * 1000)
                rd.sapper_latency_ms = delta_ms

        elif event_name == "CODE_EXECUTED":
            rn = int(ev.get("round", current_round))
            if rn not in rounds_map:
                rounds_map[rn] = RoundData(round_number=rn)
            rd = rounds_map[rn]
            rd.executor_exit_code = ev.get("exit_code")
            rd.executor_test_summary = ev.get("test_summary", "")

        elif event_name == "VERDICT":
            rn = int(ev.get("round", current_round))
            if rn not in rounds_map:
                rounds_map[rn] = RoundData(round_number=rn)
            rd = rounds_map[rn]
            rd.auditor_verdict = ev.get("verdict", "").upper()
            rd.auditor_score = float(ev.get("score", 0.0))
            trace = ev.get("trace_preview", ev.get("raw_output", ""))
            if isinstance(trace, str):
                rd.auditor_preview = trace[:500]
            req_key = ("auditor", rn)
            if req_key in request_ts and ts:
                delta_ms = int((ts - request_ts[req_key]).total_seconds() * 1000)
                rd.auditor_latency_ms = delta_ms

    md.gate = gate
    md.rounds = [rounds_map[k] for k in sorted(rounds_map.keys())]

    # If we have no rounds_count from DEBATE_END, infer
    if md.rounds_count == 0 and md.rounds:
        md.rounds_count = len(md.rounds)

    # Merge evidence data where available
    if evidence:
        if not md.mission_id or md.mission_id == "unknown":
            md.mission_id = evidence.get("mission_id", md.mission_id)
        if not md.task:
            md.task = evidence.get("task", "")
        if md.result == "UNKNOWN" or not md.result:
            fv = evidence.get("final_verdict", "")
            md.result = "PASS" if fv == "PASS" else (fv or md.result)
        if md.final_score == 0.0:
            md.final_score = float(evidence.get("final_score", 0.0))
        if md.rounds_count == 0:
            md.rounds_count = int(evidence.get("rounds_taken", 0))
        if md.runtime_seconds == 0.0:
            total_ms = float(evidence.get("total_ms", 0))
            md.runtime_seconds = total_ms / 1000.0
        md.raw_transcript = evidence.get("raw_transcript", "")
        md.scribe_summary = evidence.get("scribe_summary", "")
        cfg = evidence.get("config", {})
        if cfg:
            md.config = cfg
        # Fill target from task if empty
        if not md.target:
            md.target = (md.task or "")[:120]

    # Fallback: use task as target
    if not md.target and md.task:
        md.target = md.task[:120]

    # Set started_at from first event timestamp if not set
    if not md.started_at and events:
        md.started_at = parse_ts(events[0].get("ts", ""))

    return md


# ---------------------------------------------------------------------------
# Markdown report renderer
# ---------------------------------------------------------------------------

def render_markdown(md: MissionData) -> str:
    lines = []

    result_label = md.result
    cost = estimate_cost(md)
    date_str = md.started_at.strftime("%Y-%m-%d %H:%M:%S UTC") if md.started_at else "unknown"
    target_display = (md.target or md.task or "unknown")[:100]

    lines.append(f"# Mission Report: {md.mission_id}")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("|-------|-------|")
    lines.append(f"| Target | {target_display} |")
    lines.append(f"| Formation | {md.formation or 'default'} |")
    lines.append(f"| Gate | {md.gate or 'N/A'} |")
    lines.append(f"| Result | {result_label} |")
    lines.append(f"| Score | {md.final_score:.2f} |")
    lines.append(f"| Rounds | {md.rounds_count} |")
    lines.append(f"| Duration | {md.runtime_seconds:.1f}s |")
    lines.append(f"| Cost | ${cost:.4f} |")
    lines.append(f"| Date | {date_str} |")
    lines.append("")

    # Debate timeline
    if md.rounds:
        lines.append("## Debate Timeline")
        lines.append("")
        for rd in md.rounds:
            lines.append(f"### Round {rd.round_number}")
            lines.append("")

            if rd.architect_preview:
                latency_str = f"{rd.architect_latency_ms}ms" if rd.architect_latency_ms else "N/A"
                tokens_str = f"{rd.architect_tokens} tokens" if rd.architect_tokens else ""
                meta = ", ".join(filter(None, [latency_str, tokens_str]))
                lines.append(f"**Architect** ({meta})")
                preview = rd.architect_preview[:500]
                lines.append(f"> {preview}")
                lines.append("")

            if rd.sapper_preview:
                latency_str = f"{rd.sapper_latency_ms}ms" if rd.sapper_latency_ms else "N/A"
                tokens_str = f"{rd.sapper_tokens} tokens" if rd.sapper_tokens else ""
                meta = ", ".join(filter(None, [latency_str, tokens_str]))
                lines.append(f"**Sapper** ({meta})")
                preview = rd.sapper_preview[:1000]
                lines.append(f"> {preview}")
                lines.append("")

            if rd.executor_exit_code is not None:
                exit_icon = "PASS" if rd.executor_exit_code == 0 else "FAIL"
                test_note = f" — {rd.executor_test_summary}" if rd.executor_test_summary else ""
                lines.append(f"**Executor** — exit {rd.executor_exit_code} [{exit_icon}]{test_note}")
                lines.append("")

            if rd.auditor_verdict or rd.auditor_preview:
                verdict_str = rd.auditor_verdict or "?"
                score_str = f"{rd.auditor_score:.2f}" if rd.auditor_score else "0.00"
                latency_str = f"{rd.auditor_latency_ms}ms" if rd.auditor_latency_ms else "N/A"
                lines.append(f"**Auditor** — {verdict_str} ({score_str}) ({latency_str})")
                if rd.auditor_preview:
                    lines.append(f"> {rd.auditor_preview[:500]}")
                lines.append("")

    # Score progression
    if md.rounds:
        lines.append("## Score Progression")
        lines.append("")
        for rd in md.rounds:
            score = rd.auditor_score
            bar = score_bar(score, 10)
            verdict_tag = f" {rd.auditor_verdict}" if rd.auditor_verdict in ("PASS", "FAIL") else ""
            lines.append(f"Round {rd.round_number}: {bar} {score:.2f}{verdict_tag}")
        lines.append("")

    # SITREP quality
    if md.sitrep:
        lines.append("## SITREP Quality")
        lines.append("")
        lines.append("| Dimension | Score |")
        lines.append("|-----------|-------|")
        lines.append(f"| Grounding | {md.sitrep.get('grounding_score', 'N/A')} |")
        lines.append(f"| Completeness | {md.sitrep.get('completeness_score', 'N/A')} |")
        lines.append(f"| Specificity | {md.sitrep.get('specificity_score', 'N/A')} |")
        lines.append(f"| Consistency | {md.sitrep.get('consistency_score', 'N/A')} |")
        lines.append(f"| **Overall** | **{md.sitrep.get('overall_score', 'N/A')}** |")
        lines.append("")

    # Memory episode
    if md.memory:
        lines.append("## Memory Episode")
        lines.append("")
        findings = md.memory.get("key_findings", [])
        if findings:
            lines.append("**Key Findings:**")
            for f in findings:
                lines.append(f"- {f}")
            lines.append("")
        lessons = md.memory.get("lessons_learned", "")
        if lessons:
            lines.append(f"**Lessons Learned:** {lessons}")
            lines.append("")

    # Scribe summary (JSONL source fallback for SITREP-like content)
    elif md.scribe_summary and not md.sitrep:
        lines.append("## Scribe Summary")
        lines.append("")
        # scribe_summary may be a JSON string — unwrap if so
        summary_text = md.scribe_summary
        if summary_text.startswith("{") or summary_text.startswith("["):
            try:
                obj = json.loads(summary_text)
                if isinstance(obj, dict):
                    findings = obj.get("findings", [])
                    if findings:
                        lines.append("**Findings:**")
                        for f in findings:
                            lines.append(f"- {f}")
                        lines.append("")
            except json.JSONDecodeError:
                lines.append(summary_text[:600])
        else:
            lines.append(summary_text[:600])
        lines.append("")

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines.append("---")
    lines.append(f"*Generated {now_str} by Hekaton Mission Report Generator*")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML report renderer
# ---------------------------------------------------------------------------

# Minimal Chart.js (v4.4.3) — minified inline bundle is too large to embed.
# We use a data-URI approach with a bundled minimal chart renderer instead.
# For self-contained HTML we write a tiny SVG-based score chart in pure JS/SVG.

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Mission Report: {mission_id}</title>
<style>
  :root {{
    --bg: #0d1117;
    --surface: #161b22;
    --surface2: #21262d;
    --border: #30363d;
    --text: #c9d1d9;
    --text-dim: #8b949e;
    --accent: #58a6ff;
    --pass-color: #3fb950;
    --fail-color: #f85149;
    --warn-color: #d29922;
    --font-mono: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', 'Consolas', monospace;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    font-size: 14px;
    line-height: 1.6;
    padding: 2rem;
    max-width: 1100px;
    margin: 0 auto;
  }}
  h1 {{ font-size: 1.75rem; color: var(--accent); margin-bottom: 1.5rem; font-family: var(--font-mono); }}
  h2 {{ font-size: 1.2rem; color: var(--text); margin: 2rem 0 1rem; border-bottom: 1px solid var(--border); padding-bottom: 0.4rem; }}
  h3 {{ font-size: 1rem; color: var(--accent); margin: 1.2rem 0 0.6rem; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--surface); border-radius: 6px; overflow: hidden; margin-bottom: 1rem; }}
  th, td {{ padding: 0.5rem 0.75rem; text-align: left; border-bottom: 1px solid var(--border); }}
  th {{ background: var(--surface2); color: var(--text-dim); font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.05em; }}
  td:first-child {{ color: var(--text-dim); width: 160px; }}
  .badge {{
    display: inline-block;
    padding: 2px 10px;
    border-radius: 12px;
    font-size: 0.75rem;
    font-weight: 700;
    font-family: var(--font-mono);
    letter-spacing: 0.05em;
  }}
  .badge-pass {{ background: #1a3a1e; color: var(--pass-color); border: 1px solid var(--pass-color); }}
  .badge-fail {{ background: #3d0f0f; color: var(--fail-color); border: 1px solid var(--fail-color); }}
  .badge-maxrounds {{ background: #2a1f00; color: var(--warn-color); border: 1px solid var(--warn-color); }}
  .badge-unknown {{ background: var(--surface2); color: var(--text-dim); border: 1px solid var(--border); }}
  details {{ background: var(--surface); border: 1px solid var(--border); border-radius: 6px; margin-bottom: 0.75rem; }}
  summary {{
    padding: 0.6rem 0.9rem;
    cursor: pointer;
    font-family: var(--font-mono);
    font-size: 0.85rem;
    user-select: none;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }}
  summary::-webkit-details-marker {{ display: none; }}
  summary::before {{ content: "▶"; font-size: 0.7rem; transition: transform 0.15s; }}
  details[open] summary::before {{ transform: rotate(90deg); }}
  .round-body {{ padding: 0.75rem 1rem; border-top: 1px solid var(--border); }}
  .persona-block {{ margin-bottom: 1rem; }}
  .persona-label {{
    font-family: var(--font-mono);
    font-size: 0.8rem;
    font-weight: 700;
    color: var(--text-dim);
    margin-bottom: 0.3rem;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }}
  .persona-architect {{ color: #79c0ff; }}
  .persona-sapper {{ color: #56d364; }}
  .persona-auditor {{ color: #ffa657; }}
  .persona-executor {{ color: #a5a5a5; }}
  pre {{
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 0.6rem 0.8rem;
    font-family: var(--font-mono);
    font-size: 0.78rem;
    white-space: pre-wrap;
    word-break: break-word;
    color: var(--text);
    max-height: 300px;
    overflow-y: auto;
  }}
  .score-chart-wrap {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 1rem;
    margin-bottom: 1rem;
  }}
  svg.score-chart {{ display: block; width: 100%; height: 180px; }}
  .footer {{ color: var(--text-dim); font-size: 0.75rem; margin-top: 2rem; border-top: 1px solid var(--border); padding-top: 0.75rem; }}
  .meta-tag {{ color: var(--text-dim); font-size: 0.75rem; font-family: var(--font-mono); }}
</style>
</head>
<body>
<h1>Mission Report: {mission_id}</h1>

<h2>Summary</h2>
<table>
<thead><tr><th>Field</th><th>Value</th></tr></thead>
<tbody>
<tr><td>Target</td><td>{target}</td></tr>
<tr><td>Formation</td><td>{formation}</td></tr>
<tr><td>Gate</td><td>{gate}</td></tr>
<tr><td>Result</td><td><span class="badge {result_badge_class}">{result}</span></td></tr>
<tr><td>Score</td><td>{final_score:.2f}</td></tr>
<tr><td>Rounds</td><td>{rounds_count}</td></tr>
<tr><td>Duration</td><td>{runtime_seconds:.1f}s</td></tr>
<tr><td>Cost</td><td>${cost:.4f}</td></tr>
<tr><td>Date</td><td>{date_str}</td></tr>
</tbody>
</table>

{score_chart_html}

{debate_html}

{sitrep_html}

{memory_html}

<p class="footer">Generated {now_str} by Hekaton Mission Report Generator</p>
</body>
</html>
"""


def _verdict_badge_class(verdict: str) -> str:
    v = verdict.upper()
    if v == "PASS":
        return "badge-pass"
    if v in ("FAIL", "LLM_ERROR"):
        return "badge-fail"
    if v == "MAX_ROUNDS":
        return "badge-maxrounds"
    return "badge-unknown"


def _score_chart_svg(rounds: list[RoundData]) -> str:
    """Render an inline SVG line chart of Auditor score progression."""
    if not rounds:
        return ""

    width = 600
    height = 140
    padding_left = 40
    padding_right = 20
    padding_top = 15
    padding_bottom = 30

    plot_w = width - padding_left - padding_right
    plot_h = height - padding_top - padding_bottom

    scores = [r.auditor_score for r in rounds]
    n = len(scores)

    def x_pos(i: int) -> float:
        if n == 1:
            return padding_left + plot_w / 2
        return padding_left + (i / (n - 1)) * plot_w

    def y_pos(s: float) -> float:
        return padding_top + plot_h - s * plot_h

    # Build polyline points
    pts = " ".join(f"{x_pos(i):.1f},{y_pos(s):.1f}" for i, s in enumerate(scores))

    # Y-axis gridlines at 0, 0.25, 0.5, 0.75, 1.0
    gridlines = []
    for tick in [0, 0.25, 0.5, 0.75, 1.0]:
        yp = y_pos(tick)
        gridlines.append(
            f'<line x1="{padding_left}" y1="{yp:.1f}" x2="{padding_left + plot_w}" y2="{yp:.1f}" '
            f'stroke="#30363d" stroke-dasharray="3,3" stroke-width="1"/>'
        )
        gridlines.append(
            f'<text x="{padding_left - 6}" y="{yp + 4:.1f}" text-anchor="end" '
            f'fill="#8b949e" font-size="9">{tick:.2f}</text>'
        )

    # X-axis labels
    xlabels = []
    for i in range(n):
        xp = x_pos(i)
        xlabels.append(
            f'<text x="{xp:.1f}" y="{height - 4}" text-anchor="middle" '
            f'fill="#8b949e" font-size="9">R{rounds[i].round_number}</text>'
        )

    # Data points
    dot_radius = 4
    dots = []
    for i, (rd, s) in enumerate(zip(rounds, scores)):
        xp = x_pos(i)
        yp = y_pos(s)
        color = "#3fb950" if rd.auditor_verdict == "PASS" else "#f85149"
        dots.append(
            f'<circle cx="{xp:.1f}" cy="{yp:.1f}" r="{dot_radius}" fill="{color}" stroke="#0d1117" stroke-width="1"/>'
        )
        dots.append(
            f'<text x="{xp:.1f}" y="{yp - 8:.1f}" text-anchor="middle" '
            f'fill="{color}" font-size="9" font-weight="bold">{s:.2f}</text>'
        )

    svg_parts = [
        f'<svg class="score-chart" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">',
        *gridlines,
        f'<polyline points="{pts}" fill="none" stroke="#58a6ff" stroke-width="2" stroke-linejoin="round"/>',
        *dots,
        *xlabels,
        "</svg>",
    ]
    return (
        '<h2>Score Progression</h2>\n<div class="score-chart-wrap">\n'
        + "\n".join(svg_parts)
        + "\n</div>\n"
    )


def _html_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_html(md: MissionData) -> str:
    result_badge = _verdict_badge_class(md.result)
    cost = estimate_cost(md)
    date_str = md.started_at.strftime("%Y-%m-%d %H:%M:%S UTC") if md.started_at else "unknown"
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    target_display = _html_escape((md.target or md.task or "unknown")[:120])

    # Score chart
    score_chart_html = _score_chart_svg(md.rounds) if md.rounds else ""

    # Debate rounds
    debate_parts = []
    if md.rounds:
        debate_parts.append("<h2>Debate Timeline</h2>")
        for rd in md.rounds:
            verdict = rd.auditor_verdict or "?"
            score_str = f"{rd.auditor_score:.2f}"
            badge_cls = _verdict_badge_class(verdict)
            summary_label = (
                f'Round {rd.round_number} &nbsp; '
                f'<span class="badge {badge_cls}">{verdict} {score_str}</span>'
            )
            debate_parts.append(f"<details open>")
            debate_parts.append(f"<summary>{summary_label}</summary>")
            debate_parts.append('<div class="round-body">')

            if rd.architect_preview:
                latency_str = f"{rd.architect_latency_ms}ms" if rd.architect_latency_ms else "N/A"
                tokens_str = f"{rd.architect_tokens} tokens" if rd.architect_tokens else ""
                meta = " &bull; ".join(filter(None, [latency_str, tokens_str]))
                debate_parts.append(
                    f'<div class="persona-block">'
                    f'<div class="persona-label persona-architect">Architect <span class="meta-tag">{meta}</span></div>'
                    f'<pre>{_html_escape(rd.architect_preview[:500])}</pre>'
                    f"</div>"
                )

            if rd.sapper_preview:
                latency_str = f"{rd.sapper_latency_ms}ms" if rd.sapper_latency_ms else "N/A"
                tokens_str = f"{rd.sapper_tokens} tokens" if rd.sapper_tokens else ""
                meta = " &bull; ".join(filter(None, [latency_str, tokens_str]))
                debate_parts.append(
                    f'<div class="persona-block">'
                    f'<div class="persona-label persona-sapper">Sapper <span class="meta-tag">{meta}</span></div>'
                    f'<pre>{_html_escape(rd.sapper_preview[:1000])}</pre>'
                    f"</div>"
                )

            if rd.executor_exit_code is not None:
                exit_ok = rd.executor_exit_code == 0
                exec_badge = "badge-pass" if exit_ok else "badge-fail"
                exec_label = "PASS" if exit_ok else "FAIL"
                test_note = f" &mdash; {_html_escape(rd.executor_test_summary)}" if rd.executor_test_summary else ""
                debate_parts.append(
                    f'<div class="persona-block">'
                    f'<div class="persona-label persona-executor">Executor '
                    f'<span class="badge {exec_badge}">exit {rd.executor_exit_code} {exec_label}</span>'
                    f'{test_note}</div>'
                    f"</div>"
                )

            if rd.auditor_verdict or rd.auditor_preview:
                latency_str = f"{rd.auditor_latency_ms}ms" if rd.auditor_latency_ms else "N/A"
                debate_parts.append(
                    f'<div class="persona-block">'
                    f'<div class="persona-label persona-auditor">Auditor '
                    f'<span class="badge {badge_cls}">{verdict} {score_str}</span> '
                    f'<span class="meta-tag">{latency_str}</span></div>'
                )
                if rd.auditor_preview:
                    debate_parts.append(f'<pre>{_html_escape(rd.auditor_preview[:500])}</pre>')
                debate_parts.append("</div>")

            debate_parts.append("</div></details>")

    debate_html = "\n".join(debate_parts)

    # SITREP
    sitrep_parts = []
    if md.sitrep:
        sitrep_parts.append("<h2>SITREP Quality</h2>")
        sitrep_parts.append("<table>")
        sitrep_parts.append("<thead><tr><th>Dimension</th><th>Score</th></tr></thead><tbody>")
        for dim, key in [
            ("Grounding", "grounding_score"),
            ("Completeness", "completeness_score"),
            ("Specificity", "specificity_score"),
            ("Consistency", "consistency_score"),
        ]:
            val = md.sitrep.get(key, "N/A")
            sitrep_parts.append(f"<tr><td>{dim}</td><td>{val}</td></tr>")
        overall = md.sitrep.get("overall_score", "N/A")
        sitrep_parts.append(f"<tr><td><strong>Overall</strong></td><td><strong>{overall}</strong></td></tr>")
        sitrep_parts.append("</tbody></table>")
    sitrep_html = "\n".join(sitrep_parts)

    # Memory
    memory_parts = []
    if md.memory:
        memory_parts.append("<h2>Memory Episode</h2>")
        findings = md.memory.get("key_findings", [])
        if findings:
            memory_parts.append("<p><strong>Key Findings:</strong></p><ul>")
            for f in findings:
                memory_parts.append(f"<li>{_html_escape(str(f))}</li>")
            memory_parts.append("</ul>")
        lessons = md.memory.get("lessons_learned", "")
        if lessons:
            memory_parts.append(f"<p><strong>Lessons Learned:</strong> {_html_escape(lessons)}</p>")
    memory_html = "\n".join(memory_parts)

    return _HTML_TEMPLATE.format(
        mission_id=_html_escape(md.mission_id),
        target=target_display,
        formation=_html_escape(md.formation or "default"),
        gate=_html_escape(md.gate or "N/A"),
        result=_html_escape(md.result),
        result_badge_class=result_badge,
        final_score=md.final_score,
        rounds_count=md.rounds_count,
        runtime_seconds=md.runtime_seconds,
        cost=cost,
        date_str=_html_escape(date_str),
        score_chart_html=score_chart_html,
        debate_html=debate_html,
        sitrep_html=sitrep_html,
        memory_html=memory_html,
        now_str=now_str,
    )


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def write_report(content: str, output_dir: Optional[str], filename: str) -> str:
    """Write report to file, returning the path written."""
    if output_dir:
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        full_path = out_path / filename
    else:
        full_path = Path(filename)
    full_path.write_text(content, encoding="utf-8")
    return str(full_path)


def print_markdown_rich(content: str) -> None:
    """Print Markdown to terminal using rich, falling back to raw text."""
    try:
        from rich.console import Console
        from rich.markdown import Markdown
        console = Console()
        console.print(Markdown(content))
    except Exception:
        print(content)


def print_mission_list(missions: list[dict]) -> None:
    """Print mission list using rich table."""
    try:
        from rich.console import Console
        from rich.table import Table
        console = Console()
        table = Table(title="Available Missions", show_lines=False)
        table.add_column("Mission ID", style="cyan", no_wrap=True)
        table.add_column("Target", style="white", max_width=50)
        table.add_column("Result", style="bold")
        table.add_column("Score", justify="right")
        table.add_column("Rounds", justify="right")
        table.add_column("Date", style="dim")
        for m in missions:
            result = "PASS" if m.get("success") else "FAIL"
            result_styled = f"[green]{result}[/green]" if result == "PASS" else f"[red]{result}[/red]"
            score = f"{m.get('final_auditor_score', 0.0):.2f}"
            rounds = str(m.get("debate_rounds_count", "?"))
            started = m.get("started_at")
            date_str = started.strftime("%Y-%m-%d") if started else "unknown"
            target = (m.get("target") or "")[:50]
            table.add_row(m.get("mission_id", "?"), target, result_styled, score, rounds, date_str)
        console.print(table)
    except Exception:
        for m in missions:
            result = "PASS" if m.get("success") else "FAIL"
            print(f"{m.get('mission_id', '?'):<30} {result:<6} {m.get('final_auditor_score', 0.0):.2f}  {m.get('target', '')[:50]}")


# ---------------------------------------------------------------------------
# JSONL discovery helper
# ---------------------------------------------------------------------------

def find_jsonl_for_mission(mission_id: str, base_dir: str = ".") -> list[str]:
    """Search common result directories for debate JSONL files matching a mission_id hint."""
    patterns = [
        f"{base_dir}/results/**/*{mission_id}*.jsonl",
        f"{base_dir}/results/**/debate_*.jsonl",
    ]
    found = []
    for pat in patterns:
        found.extend(glob.glob(pat, recursive=True))
    return sorted(set(found))


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mission-report",
        description="Hekaton War Room Mission Report Generator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Single mission report (Markdown to stdout)
  python scripts/mission-report.py --mission-id WR-20260320-cli

  # HTML output to directory
  python scripts/mission-report.py --mission-id WR-20260320-cli --html --output reports/

  # Batch: all missions in date range
  python scripts/mission-report.py --batch --since 2026-03-20 --until 2026-03-23 --output reports/

  # From JSONL file (no database needed)
  python scripts/mission-report.py --jsonl results/g8/debate_20260322T200333Z.jsonl

  # List available missions
  python scripts/mission-report.py --list
        """,
    )

    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--mission-id", metavar="ID", help="Report for a specific mission ID")
    source_group.add_argument("--jsonl", metavar="FILE", help="Load from a JSONL debate log file")
    source_group.add_argument("--batch", action="store_true", help="Generate reports for all missions (optionally filtered)")
    source_group.add_argument("--list", action="store_true", help="List available missions from database")

    parser.add_argument("--since", metavar="DATE", help="Start date filter for --batch/--list (YYYY-MM-DD)")
    parser.add_argument("--until", metavar="DATE", help="End date filter for --batch/--list (YYYY-MM-DD)")
    parser.add_argument("--html", action="store_true", help="Generate HTML report instead of Markdown")
    parser.add_argument("--output", metavar="DIR", help="Output directory for file(s); stdout if omitted")
    parser.add_argument(
        "--db",
        metavar="URL",
        default=os.environ.get("DATABASE_URL", "postgresql://hekaton:hekaton@localhost:5470/hekaton"),
        help="PostgreSQL connection URL (default: $DATABASE_URL or postgresql://hekaton:hekaton@localhost:5470/hekaton)",
    )

    return parser.parse_args()


def report_filename(mission_id: str, html: bool) -> str:
    safe_id = mission_id.replace("/", "-").replace(" ", "_")
    ext = "html" if html else "md"
    return f"mission-report-{safe_id}.{ext}"


def generate_single(mission_id: Optional[str], jsonl_path: Optional[str], db_url: str, use_html: bool, output_dir: Optional[str]) -> int:
    """Generate a single report. Returns exit code."""
    md: Optional[MissionData] = None

    if jsonl_path:
        md = load_from_jsonl(jsonl_path)
        if md is None:
            sys.stderr.write(f"Failed to load JSONL: {jsonl_path}\n")
            return 1
    elif mission_id:
        # Try DB first
        md = load_from_db(mission_id, db_url)
        if md is None:
            # Try JSONL discovery fallback
            sys.stderr.write(f"[DB] Mission '{mission_id}' not found, searching JSONL files...\n")
            candidates = find_jsonl_for_mission(mission_id)
            for candidate in candidates:
                md = load_from_jsonl(candidate)
                if md:
                    sys.stderr.write(f"[JSONL] Loaded from {candidate}\n")
                    break
        if md is None:
            sys.stderr.write(f"Mission '{mission_id}' not found in DB or JSONL files.\n")
            return 1
    else:
        sys.stderr.write("No mission source specified.\n")
        return 1

    content = render_html(md) if use_html else render_markdown(md)

    if output_dir:
        fname = report_filename(md.mission_id, use_html)
        written_path = write_report(content, output_dir, fname)
        sys.stderr.write(f"Report written to: {written_path}\n")
    else:
        if use_html:
            print(content)
        else:
            print_markdown_rich(content)

    return 0


def main() -> int:
    args = parse_args()

    if args.list:
        missions = list_missions_from_db(args.db, args.since, args.until)
        if not missions:
            sys.stderr.write("No missions found in database.\n")
            return 1
        print_mission_list(missions)
        return 0

    if args.batch:
        missions = list_missions_from_db(args.db, args.since, args.until)
        if not missions:
            sys.stderr.write("No missions found for batch.\n")
            return 1
        if not args.output:
            sys.stderr.write("--output DIR is required for --batch mode.\n")
            return 1
        errors = 0
        for m in missions:
            mid = m.get("mission_id", "unknown")
            sys.stderr.write(f"Generating report for {mid}...\n")
            rc = generate_single(mid, None, args.db, args.html, args.output)
            if rc != 0:
                errors += 1
        sys.stderr.write(f"Batch complete: {len(missions) - errors} OK, {errors} errors.\n")
        return 0 if errors == 0 else 1

    if args.jsonl:
        return generate_single(None, args.jsonl, args.db, args.html, args.output)

    if args.mission_id:
        return generate_single(args.mission_id, None, args.db, args.html, args.output)

    # Default: show help
    sys.stderr.write("No action specified. Use --help for usage.\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
