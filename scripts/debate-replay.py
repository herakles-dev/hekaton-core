#!/usr/bin/env python3
"""
debate-replay.py — CLI replay tool for Hekaton War Room JSONL debate logs.

Usage:
    python scripts/debate-replay.py results/g8/debate_20260322T200333Z.jsonl
    python scripts/debate-replay.py --summary results/g8/debate_20260322T200333Z.jsonl
    python scripts/debate-replay.py --dir results/g8/ --actor Auditor --summary
    python scripts/debate-replay.py --dir results/g8/ --full
"""

import argparse
import json
import os
import sys
import termios
import tty
from pathlib import Path
from typing import Optional

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich.rule import Rule
    from rich import box
except ImportError:
    print("Error: 'rich' library required. Install with: pip install rich", file=sys.stderr)
    sys.exit(1)

console = Console()

# --- Color / style config ---

ACTOR_STYLES = {
    "orchestrator": "white",
    "architect": "cyan",
    "sapper": "magenta",
    "auditor": "blue",
    "scribe": "yellow",
    "executor": "green",
}

LEVEL_STYLES = {
    "INFO": "white",
    "WARN": "yellow",
    "WARNING": "yellow",
    "ERROR": "red",
    "DEBUG": "dim white",
}

VERDICT_STYLES = {
    "PASS": "bold green",
    "FAIL": "bold red",
}

OUTCOME_STYLES = {
    "PASS": "bold green",
    "FAIL": "bold red",
    "MAX_ROUNDS": "bold red",
    "LLM_ERROR": "bold yellow",
    "ZMQ_TIMEOUT": "bold yellow",
    "TIMEOUT": "bold yellow",
}

PREVIEW_MAX = 120  # chars for truncated preview


def actor_style(actor: str) -> str:
    return ACTOR_STYLES.get(actor.lower(), "white")


def level_style(level: str) -> str:
    return LEVEL_STYLES.get(level.upper(), "white")


# --- JSONL loading ---

