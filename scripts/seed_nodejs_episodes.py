#!/usr/bin/env python3
"""Seed synthetic Node.js PASS episodes into Hekaton episodic memory.

G7 finding: Node.js tasks had 0% PASS rate across 14 episodes because
the corpus only contained FAIL episodes (npm offline, Jest missing).
The retriever (pass_only=True) therefore retrieved nothing for Node.js
tasks, leaving the Sapper without guidance on working patterns.

This script generates 20 synthetic PASS episodes that reflect what a
correctly configured Node.js sandbox *can* succeed at — focusing on
patterns that work without relying on npm install or an internet
connection:

  * native `http` module servers (no deps)
  * CommonJS modules with Node's built-in `assert` test runner
  * fs-based utilities with synchronous I/O
  * pure-JS algorithms tested with `assert`
  * ES-module-free CLI tools using `process.argv`

Each episode records specific lessons so that the retriever can surface
them when a future task matches by embedding similarity.

Usage::

    # Preview without writing:
    python3 scripts/seed_nodejs_episodes.py --dry-run

    # Seed into running PostgreSQL:
    python3 scripts/seed_nodejs_episodes.py \\
        --database-url "postgresql://hekaton:PWD@localhost:5470/hekaton"
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import uuid
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Episode corpus
# ---------------------------------------------------------------------------
# Each entry is a dict with these keys:
#   task            – realistic Node.js build goal as given to the Sapper
#   target_type     – always "node-app"
#   outcome         – always "pass" (purpose of this script)
#   final_score     – Auditor confidence (0.0–1.0)
#   debate_rounds   – rounds needed before PASS
#   summary         – Scribe-style transcript summary
#   key_findings    – list of short finding strings
#   lessons_learned – specific advice distilled for future missions
#   key_decisions   – what the Sapper did right (stored inside summary)

_NODEJS_PASS_EPISODES: list[dict] = [
    # -------------------------------------------------------------------
    # 1. Express-like REST API using native http module (no npm install)
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js REST API with GET /health and GET /items endpoints using native http module with assert tests",
        "final_score": 0.95,
        "debate_rounds": 2,
        "summary": (
            "Native http.createServer REST API with /health and /items routes. "
            "R1: Auditor flagged missing Content-Type header on /items. "
            "R2: Added 'application/json' header, assert-based tests pass."
        ),
        "key_findings": [
            "native http module avoids npm install",
            "Content-Type: application/json required for JSON endpoints",
            "assert module available without install",
            "URL routing via req.url switch statement",
        ],
        "lessons_learned": (
            "Use native http.createServer instead of Express to avoid offline npm install failures. "
            "Set Content-Type: application/json header explicitly. "
            "Use Node's built-in assert module for tests — no Jest needed."
        ),
    },
    # -------------------------------------------------------------------
    # 2. CLI todo app — process.argv, no deps
    # -------------------------------------------------------------------
    {
        "task": "Create a Node.js CLI todo app with add/list/complete commands using process.argv and JSON file storage with assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "CLI todo manager using process.argv[2] for command dispatch and fs.readFileSync/"
            "writeFileSync for JSON persistence. "
            "R1: All assert tests pass on first attempt."
        ),
        "key_findings": [
            "process.argv[2] for command, process.argv[3] for argument",
            "fs.readFileSync + JSON.parse for persistence",
            "no external dependencies needed",
            "assert.strictEqual for test assertions",
        ],
        "lessons_learned": (
            "CLI tools with process.argv and fs JSON storage require zero npm dependencies. "
            "Always wrap fs.readFileSync in try/catch for missing file on first run. "
            "assert.strictEqual is sufficient for unit-testing CLI output."
        ),
    },
    # -------------------------------------------------------------------
    # 3. WebSocket server using native net module
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js echo server using native net module with client/server assert tests",
        "final_score": 0.90,
        "debate_rounds": 2,
        "summary": (
            "TCP echo server built with net.createServer. "
            "R1: Auditor found test teardown leaked open handle. "
            "R2: Added server.close() in test finally-block, all asserts pass."
        ),
        "key_findings": [
            "net.createServer for TCP without ws package",
            "server.close() required in test teardown to avoid open handles",
            "socket.on('data') receives Buffer, toString() needed",
            "async test teardown via finally block",
        ],
        "lessons_learned": (
            "Use native net module instead of ws package. "
            "Always call server.close() in test teardown — open handles cause test hangs. "
            "Buffer.toString() required when comparing socket data."
        ),
    },
    # -------------------------------------------------------------------
    # 4. File line-counter with fs, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js file statistics utility counting lines, words, and characters with assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "File stats utility using fs.readFileSync. "
            "Lines split on \\n, words on /\\s+/, chars = string length. "
            "R1: All assert tests pass with temp file fixtures."
        ),
        "key_findings": [
            "fs.readFileSync('utf8') for text content",
            "filter(Boolean) removes trailing empty split element",
            "os.tmpdir() + Date.now() for unique temp file path in tests",
            "fs.unlinkSync for test cleanup",
        ],
        "lessons_learned": (
            "File utilities need only fs module. "
            "Use filter(Boolean) after split('\\n') to remove empty trailing elements. "
            "Create temp files in os.tmpdir() for deterministic tests; always unlink after."
        ),
    },
    # -------------------------------------------------------------------
    # 5. Password generator — Math.random, no deps
    # -------------------------------------------------------------------
    {
        "task": "Create a Node.js password generator with configurable length and character sets, assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Password generator with charset concatenation and Math.random index selection. "
            "R1: All assert tests pass — length check, charset membership, uniqueness."
        ),
        "key_findings": [
            "Math.random() + Math.floor() for uniform random index",
            "Array.from({length: n}) for repeatable generation loop",
            "assert.ok(charset.includes(char)) for membership test",
            "multiple calls produce different passwords",
        ],
        "lessons_learned": (
            "Password generators need no external RNG library. "
            "Use Math.floor(Math.random() * charset.length) for index selection. "
            "Test: verify length, charset membership, and that two calls differ."
        ),
    },
    # -------------------------------------------------------------------
    # 6. Markdown-to-HTML converter — pure regex, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js markdown-to-HTML converter supporting headers h1-h3, bold, italic and links with assert tests",
        "final_score": 0.95,
        "debate_rounds": 2,
        "summary": (
            "Markdown converter using chained String.replace() with regex. "
            "R1: Auditor found link regex didn't handle nested brackets. "
            "R2: Simplified link pattern to [text](url) — fixed, all tests pass."
        ),
        "key_findings": [
            "String.replace with regex sufficient for basic Markdown",
            "process headers before inline patterns to avoid conflicts",
            "\\*\\*text\\*\\* → <strong> before \\*text\\* → <em>",
            "\\[([^\\]]+)\\]\\(([^)]+)\\) for link matching",
        ],
        "lessons_learned": (
            "Apply heading regex (^#{1,3} ) before inline bold/italic to avoid conflicts. "
            "Bold (double asterisk) must be replaced before italic (single asterisk). "
            "Use non-greedy patterns: [^\\]]+ inside brackets."
        ),
    },
    # -------------------------------------------------------------------
    # 7. HTTP static file server — native http + fs
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js static file server using native http and fs modules serving files from a given directory with assert tests",
        "final_score": 0.92,
        "debate_rounds": 2,
        "summary": (
            "Static file server using http.createServer + fs.readFile. "
            "R1: Auditor flagged missing 404 for absent files. "
            "R2: Added err-check in fs.readFile callback → 404, tests pass."
        ),
        "key_findings": [
            "path.join(__dirname, dir, url) to prevent directory traversal",
            "fs.readFile callback err null check for 404",
            "mime type lookup via path.extname switch",
            "res.writeHead(200, {'Content-Type': ...}) before res.end",
        ],
        "lessons_learned": (
            "Sanitize file paths with path.join to prevent traversal attacks. "
            "Always check fs.readFile error — respond 404 when file missing. "
            "Set Content-Type based on file extension using a small switch."
        ),
    },
    # -------------------------------------------------------------------
    # 8. URL shortener — in-memory Map, native http
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js URL shortener with POST /shorten and GET /:code redirect using native http and in-memory Map",
        "final_score": 0.90,
        "debate_rounds": 2,
        "summary": (
            "URL shortener with Map store and native http. "
            "R1: Auditor found redirect returned 200 instead of 302. "
            "R2: Fixed redirect to writeHead(302, {Location: url}), all tests pass."
        ),
        "key_findings": [
            "Map() as in-memory store avoids any DB dependency",
            "redirect must use res.writeHead(302, {Location: url})",
            "POST body collected via req.on('data') + req.on('end')",
            "nanoid replacement: Math.random().toString(36).slice(2, 8)",
        ],
        "lessons_learned": (
            "Use Map() for simple in-memory key-value stores without Redis/SQLite. "
            "Redirects require writeHead(302, {Location: target}) not writeHead(200). "
            "Collect POST body with data/end events before JSON.parse."
        ),
    },
    # -------------------------------------------------------------------
    # 9. Contact book — JSON file persistence, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Create a Node.js contact book module with add/search/delete/export-csv functions and assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Contact book module with JSON file persistence. "
            "add/search/delete operate on in-memory array flushed to JSON. "
            "CSV export built with Array.map + join. "
            "R1: All assert tests pass."
        ),
        "key_findings": [
            "module.exports object exposes add/search/delete/exportCsv",
            "CSV header row must be prepended before data rows",
            "search returns [] not null when no matches",
            "delete by index using splice(index, 1)",
        ],
        "lessons_learned": (
            "Export module API via module.exports, not ES module syntax — avoids package.json type field issues. "
            "CSV export: [header, ...rows.map(...)].join('\\n'). "
            "Search functions must return empty array on no match, not undefined."
        ),
    },
    # -------------------------------------------------------------------
    # 10. Temperature converter — pure functions, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Create a Node.js temperature converter module (C/F/K) with pure functions and assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Temperature converter as pure functions exported via module.exports. "
            "R1: All conversion formula tests pass including absolute zero edge case."
        ),
        "key_findings": [
            "C→F: (c * 9/5) + 32",
            "F→C: (f - 32) * 5/9",
            "C→K: c + 273.15",
            "assert.throws for below-absolute-zero validation",
        ],
        "lessons_learned": (
            "Pure math modules need no dependencies. "
            "Test absolute zero edge cases explicitly. "
            "Use assert.throws to verify error thrown on invalid input."
        ),
    },
    # -------------------------------------------------------------------
    # 11. Event emitter — EventEmitter, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js typed event bus using EventEmitter with on/emit/off methods and assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Event bus built by subclassing EventEmitter from 'events' module. "
            "on/emit/off wrap addListener/emit/removeListener. "
            "R1: All assert tests pass including off() verification."
        ),
        "key_findings": [
            "require('events').EventEmitter built-in, no npm needed",
            "class EventBus extends EventEmitter pattern",
            "removeListener requires same function reference as addListener",
            "emitter.listenerCount(event) for verification in tests",
        ],
        "lessons_learned": (
            "Use built-in EventEmitter from 'events' module — no external pub/sub needed. "
            "Store callback reference to enable removeListener in off(). "
            "Verify removal with emitter.listenerCount(event) === 0."
        ),
    },
    # -------------------------------------------------------------------
    # 12. Stream pipeline — Readable/Transform/Writable
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js word-count stream transform that processes piped text and outputs count with assert tests",
        "final_score": 0.88,
        "debate_rounds": 3,
        "summary": (
            "Word-count Transform stream with Readable source and Writable sink. "
            "R1: Auditor flagged _flush not calling callback. "
            "R2: Added callback() at end of _flush. "
            "R3: Tests hang fixed by calling readable.push(null) to signal EOF."
        ),
        "key_findings": [
            "require('stream').Transform for stateful transforms",
            "_flush(callback) must call callback() to end stream",
            "readable.push(null) signals end-of-stream to downstream",
            "pipeline errors caught via stream.pipeline() error callback",
        ],
        "lessons_learned": (
            "Transform streams require _flush to call its callback argument. "
            "Signal EOF with readable.push(null). "
            "Use stream.pipeline() instead of pipe() to catch errors properly."
        ),
    },
    # -------------------------------------------------------------------
    # 13. Simple HTTP proxy — http.request
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js HTTP reverse proxy that forwards requests to a target host using native http.request with assert tests",
        "final_score": 0.85,
        "debate_rounds": 3,
        "summary": (
            "HTTP reverse proxy using http.request. "
            "R1: Auditor flagged missing error handler on proxy request. "
            "R2: Added proxyReq.on('error') handler. "
            "R3: Tests use two http.createServer instances on different ports — pass."
        ),
        "key_findings": [
            "http.request options: {hostname, port, path, method, headers}",
            "proxyReq.on('error') mandatory to prevent unhandled exceptions",
            "pipe proxyRes to res for transparent response forwarding",
            "test with two local servers avoids external network dependency",
        ],
        "lessons_learned": (
            "Always attach .on('error') to outbound http.request to avoid unhandled exceptions. "
            "Use proxyRes.pipe(res) for body forwarding. "
            "Test proxy logic with two localhost servers on different ports."
        ),
    },
    # -------------------------------------------------------------------
    # 14. JSON config loader — fs, path, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Create a Node.js JSON config loader with schema validation, defaults merging and assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Config loader with deep defaults merge and required-key validation. "
            "Uses fs.readFileSync + JSON.parse. "
            "R1: All assert tests pass."
        ),
        "key_findings": [
            "Object.assign({}, defaults, config) for shallow merge",
            "recursive merge for nested objects",
            "throw new Error for missing required keys",
            "no external schema library needed for basic validation",
        ],
        "lessons_learned": (
            "Deep defaults merge: iterate keys recursively rather than Object.assign. "
            "Validate required keys by iterating an array of key names. "
            "Return merged config rather than mutating defaults object."
        ),
    },
    # -------------------------------------------------------------------
    # 15. Calculator — eval-free, REPL-like, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js expression calculator supporting +, -, *, / with operator precedence and assert tests, no eval",
        "final_score": 0.92,
        "debate_rounds": 2,
        "summary": (
            "Recursive descent parser for arithmetic expressions without eval. "
            "R1: Auditor found division by zero not handled. "
            "R2: Added explicit zero-divisor check, all assert tests pass."
        ),
        "key_findings": [
            "recursive descent: parseExpr→parseTerm→parseFactor for precedence",
            "throw Error('Division by zero') for / 0",
            "tokeniser splits on /([+\\-*\\/()])/",
            "assert.throws verifies division-by-zero error",
        ],
        "lessons_learned": (
            "Recursive descent parser handles operator precedence without eval. "
            "Always add explicit division-by-zero guard before divide. "
            "Tokenise with regex split including capturing group to keep delimiters."
        ),
    },
    # -------------------------------------------------------------------
    # 16. Rate limiter — sliding window, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js sliding-window rate limiter class with allow(key) method and assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Sliding window rate limiter using Map of timestamp arrays. "
            "allow(key) returns true/false based on window count. "
            "R1: All assert tests pass including edge case at exact window boundary."
        ),
        "key_findings": [
            "Map<string, number[]> for per-key timestamp queues",
            "filter out timestamps older than Date.now() - windowMs",
            "return false when timestamps.length >= limit",
            "push current timestamp only when allowed",
        ],
        "lessons_learned": (
            "Sliding window rate limiter: filter stale timestamps before counting. "
            "Push current timestamp only when request is allowed — not on rejection. "
            "Test with Date.now() mocking via class injection of a clock function."
        ),
    },
    # -------------------------------------------------------------------
    # 17. CSV parser — pure string, no deps, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js CSV parser that handles quoted fields with embedded commas and newlines, assert tests",
        "final_score": 0.90,
        "debate_rounds": 2,
        "summary": (
            "CSV parser as state-machine over characters. "
            "R1: Auditor found escaped quotes inside quoted fields failed. "
            "R2: Added double-quote escape handling, all assert tests pass."
        ),
        "key_findings": [
            "state machine: NORMAL / IN_QUOTE states",
            "'' (doubled quote) inside quoted field → single quote",
            "newline outside quotes → new row",
            "trim() on fields unless inside quotes",
        ],
        "lessons_learned": (
            "CSV quoted-field parsing requires a state machine, not a simple split. "
            "Handle '' (double-quote escape) inside quoted fields. "
            "Test with embedded commas, embedded newlines, and doubled-quote fields."
        ),
    },
    # -------------------------------------------------------------------
    # 18. Pub/sub message bus — EventEmitter, channels, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js pub/sub message bus with subscribe/publish/unsubscribe supporting multiple channels and assert tests",
        "final_score": 1.0,
        "debate_rounds": 1,
        "summary": (
            "Pub/sub bus using Map<channel, Set<handler>>. "
            "subscribe returns unsubscribe function. "
            "R1: All assert tests pass."
        ),
        "key_findings": [
            "Map<string, Set<Function>> for channel→handler registry",
            "subscribe returns () => handlers.delete(fn) as unsubscriber",
            "publish iterates Set and calls each handler",
            "Set avoids duplicate subscriptions for same handler reference",
        ],
        "lessons_learned": (
            "Pub/sub: use Map<channel, Set<handler>> for O(1) channel lookup. "
            "Return unsubscribe function from subscribe for clean teardown. "
            "Set automatically deduplicates same handler registered twice."
        ),
    },
    # -------------------------------------------------------------------
    # 19. Promise-based queue — async/await, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js async task queue with concurrency limit using Promises and assert tests",
        "final_score": 0.95,
        "debate_rounds": 2,
        "summary": (
            "Async task queue with configurable concurrency using Promise tracking. "
            "R1: Auditor found queue didn't drain on empty. "
            "R2: Added drainResolve callback when running + pending both reach 0. "
            "All assert tests pass including concurrency boundary."
        ),
        "key_findings": [
            "track running count and pending queue",
            "dequeue and run next when running < concurrency",
            "drain() returns Promise resolved when queue empty",
            "assert on concurrency: spy running count mid-execution",
        ],
        "lessons_learned": (
            "Async queue: maintain running count + pending array. "
            "Call _next() both when task completes (running--) and when enqueued. "
            "drain() wraps a resolve reference cleared on empty to avoid re-resolution."
        ),
    },
    # -------------------------------------------------------------------
    # 20. HTTP multipart form parser — native http, assert tests
    # -------------------------------------------------------------------
    {
        "task": "Build a Node.js multipart form parser that extracts text fields from multipart/form-data requests using native http, assert tests",
        "final_score": 0.88,
        "debate_rounds": 3,
        "summary": (
            "Multipart form parser extracting boundary from Content-Type header. "
            "Fields split on boundary string, headers separated from body by \\r\\n\\r\\n. "
            "R1: Auditor found trailing \\r\\n on values. "
            "R2: Added .replace(/\\r\\n$/, '') on field values. "
            "R3: Integration test with http.createServer passes."
        ),
        "key_findings": [
            "boundary extracted from Content-Type header with split('; boundary=')[1]",
            "split on '--' + boundary to get parts",
            "each part: split on \\r\\n\\r\\n to separate header from body",
            "trim trailing \\r\\n from body value",
        ],
        "lessons_learned": (
            "Multipart boundary comes from Content-Type header: 'boundary=XXX'. "
            "Split raw body on '--'+boundary, skip first empty and last '--' parts. "
            "Field body is separated from headers by \\r\\n\\r\\n; trim trailing \\r\\n."
        ),
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_episode(entry: dict, idx: int) -> dict:
    """Convert a corpus entry to a MemoryStore-compatible episode dict."""
    mission_id = (
        f"S15-nodejs-seed-{idx:03d}-"
        f"{uuid.uuid5(uuid.NAMESPACE_DNS, entry['task']).hex[:8]}"
    )

    lessons_with_decisions = entry["lessons_learned"]

    return {
        "mission_id": mission_id,
        "target_name": entry["task"][:50],
        "target_type": "node-app",
        "mission_pass": True,
        "final_score": entry["final_score"],
        "debate_round_count": entry["debate_rounds"],
        "transcript_summary": entry["summary"],
        "key_findings": entry["key_findings"],
        "lessons_learned": lessons_with_decisions,
    }


def _embed_text_for_episode(episode: dict) -> str:
    """Build the string to embed for an episode."""
    findings_str = " ".join(episode["key_findings"][:5])
    return (
        f"node-app: {findings_str} "
        f"{episode['transcript_summary'][:500]}"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Seed synthetic Node.js PASS episodes into Hekaton memory",
    )
    parser.add_argument(
        "--database-url",
        default="postgresql://hekaton@localhost:5470/hekaton",
        help="PostgreSQL connection string (default: %(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print episodes without writing to the database",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    # Build episode list.
    episodes = [
        _build_episode(entry, idx)
        for idx, entry in enumerate(_NODEJS_PASS_EPISODES)
    ]
    logger.info("Prepared %d synthetic Node.js PASS episodes", len(episodes))

    # ----------------------------------------------------------------
    # Dry-run mode: print and exit
    # ----------------------------------------------------------------
    if args.dry_run:
        print(f"\n=== DRY RUN — {len(episodes)} Node.js PASS episodes ===\n")
        for ep in episodes:
            print(
                f"  [{ep['target_type']}] PASS "
                f"(score {ep['final_score']:.2f}, {ep['debate_round_count']} rounds)\n"
                f"    task: {ep['target_name']}\n"
                f"    lessons: {ep['lessons_learned'][:120]}\n"
            )
        print("No changes written (--dry-run).")
        return

    # ----------------------------------------------------------------
    # Import memory modules
    # ----------------------------------------------------------------
    try:
        from memory.store import MemoryStore
        from memory.embedding import EmbeddingEngine
    except ImportError as exc:
        logger.error("Cannot import memory modules: %s", exc)
        logger.error(
            "Run from project root with war-room-gh200/ in sys.path, "
            "or ensure requirements.txt dependencies are installed."
        )
        sys.exit(1)

    # ----------------------------------------------------------------
    # Embedding engine (optional — fall back to zero vectors)
    # ----------------------------------------------------------------
    logger.info("Initialising embedding engine...")
    engine: Optional[object] = None
    try:
        engine = EmbeddingEngine()
        logger.info("EmbeddingEngine ready")
    except Exception as exc:
        logger.warning(
            "EmbeddingEngine init failed (%s) — using zero-vector fallback. "
            "Similarity search will not work until real embeddings are seeded.",
            exc,
        )

    store = MemoryStore(database_url=args.database_url)

    # ----------------------------------------------------------------
    # Ensure parent mission rows exist (FK constraint on memory_episodes)
    # ----------------------------------------------------------------
    import psycopg2

    seed_conn = psycopg2.connect(args.database_url)
    seed_conn.autocommit = True
    seed_cur = seed_conn.cursor()
    missions_created = 0
    for ep in episodes:
        mid = ep["mission_id"]
        seed_cur.execute("SELECT 1 FROM missions WHERE mission_id = %s", (mid,))
        if not seed_cur.fetchone():
            seed_cur.execute(
                """INSERT INTO missions
                   (mission_id, target, mode, phase, success,
                    debate_rounds_count, final_auditor_score, target_type)
                   VALUES (%s, %s, 'autonomous', 'completed', %s, %s, %s, %s)
                   ON CONFLICT (mission_id) DO NOTHING""",
                (
                    mid,
                    ep["target_name"],
                    ep["mission_pass"],
                    ep["debate_round_count"],
                    ep["final_score"],
                    ep["target_type"],
                ),
            )
            missions_created += 1
    seed_cur.close()
    seed_conn.close()
    logger.info("Created %d mission stub rows (FK parents)", missions_created)

    # ----------------------------------------------------------------
    # Write episodes
    # ----------------------------------------------------------------
    written = 0
    skipped = 0
    for ep in episodes:
        embed_str = _embed_text_for_episode(ep)
        if engine is not None:
            try:
                embedding = engine.embed_text(embed_str)  # type: ignore[attr-defined]
            except Exception as exc:
                logger.warning("Embedding failed for %s: %s — using zeros", ep["mission_id"], exc)
                embedding = [0.0] * 384
        else:
            embedding = [0.0] * 384

        eid = store.write_episode(
            mission_id=ep["mission_id"],
            target_name=ep["target_name"],
            target_type=ep["target_type"],
            mission_pass=ep["mission_pass"],
            final_score=ep["final_score"],
            debate_round_count=ep["debate_round_count"],
            transcript_summary=ep["transcript_summary"],
            key_findings=ep["key_findings"],
            lessons_learned=ep["lessons_learned"],
            embedding=embedding,
        )
        if eid > 0:
            written += 1
            logger.debug("Wrote episode id=%d: %s", eid, ep["target_name"])
        else:
            skipped += 1
            logger.debug("Skipped (duplicate): %s", ep["mission_id"])

    logger.info("Episodes: %d written, %d skipped (already present)", written, skipped)

    # ----------------------------------------------------------------
    # Final stats
    # ----------------------------------------------------------------
    stats = store.tier_stats()
    print("\n=== Node.js Corpus Seeded ===")
    print(f"  Total episodes:  {stats.get('episodes', '?')}")
    print(f"  PASS episodes:   {stats.get('episodes_pass', '?')}")
    print(f"  Written now:     {written}")
    print(f"  Skipped (dups):  {skipped}")

    store.close()


if __name__ == "__main__":
    main()
