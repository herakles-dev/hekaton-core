"""Hekaton self-improvement scaffold (Track 2, Gate G10).

Automated prompt evolution via trajectory analysis, staging sandbox,
and degenerate detection. See research/23-self-improving-scaffolds.md.

Modules:
    trajectory  — Parse mission logs, classify failures, attribute blame
    store       — PostgreSQL + git-versioned prompt lineage
    prompt_gen  — OPRO-style prompt mutation via Gemini API
    staging     — Sandbox evaluation of candidate prompts
    degenerate  — Mode collapse, reward hacking, drift detection
    rollback    — Auto-revert on production degradation
    controller  — Orchestrate full evolution cycle
"""