def load_jsonl(path: Path) -> list[dict]:
    events = []
    with open(path, "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as e:
                console.print(
                    f"[yellow]Warning:[/yellow] Skipping malformed line {lineno} in {path.name}: {e}",
                    stderr=True,
                )
    return events


def load_from_dir(directory: Path) -> list[dict]:
    jsonl_files = sorted(directory.rglob("*.jsonl"))
    if not jsonl_files:
        console.print(f"[red]No .jsonl files found in {directory}[/red]")
        sys.exit(1)
    all_events = []
    for f in jsonl_files:
        all_events.extend(load_jsonl(f))
    # Sort by timestamp field; fall back to elapsed_s if ts absent
    all_events.sort(key=lambda e: (e.get("ts", ""), e.get("elapsed_s", 0)))
    return all_events


def apply_actor_filter(events: list[dict], actors: list[str]) -> list[dict]:
    lowered = {a.lower() for a in actors}
    return [e for e in events if e.get("actor", "").lower() in lowered]


# --- Event rendering ---

def _preview(event: dict, full: bool) -> Optional[str]:
    """Return the most useful text field from the event."""
    for key in ("preview", "task_preview", "error", "raw_preview", "test_summary", "summary"):
        val = event.get(key)
        if val:
            val = str(val)
            if not full and len(val) > PREVIEW_MAX:
                val = val[:PREVIEW_MAX] + "..."
            return val
    return None


def _extra_fields(event: dict) -> dict:
    """Return interesting non-standard fields (not the common ones)."""
    skip = {
        "ts", "elapsed_s", "level", "gate", "actor", "event",
        "preview", "task_preview", "raw_preview",
    }
    return {k: v for k, v in event.items() if k not in skip}


def render_event(idx: int, total: int, event: dict, full: bool) -> None:
    actor = event.get("actor", "?")
    event_name = event.get("event", "?")
    level = event.get("level", "INFO")
    elapsed = event.get("elapsed_s", 0)
    gate = event.get("gate", "")

    a_style = actor_style(actor)
    l_style = level_style(level)

    # Build header line
    header = Text()
    header.append(f"[{idx}/{total}] ", style="dim")
    header.append(f"+{elapsed:.3f}s ", style="dim cyan")
    if gate:
        header.append(f"[{gate.upper()}] ", style="dim")
    header.append(f"{actor}", style=a_style + " bold")
    header.append(" :: ")
    header.append(event_name, style=l_style + " bold")

    # Verdict / score decoration
    verdict = event.get("verdict")
    score = event.get("score")
    outcome = event.get("outcome")

    if verdict:
        v_style = VERDICT_STYLES.get(verdict, "white")
        header.append(f"  verdict=")
        header.append(verdict, style=v_style)
        if score is not None:
            header.append(f" score={score:.2f}", style="dim")
    if outcome:
        o_style = OUTCOME_STYLES.get(outcome, "white")
        header.append(f"  outcome=")
        header.append(outcome, style=o_style)
        if score is not None:
            header.append(f" score={score:.2f}", style="dim")

    # Extra important fields
    for key in ("round", "rounds", "max_rounds", "exit_code",
                "artifact_len", "transcript_chars", "findings_count",
                "latency_ms", "duration_ms", "compression_pct", "response_tokens"):
        val = event.get(key)
        if val is not None:
            header.append(f"  {key}=", style="dim")
            header.append(str(val), style="dim white")

    console.print(header)

    # Preview / content
    text = _preview(event, full)
    if text:
        indent = "    "
        for line in text.split("\n")[:5 if not full else 9999]:
            console.print(f"{indent}{line}", style="dim")

    # Task preview for DEBATE_START
    if event_name == "DEBATE_START":
        tp = event.get("task_preview", "")
        if tp:
            console.print(f"    Task: {tp}", style="italic")

    # LLM error — always show full
    if "error" in event and event_name not in ("VERDICT",):
        err = event["error"]
        if not full and len(err) > PREVIEW_MAX:
            err = err[:PREVIEW_MAX] + "..."
        console.print(f"    [red]Error:[/red] {err}")


# --- Summary mode ---

def render_summary(events: list[dict], full: bool) -> None:
    table = Table(
        box=box.MINIMAL_HEAVY_HEAD,
        show_header=True,
        header_style="bold",
        expand=True,
    )
    table.add_column("#", style="dim", width=4, justify="right")
    table.add_column("+s", style="cyan", width=8, justify="right")
    table.add_column("Actor", width=14)
    table.add_column("Event", width=22)
    table.add_column("Details", ratio=1)

    for idx, event in enumerate(events, 1):
        actor = event.get("actor", "?")
        event_name = event.get("event", "?")
        elapsed = event.get("elapsed_s", 0)
        level = event.get("level", "INFO")

        a_style = actor_style(actor)
        l_style = level_style(level)

        # Build details cell
        details_parts = []
        verdict = event.get("verdict")
        score = event.get("score")
        outcome = event.get("outcome")
        rnd = event.get("round")
        rounds = event.get("rounds")

        verdict_markup = ""
        if verdict:
            v_style = VERDICT_STYLES.get(verdict, "white")
            score_str = f" {score:.2f}" if score is not None else ""
            verdict_markup = f"[{v_style}]{verdict}{score_str}[/{v_style}]"

        outcome_markup = ""
        if outcome:
            o_style = OUTCOME_STYLES.get(outcome, "white")
            score_str = f" {score:.2f}" if score is not None else ""
            outcome_markup = f"[{o_style}]{outcome}{score_str}[/{o_style}]"

        rnd_str = f"r{rnd}" if rnd else (f"{rounds}rds" if rounds else "")

        preview_text = _preview(event, full) or ""
        if preview_text and not full and len(preview_text) > 80:
            preview_text = preview_text[:80] + "..."
        preview_text = preview_text.replace("\n", " ")

        details = " ".join(filter(None, [
            verdict_markup,
            outcome_markup,
            rnd_str,
            preview_text,
        ]))

        table.add_row(
            str(idx),
            f"{elapsed:.2f}",
            Text(actor, style=a_style),
            Text(event_name, style=l_style),
            Text.from_markup(details) if details else Text(""),
        )

    console.print(table)
    console.print(f"\n[dim]{len(events)} events total[/dim]")


# --- Interactive mode ---

def getch() -> str:
    """Read a single character from stdin without requiring Enter."""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def interactive_mode(events: list[dict], full: bool) -> None:
    total = len(events)
    idx = 0  # 0-based current position

    def show_current() -> None:
        console.print(Rule(style="dim"))
        render_event(idx + 1, total, events[idx], full)
        console.print(
            f"\n[dim]  n/Enter=next  p=prev  q=quit  s=summary  /=search  g=goto[/dim]"
        )

    if total == 0:
        console.print("[yellow]No events to display.[/yellow]")
        return

    show_current()

    while True:
        try:
            ch = getch()
        except Exception:
            # Fallback for non-tty environments
            try:
                line = input().strip()
                ch = line[0] if line else "\n"
            except EOFError:
                break

        if ch in ("q", "Q"):
            break

        elif ch in ("n", "\n", "\r", " "):
            if idx < total - 1:
                idx += 1
                show_current()
            else:
                console.print("[dim]  (end of events)[/dim]")

        elif ch in ("p", "P"):
            if idx > 0:
                idx -= 1
                show_current()
            else:
                console.print("[dim]  (already at start)[/dim]")

        elif ch in ("s", "S"):
            console.print(Rule("Summary", style="dim"))
            render_summary(events, full)
            console.print(Rule(style="dim"))
            show_current()

        elif ch == "/":
            console.print("[dim]  Search pattern:[/dim] ", end="")
            try:
                # Need cooked input for the search string
                fd = sys.stdin.fileno()
                old = termios.tcgetattr(fd)
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
                tty.setcbreak(fd)
                pattern = input()
            except Exception:
                pattern = ""
            if pattern:
                found = False
                for i in range(idx + 1, total):
                    haystack = json.dumps(events[i]).lower()
                    if pattern.lower() in haystack:
                        idx = i
                        found = True
                        break
                if found:
                    console.print(f"[dim]  Found at event {idx + 1}[/dim]")
                    show_current()
                else:
                    console.print(f"[yellow]  Pattern '{pattern}' not found after event {idx + 1}[/yellow]")
                    show_current()

        elif ch in ("g", "G"):
            console.print("[dim]  Go to event #:[/dim] ", end="")
            try:
                fd = sys.stdin.fileno()
                old = termios.tcgetattr(fd)
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
                tty.setcbreak(fd)
                num_str = input().strip()
                n = int(num_str)
                if 1 <= n <= total:
                    idx = n - 1
                    show_current()
                else:
                    console.print(f"[yellow]  Event {n} out of range (1-{total})[/yellow]")
                    show_current()
            except (ValueError, EOFError):
                console.print("[yellow]  Invalid number[/yellow]")
                show_current()

        else:
            # Unknown key — ignore silently
            pass


# --- Main ---

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Hekaton War Room debate log replay tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "files",
        nargs="*",
        metavar="FILE",
        help="JSONL debate log file(s) to load",
    )
    parser.add_argument(
        "--dir",
        metavar="DIR",
        help="Load all .jsonl files from a directory (sorted by timestamp)",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print compact one-line-per-event summary and exit",
    )
    parser.add_argument(
        "--actor",
        action="append",
        metavar="NAME",
        help="Filter events by actor name (can repeat: --actor Sapper --actor Auditor)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Show complete preview/content fields (default: truncated)",
    )

    args = parser.parse_args()

    # Load events
    events: list[dict] = []

    if args.dir:
        d = Path(args.dir)
        if not d.is_dir():
            console.print(f"[red]Not a directory: {args.dir}[/red]")
            sys.exit(1)
        events = load_from_dir(d)
    elif args.files:
        for fp in args.files:
            p = Path(fp)
            if not p.is_file():
                console.print(f"[red]File not found: {fp}[/red]")
                sys.exit(1)
            events.extend(load_jsonl(p))
    else:
        parser.print_help()
        sys.exit(0)

    # Apply actor filter
    if args.actor:
        events = apply_actor_filter(events, args.actor)
        if not events:
            console.print(
                f"[yellow]No events match actor filter: {args.actor}[/yellow]"
            )
            sys.exit(0)

    # Dispatch to mode
    if args.summary:
        render_summary(events, args.full)
    else:
        if not sys.stdin.isatty():
            # Non-interactive: fall back to summary
            console.print(
                "[dim]stdin is not a tty; printing summary instead of interactive mode[/dim]"
            )
            render_summary(events, args.full)
        else:
            interactive_mode(events, args.full)


if __name__ == "__main__":
    main()
