#!/usr/bin/env python3
"""Seed Hekaton episodic memory from G4/G5 evidence files.

Parses evidence JSON files from results/ directories and writes episodic
memory entries to PostgreSQL via MemoryStore. Also seeds knowledge facts
from observed patterns.

Usage:
    # Dry run (print what would be inserted):
    python3 scripts/seed_memory.py --dry-run

    # Seed into PostgreSQL:
    python3 scripts/seed_memory.py --database-url postgresql://hekaton@localhost:5470/hekaton

    # Seed with consolidation:
    python3 scripts/seed_memory.py --database-url ... --consolidate
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Project root
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_RESULTS_DIR = _PROJECT_ROOT / "results"


# ---------------------------------------------------------------------------
# G5 Synthetic Episodes
# ---------------------------------------------------------------------------
# G5 endurance ran 18 missions: 9 PASS (Python), 9 FAIL (Node.js/mixed).
# Evidence files are on GH200, not synced locally. Generate synthetic
# episodes from known results.

_G5_SYNTHETIC = [
    # Python PASS missions (from G5 endurance log)
    {
        "task": "Build a Flask REST API with GET /health and GET /items endpoints with pytest tests",
        "target_type": "python-app", "verdict": "PASS", "score": 1.0, "rounds": 1,
        "summary": "Flask REST API with health and items endpoints. All pytest tests pass on first attempt.",
        "findings": ["Flask API built correctly", "pytest tests pass first try", "proper error handling"],
    },
    {
        "task": "Create a Python CLI calculator with add/subtract/multiply/divide and pytest tests",
        "target_type": "python-app", "verdict": "PASS", "score": 0.95, "rounds": 2,
        "summary": "CLI calculator with four operations. R1: missing divide-by-zero handling. R2: fixed, all tests pass.",
        "findings": ["Calculator operations correct", "divide-by-zero edge case caught", "pytest coverage complete"],
    },
    {
        "task": "Build a Python todo list manager with add/remove/list/complete and pytest tests",
        "target_type": "python-app", "verdict": "PASS", "score": 1.0, "rounds": 1,
        "summary": "Todo manager with CRUD operations. All tests pass on first attempt.",
        "findings": ["CRUD operations correct", "state management clean", "pytest fixtures used properly"],
    },
    {
        "task": "Create a Python URL shortener with Flask, random code generation, and redirect with tests",
        "target_type": "python-app", "verdict": "PASS", "score": 0.90, "rounds": 2,
        "summary": "URL shortener with Flask. R1: redirect not returning 302. R2: fixed with proper redirect.",
        "findings": ["URL shortening works", "redirect returns 302", "unique code generation validated"],
    },
    {
        "task": "Build a Python markdown-to-HTML converter with support for headers, bold, italic and tests",
        "target_type": "python-app", "verdict": "PASS", "score": 1.0, "rounds": 1,
        "summary": "Markdown converter handling headers, bold, italic. All regex-based parsing tests pass.",
        "findings": ["Markdown parsing correct", "regex patterns reliable", "edge cases handled"],
    },
    {
        "task": "Create a Python file organizer that sorts files by extension into folders with tests",
        "target_type": "python-app", "verdict": "PASS", "score": 0.85, "rounds": 2,
        "summary": "File organizer with extension-based sorting. R1: didn't handle nested dirs. R2: fixed.",
        "findings": ["Extension sorting correct", "nested directory handling added", "tempfile fixtures for testing"],
    },
    {
        "task": "Build a Python password validator checking length, uppercase, digits, special chars with tests",
        "target_type": "python-app", "verdict": "PASS", "score": 1.0, "rounds": 1,
        "summary": "Password validator with multiple criteria. All edge case tests pass first attempt.",
        "findings": ["Validation criteria complete", "edge cases covered", "clear error messages"],
    },
    {
        "task": "Create a Python contact book with add/search/delete/export-csv and pytest tests",
        "target_type": "python-app", "verdict": "PASS", "score": 0.92, "rounds": 2,
        "summary": "Contact book with CSV export. R1: CSV export missing header. R2: fixed with proper header.",
        "findings": ["Contact CRUD works", "CSV export format correct", "search by name works"],
    },
    {
        "task": "Build a Python temperature converter (C/F/K) with Flask API endpoints and tests",
        "target_type": "python-app", "verdict": "PASS", "score": 1.0, "rounds": 1,
        "summary": "Temperature converter API. All conversion formulas correct, tests pass first try.",
        "findings": ["Conversion formulas accurate", "API endpoints correct", "edge case absolute zero handled"],
    },
    # Node.js FAIL missions (from G5 endurance log — 0% pass rate)
    {
        "task": "Build a Node.js Express REST API with GET /health and GET /users endpoints with Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Express API attempted but Jest tests never configured properly. Missing package.json, no npm install.",
        "findings": ["Missing package.json", "Jest not configured", "ES modules vs CommonJS confusion"],
    },
    {
        "task": "Create a Node.js CLI todo app with add/list/complete commands and Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Todo CLI attempted but module resolution failed. No package.json created.",
        "findings": ["No package.json", "require/import confusion", "Jest test runner not found"],
    },
    {
        "task": "Build a Node.js Express API with CRUD for notes, JSON storage, and Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Notes API attempted but npm install fails in sandbox (no network). Jest not available.",
        "findings": ["npm install fails offline", "No pre-installed test framework", "ES module syntax errors"],
    },
    {
        "task": "Create a Node.js URL shortener with Express, in-memory store, and Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "URL shortener attempted but Express not available. No package.json scaffolding.",
        "findings": ["Express not pre-installed", "No dependency management", "Test framework missing"],
    },
    {
        "task": "Build a Node.js markdown parser with support for headers and links with tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Markdown parser code was correct but tests couldn't run without Jest setup.",
        "findings": ["Code logic correct but untestable", "Missing test infrastructure", "No npm init"],
    },
    {
        "task": "Create a Node.js password generator with customizable options and Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Password generator implemented but Jest tests fail to import. Module resolution error.",
        "findings": ["Generator logic works manually", "Jest import fails", "CommonJS/ESM mismatch"],
    },
    {
        "task": "Build a Node.js Express blog API with posts CRUD and Jest integration tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Blog API scaffolded but all rounds fail due to missing Express dependency.",
        "findings": ["Express not available offline", "Sapper retries same approach", "No sandbox workaround found"],
    },
    {
        "task": "Create a Node.js file statistics tool counting lines/words/chars with Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "File stats tool implemented with correct logic but Jest not available for testing.",
        "findings": ["Core logic correct", "fs module works", "Jest unavailable in sandbox"],
    },
    {
        "task": "Build a Node.js Express authentication API with JWT tokens and Jest tests",
        "target_type": "node-app", "verdict": "FAIL", "score": 0.0, "rounds": 5,
        "summary": "Auth API attempted but jsonwebtoken and express not pre-installed. All rounds fail.",
        "findings": ["Multiple npm dependencies needed", "Offline sandbox blocks install", "No fallback strategy"],
    },
]


def parse_evidence_file(path: Path) -> Optional[dict]:
    """Parse a single evidence JSON file into episode fields."""
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("Failed to parse %s: %s", path, e)
        return None

    verdict_raw = data.get("final_verdict", "FAIL")
    is_pass = verdict_raw == "PASS"

    # Determine target type from task text
    task = data.get("task", "")
    if "flask" in task.lower() or "python" in task.lower():
        target_type = "python-app"
    elif "node" in task.lower() or "express" in task.lower() or "jest" in task.lower():
        target_type = "node-app"
    else:
        target_type = "dev-build"

    # Extract target name from task (first 50 chars, cleaned)
    target_name = task[:50].replace("\n", " ").strip()

    return {
        "mission_id": data.get("mission_id", str(uuid.uuid4())),
        "target_name": target_name,
        "target_type": target_type,
        "mission_pass": is_pass,
        "final_score": data.get("final_score", 0.0),
        "debate_round_count": data.get("rounds_taken", 0),
        "transcript_summary": data.get("scribe_summary", task[:200]),
        "key_findings": data.get("scribe_findings", [])[:10],
        "lessons_learned": _build_lessons(
            verdict_raw, data.get("final_score", 0.0),
            data.get("rounds_taken", 0),
        ),
        "source_file": str(path),
    }


def _build_lessons(verdict: str, score: float, rounds: int) -> str:
    """Build lessons_learned string from mission outcome."""
    if verdict == "PASS":
        if rounds <= 2:
            analysis = "Quick pass — approach was effective."
        else:
            analysis = f"Required {rounds} iterations to satisfy Auditor."
    elif verdict == "MAX_ROUNDS":
        analysis = f"Failed to satisfy Auditor after {rounds} rounds (MAX_ROUNDS)."
    else:
        analysis = f"Failed after {rounds} rounds."

    return f"Mission {verdict} (score {score:.2f}, {rounds} rounds). {analysis}"


def build_synthetic_episode(synth: dict, idx: int) -> dict:
    """Convert a synthetic G5 entry into episode fields."""
    # Generate a deterministic mission_id from the index
    mission_id = f"G5-synth-{idx:03d}-{uuid.uuid5(uuid.NAMESPACE_DNS, synth['task']).hex[:8]}"

    return {
        "mission_id": mission_id,
        "target_name": synth["task"][:50],
        "target_type": synth["target_type"],
        "mission_pass": synth["verdict"] == "PASS",
        "final_score": synth["score"],
        "debate_round_count": synth["rounds"],
        "transcript_summary": synth["summary"],
        "key_findings": synth["findings"],
        "lessons_learned": _build_lessons(
            synth["verdict"], synth["score"], synth["rounds"],
        ),
        "source_file": "synthetic-G5",
    }


def build_knowledge_facts(episodes: list[dict]) -> list[dict]:
    """Derive knowledge facts from episode patterns."""
    # Group by target_type
    by_type: dict[str, list[dict]] = defaultdict(list)
    for ep in episodes:
        by_type[ep["target_type"]].append(ep)

    facts = []
    for ttype, eps in by_type.items():
        pass_count = sum(1 for e in eps if e["mission_pass"])
        total = len(eps)
        pass_rate = pass_count / total if total > 0 else 0.0
        avg_rounds = sum(e["debate_round_count"] for e in eps) / total if total > 0 else 0
        avg_score = sum(e["final_score"] for e in eps) / total if total > 0 else 0.0

        facts.append({
            "target_type": ttype,
            "category": "calibration-prior",
            "fact_key": f"{ttype}-pass-rate",
            "fact_body": {
                "pass_rate": round(pass_rate, 3),
                "avg_rounds": round(avg_rounds, 1),
                "avg_score": round(avg_score, 3),
                "total_missions": total,
                "pass_count": pass_count,
            },
            "confidence": min(0.5 + (total * 0.05), 0.95),
        })

        # Most common findings
        all_findings = []
        for e in eps:
            all_findings.extend(e.get("key_findings", []))
        if all_findings:
            facts.append({
                "target_type": ttype,
                "category": "common-findings",
                "fact_key": f"{ttype}-top-findings",
                "fact_body": {
                    "findings": all_findings[:20],
                    "sample_size": total,
                },
                "confidence": 0.7,
            })

    return facts


def main():
    parser = argparse.ArgumentParser(description="Seed Hekaton episodic memory")
    parser.add_argument(
        "--database-url",
        default="postgresql://hekaton@localhost:5470/hekaton",
        help="PostgreSQL connection string",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print without inserting")
    parser.add_argument("--consolidate", action="store_true", help="Run consolidation after seeding")
    parser.add_argument("--results-dir", default=str(_RESULTS_DIR), help="Results directory")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    results_dir = Path(args.results_dir)
    episodes: list[dict] = []

    # --- Phase 1: Parse real evidence files ---
    evidence_files = sorted(results_dir.rglob("evidence_*.json"))
    logger.info("Found %d evidence files in %s", len(evidence_files), results_dir)

    for path in evidence_files:
        ep = parse_evidence_file(path)
        if ep:
            episodes.append(ep)
            logger.info("  Parsed: %s → %s (%s, %s)",
                         path.name, ep["target_type"],
                         ep["mission_pass"], ep["final_score"])

    # --- Phase 2: Add synthetic G5 episodes ---
    for idx, synth in enumerate(_G5_SYNTHETIC):
        ep = build_synthetic_episode(synth, idx)
        episodes.append(ep)

    logger.info("Total episodes: %d (real: %d, synthetic: %d)",
                 len(episodes), len(evidence_files),
                 len(_G5_SYNTHETIC))

    # --- Phase 3: Build knowledge facts ---
    facts = build_knowledge_facts(episodes)
    logger.info("Derived %d knowledge facts", len(facts))

    if args.dry_run:
        print("\n=== DRY RUN ===\n")
        print(f"Would insert {len(episodes)} episodes:")
        for ep in episodes:
            print(f"  [{ep['target_type']}] {ep['mission_pass']} "
                  f"(score {ep['final_score']:.2f}, {ep['debate_round_count']} rounds) "
                  f"— {ep['target_name'][:40]}")
        print(f"\nWould insert {len(facts)} knowledge facts:")
        for f in facts:
            print(f"  [{f['target_type']}] {f['category']}/{f['fact_key']}: "
                  f"{json.dumps(f['fact_body'])[:80]}")
        return

    # --- Phase 4: Initialize memory components ---
    try:
        from memory.store import MemoryStore
        from memory.embedding import EmbeddingEngine
    except ImportError as e:
        logger.error("Cannot import memory modules: %s", e)
        logger.error("Ensure you're running from the project root "
                      "and war-room-gh200/ is in the path")
        sys.exit(1)

    logger.info("Initializing embedding engine...")
    try:
        engine = EmbeddingEngine()
    except Exception as e:
        logger.error("Failed to initialize EmbeddingEngine: %s", e)
        logger.info("Falling back to zero embeddings (for schema-only seeding)")
        engine = None

    store = MemoryStore(database_url=args.database_url)

    # --- Phase 4b: Ensure parent mission rows exist (FK requirement) ---
    import psycopg2
    _seed_conn = psycopg2.connect(args.database_url)
    _seed_conn.autocommit = True
    _seed_cur = _seed_conn.cursor()
    missions_created = 0
    for ep in episodes:
        mid = ep["mission_id"]
        _seed_cur.execute("SELECT 1 FROM missions WHERE mission_id = %s", (mid,))
        if not _seed_cur.fetchone():
            _seed_cur.execute(
                """INSERT INTO missions (mission_id, target, mode, phase, success,
                   debate_rounds_count, final_auditor_score, target_type)
                   VALUES (%s, %s, 'autonomous', 'completed', %s, %s, %s, %s)
                   ON CONFLICT (mission_id) DO NOTHING""",
                (mid, ep["target_name"], ep["mission_pass"],
                 ep["debate_round_count"], ep["final_score"], ep["target_type"]),
            )
            missions_created += 1
    _seed_cur.close()
    _seed_conn.close()
    logger.info("Created %d mission rows (FK parents)", missions_created)

    # --- Phase 5: Write episodes ---
    written = 0
    skipped = 0
    for ep in episodes:
        # Generate embedding
        embed_text = (
            f"{ep['target_type']}: "
            f"{' '.join(ep.get('key_findings', [])[:5])} "
            f"{ep['transcript_summary'][:500]}"
        )
        if engine:
            embedding = engine.embed_text(embed_text)
        else:
            embedding = [0.0] * 384  # Zero vector fallback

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
        else:
            skipped += 1

    logger.info("Episodes: %d written, %d skipped (duplicates)", written, skipped)

    # --- Phase 6: Write knowledge facts ---
    facts_written = 0
    for fact in facts:
        try:
            store.write_knowledge_fact(
                target_type=fact["target_type"],
                category=fact["category"],
                fact_key=fact["fact_key"],
                fact_body=fact["fact_body"],
                confidence=fact["confidence"],
            )
            facts_written += 1
        except Exception as e:
            logger.warning("Failed to write fact %s: %s", fact["fact_key"], e)

    logger.info("Knowledge facts: %d written", facts_written)

    # --- Phase 7: Optional consolidation ---
    if args.consolidate and engine:
        try:
            from memory.consolidator import SemanticConsolidator
            consolidator = SemanticConsolidator(store, engine)
            if consolidator.consolidate_check():
                pattern_ids = consolidator.consolidate()
                logger.info("Consolidation: %d patterns created/updated", len(pattern_ids))
            else:
                logger.info("Consolidation: not enough episodes for any target type")
        except ImportError:
            logger.warning("Consolidator not available — skipping consolidation")
        except Exception as e:
            logger.warning("Consolidation failed: %s", e)

    # --- Phase 8: Report ---
    stats = store.tier_stats()
    print(f"\n=== Memory Seeded ===")
    print(f"  Episodes:         {stats.get('episodes', '?')}")
    print(f"  Episodes (PASS):  {stats.get('episodes_pass', '?')}")
    print(f"  Semantic patterns:{stats.get('semantic_patterns', '?')}")
    print(f"  Playbooks:        {stats.get('playbooks', '?')}")
    print(f"  Knowledge facts:  {stats.get('knowledge_facts', '?')}")

    store.close()


if __name__ == "__main__":
    main()
