"""Bridge between formation configs and the VLLMBackend runtime.

Translates a FormationConfig (YAML-loaded) into the dicts that VLLMBackend
and FormationRunner need: persona→port, persona→context, persona→max_tokens,
persona→system_prompt. This eliminates the hardcoded 3-model assumption.

Sprint 23 — Formation B/C support.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    from ..zmq_broker.config_loader import load_persona_yaml as _load_persona_yaml_from_cl
except ImportError:
    try:
        from zmq_broker.config_loader import load_persona_yaml as _load_persona_yaml_from_cl
    except ImportError:
        _load_persona_yaml_from_cl = None  # type: ignore[assignment]

# Role-based defaults for context and max_tokens (tiered strategy, 2026-03-25)
# Keys match actual role values from formation YAML (not generic names).
# Values aligned with gh200-deploy.sh precision-swarm configuration.
_ROLE_CTX_DEFAULTS: dict[str, int] = {
    "architect":  8192,    # Phi-4 14B — core debate
    "sapper":     8192,    # Qwen2.5-Coder-14B/7B — core debate / secondary
    "auditor":    8192,    # DeepSeek-R1-7B — core debate (auditor_2 at 4096 via deploy)
    "command":    4096,    # Qwen2.5-7B — on-demand support
    "worker":     4096,    # Qwen2.5-3B — on-demand support
    "reasoner":   4096,    # Qwen2.5-3B — on-demand support
    "executor":   4096,    # Qwen2.5-3B — on-demand support
    "researcher": 4096,    # Qwen2.5-3B — on-demand support
}

_ROLE_MAX_TOKENS_DEFAULTS: dict[str, int] = {
    "architect":  1024,
    "sapper":     4096,    # Multi-file code output
    "auditor":    2048,    # Chain-of-thought + verdict (R1 needs 2048)
    "command":    2048,
    "worker":     2048,
    "reasoner":   1024,
    "executor":   1024,
    "researcher": 2048,
}


def build_persona_ports(formation: Any) -> dict[str, int]:
    """Build persona_name → vLLM port mapping from formation config.

    Reads port_start from each persona slot. For single-instance slots,
    maps name → port_start. For multi-instance (future), would expand.
    """
    ports: dict[str, int] = {}
    for name, slot in formation.persona_slots.items():
        port = slot.port_start
        if port == 0:
            # Try to read from persona YAML
            port = _read_persona_port(slot.config)
        if port > 0:
            ports[name] = port
        else:
            logger.warning("No port for persona %s — will not be routable", name)
    return ports


def build_persona_ctx(formation: Any) -> dict[str, int]:
    """Build persona_name → max_model_len mapping.

    Uses tiered strategy: role-based defaults from _ROLE_CTX_DEFAULTS.
    Persona YAML max_model_len overrides if set.
    """
    ctx: dict[str, int] = {}
    for name, slot in formation.persona_slots.items():
        # Start with role-based default
        role_ctx = _ROLE_CTX_DEFAULTS.get(slot.role, 8192)
        # Override from persona YAML if available
        yaml_ctx = _read_persona_field(slot.config, "model", "max_model_len")
        ctx[name] = yaml_ctx if yaml_ctx else role_ctx
    return ctx


def build_persona_max_tokens(formation: Any) -> dict[str, int]:
    """Build persona_name → max_tokens mapping.

    Uses role-based defaults from _ROLE_MAX_TOKENS_DEFAULTS.
    Persona YAML max_tokens overrides if set.
    """
    tokens: dict[str, int] = {}
    for name, slot in formation.persona_slots.items():
        role_tokens = _ROLE_MAX_TOKENS_DEFAULTS.get(slot.role, 1024)
        yaml_tokens = _read_persona_field(slot.config, "model", "max_tokens")
        tokens[name] = yaml_tokens if yaml_tokens else role_tokens
    return tokens


def build_persona_model_names(formation: Any) -> dict[str, str]:
    """Build persona_name → served_model_name mapping.

    vLLM uses --served-model-name to identify models. For swarm formations,
    multiple instances of the same model (e.g., sapper_1, sapper_2) share
    the same served_model_name (e.g., "sapper") because they're the same
    model on different ports.
    """
    names: dict[str, str] = {}
    for name, slot in formation.persona_slots.items():
        served_name = _read_persona_field(slot.config, "vllm", "served_model_name")
        # Fallback: use the base role name (strip _1, _2 suffixes)
        if not served_name:
            base = name.rsplit("_", 1)[0] if "_" in name else name
            served_name = base
        names[name] = served_name
    return names


def build_port_model_names(formation: Any) -> dict[int, str]:
    """Build port → model_name reverse mapping for vLLM API calls."""
    mapping: dict[int, str] = {}
    ports = build_persona_ports(formation)
    model_names = build_persona_model_names(formation)
    for name, port in ports.items():
        mapping[port] = model_names.get(name, name)
    return mapping


def build_system_prompts(
    formation: Any,
    agents_dir: Optional[Path] = None,
) -> dict[str, str]:
    """Load system prompts for all personas in the formation.

    Reads prompt_file from each persona YAML config. Falls back to
    a generic role-based prompt if no file exists.
    """
    if agents_dir is None:
        agents_dir = Path(__file__).parents[1] / "agents"

    prompts: dict[str, str] = {}
    for name, slot in formation.persona_slots.items():
        prompt_path = _read_persona_field(slot.config, "prompt_file")
        if prompt_path:
            full_path = agents_dir.parents[1] / prompt_path
            if full_path.exists():
                prompts[name] = full_path.read_text()
                continue
        # Fallback: use base role prompt (e.g., sapper_2 → sapper.md)
        base = name.rsplit("_", 1)[0] if "_" in name else name
        fallback = agents_dir / f"{base}.md"
        if fallback.exists():
            prompts[name] = fallback.read_text()
        else:
            prompts[name] = f"You are {name}, role: {slot.role}."
            logger.warning("No prompt file for %s — using generic", name)
    return prompts


def build_all(
    formation: Any,
    agents_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Build all runtime parameters from a formation config.

    Returns a dict with keys: persona_ports, persona_ctx, persona_max_tokens,
    persona_model_names, port_model_names, system_prompts.
    """
    return {
        "persona_ports": build_persona_ports(formation),
        "persona_ctx": build_persona_ctx(formation),
        "persona_max_tokens": build_persona_max_tokens(formation),
        "persona_model_names": build_persona_model_names(formation),
        "port_model_names": build_port_model_names(formation),
        "system_prompts": build_system_prompts(formation, agents_dir),
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_persona_yaml_cache: dict[str, dict] = {}


def _load_persona_yaml(config_path: str) -> dict:
    """Load and cache a persona YAML file.

    Delegates to config_loader.load_persona_yaml when available so that
    all YAML I/O is centralised.  Falls back to a local path search when the
    import is unavailable (e.g. isolated test environments).
    """
    if not config_path:
        return {}
    if config_path in _persona_yaml_cache:
        return _persona_yaml_cache[config_path]

    if _load_persona_yaml_from_cl is not None:
        data = _load_persona_yaml_from_cl(config_path)
    else:
        # Fallback: search relative to cwd and project root
        import yaml  # noqa: PLC0415 — local import to avoid top-level dependency
        data = {}
        for root in [Path.cwd(), Path(__file__).parents[3]]:
            full = root / config_path
            if full.exists():
                with open(full) as f:
                    data = yaml.safe_load(f) or {}
                break
        else:
            logger.warning("Persona YAML not found: %s", config_path)

    _persona_yaml_cache[config_path] = data
    return data


def _read_persona_port(config_path: str) -> int:
    """Read vllm.port from a persona YAML."""
    data = _load_persona_yaml(config_path)
    return data.get("vllm", {}).get("port", 0)


def _read_persona_field(config_path: str, *keys: str) -> Any:
    """Read a nested field from a persona YAML.

    _read_persona_field("config/personas/sapper.yaml", "model", "max_tokens")
    → reads config['model']['max_tokens']

    Single key: _read_persona_field("...", "prompt_file") → config['prompt_file']
    """
    data = _load_persona_yaml(config_path)
    for key in keys:
        if isinstance(data, dict):
            data = data.get(key)
        else:
            return None
    return data
