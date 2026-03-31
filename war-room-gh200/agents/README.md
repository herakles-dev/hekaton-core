# War Room Persona Prompts

## Active Prompts (v2 — Sprint 10+)

The `v2/` directory contains the prompt files using the Sprint 10 prompt engine format
(YAML frontmatter + composable sections). These define persona behaviour; actual model
selection is controlled by `config/personas/*.yaml` (one YAML per formation role):

- `v2/architect.prompt.md` — The Architect (legacy: Llama-3.3-70B; Formation A/D: Phi-4 14B via `config/personas/architect-phi4.yaml`)
- `v2/sapper.prompt.md` — The Sapper (legacy: Qwen2.5-Coder-32B; Formation A/D: Qwen2.5-Coder-7B/14B via `config/personas/sapper-qwen7b.yaml`)
- `v2/auditor.prompt.md` — The Auditor (legacy: Qwen2.5-Coder-14B; Formation A/D: DeepSeek-R1-7B via `config/personas/auditor-r1.yaml`)
- `v2/scribe.prompt.md` — The Scribe (Gemini API-only since Sprint 18)

These are loaded by `war-room-gh200/zmq_broker/config_loader.py` via the prompt engine.

## Legacy Prompts (v1 — root directory)

The `.md` files in this directory are v1 prompts from Sprints 1-9. They serve as fallback
if the v2 prompt engine is disabled (`--no-prompt-engine`). Do not edit these for new features.

- `architect.md`, `sapper.md`, `auditor.md`, `scribe.md` — v1 persona prompts
- `auditor_grounding.md` — Auditor grounding context (G3+)
- `auditor_rubric.yaml` — Auditor scoring rubric
- `debate_format.json` — Structured debate format spec
- `quantization_config.yaml` — Model quantization config
- `language-hints.yaml` — Per-language hints for Sapper (Sprint 13)
