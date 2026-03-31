"""War Room configuration loader.

Loads config/war-room.yaml + config/personas/*.yaml and returns typed dataclasses.
Loads config/formations/*.yaml for plug-and-play formation definitions (G12).
Loads config/roles/*.yaml for role definitions (prompt engine).
CLI overrides take precedence over YAML values.
"""

import functools
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

try:
    from ..formations.topology import TopologyGraph, parse_topology
except ImportError:
    # Fallback for sys.path-based imports (test harness, scripts)
    from formations.topology import TopologyGraph, parse_topology

logger = logging.getLogger(__name__)


@dataclass
class ModelConfig:
    primary: str
    fallback: Optional[str] = None
    quantization: str = "AWQ-INT4"
    max_tokens: int = 1024
    temperature: float = 0.2
    max_model_len: int = 4096


@dataclass
class VllmConfig:
    port: int = 8000
    gpu_memory_utilization: float = 0.10
    served_model_name: str = ""
    enforce_eager: bool = True
    dtype: str = "float16"


@dataclass
class ZmqPersonaConfig:
    receives_from: list[str] = field(default_factory=list)
    sends_to: list[str] = field(default_factory=list)
    socket_type: str = "PUSH"


@dataclass
class PersonaConfig:
    name: str
    role: str
    description: str = ""
    model: ModelConfig = field(default_factory=ModelConfig)
    scope: dict = field(default_factory=dict)
    zmq: ZmqPersonaConfig = field(default_factory=ZmqPersonaConfig)
    vllm: VllmConfig = field(default_factory=VllmConfig)
    prompt_file: str = ""


@dataclass
class DebateConfig:
    max_rounds: int = 5
    round_timeout_s: int = 60
    pass_threshold: float = 0.75
    max_model_len: int = 4096
    architect_max_model_len: int = 7168


@dataclass
class InferenceConfig:
    engine: str = "vllm"
    host: str = "localhost"
    docker_image: str = "vllm/vllm-openai:latest"
    launch_order: list[str] = field(default_factory=lambda: ["auditor", "sapper", "architect"])
    enforce_eager: bool = True
    quantization: str = "awq"
    dtype: str = "float16"


@dataclass
class ZmqConfig:
    transport: str = "ipc"
    ipc_dir: str = "/tmp/hekaton"
    topology: str = "architect->sapper->auditor->sapper(loop)"
    heartbeat_interval_ms: int = 5000


@dataclass
class StorageConfig:
    database_url: str = "postgresql://hekaton@localhost:5470/hekaton"
    evidence_dir: str = "results/"
    sitrep_dir: str = "results/missions/"


@dataclass
class KillSwitchConfig:
    max_tokens: int = 50000
    max_runtime_minutes: int = 30
    max_cost_usd: float = 0.50
    max_hbm3e_percent: int = 95


@dataclass
class SecurityConfig:
    encryption: str = "AES-256-GCM"
    kill_switches: KillSwitchConfig = field(default_factory=KillSwitchConfig)
    context_wipe: bool = True
    audit_trail: bool = True


@dataclass
class PipeliningConfig:
    max_concurrent_missions: int = 3
    stagger_delay_s: int = 10
    gpu_util_target: float = 0.75
    backpressure_threshold: float = 0.90

@dataclass
class DcgmConfig:
    enabled: bool = True
    port: int = 9400
    image: str = "nvcr.io/nvidia/k8s/dcgm-exporter:4.5.2-4.8.1-distroless"
    cpuset: str = "65"

@dataclass
class Hbm3eMonitorConfig:
    enabled: bool = True
    poll_interval_s: int = 5
    warning_threshold_gb: int = 90
    critical_threshold_gb: int = 94
    cpuset: str = "64"

@dataclass
class MonitoringConfig:
    dcgm_exporter: DcgmConfig = field(default_factory=DcgmConfig)
    app_metrics_port: int = 9401
    app_metrics_cpuset: str = "66"
    hbm3e_monitor: Hbm3eMonitorConfig = field(default_factory=Hbm3eMonitorConfig)
    sitrep_scorer_cpuset: str = "67,68"

@dataclass
class TargetEntry:
    name: str
    type: str = "elf-binary"
    path: str = ""
    complexity: str = "low"
    goal: str = ""           # project-build: task description for Architect
    language: str = "python" # project-build: target language runtime

@dataclass
class TargetsConfig:
    available: list[TargetEntry] = field(default_factory=list)
    rotation_strategy: str = "round-robin"

@dataclass
class SharedMemoryConfig:
    enabled: bool = True
    prefix: str = "hekaton_"
    debate_buffer_mb: int = 256
    numa_node: int = 0

@dataclass
class EnduranceConfig:
    duration_hours: int = 4
    checkpoint_interval_minutes: int = 15
    min_missions_total: int = 5
    min_pass_rate: float = 0.50
    min_gpu_util_avg: float = 0.60
    hbm3e_stability_tolerance: float = 0.05
    sitrep_quality_tolerance: float = 0.20
    grace_cpu_active: bool = False


@dataclass
class WarRoomConfig:
    name: str = "default-war-room"
    description: str = ""
    personas: dict[str, PersonaConfig] = field(default_factory=dict)
    debate: DebateConfig = field(default_factory=DebateConfig)
    inference: InferenceConfig = field(default_factory=InferenceConfig)
    zmq: ZmqConfig = field(default_factory=ZmqConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    pipelining: PipeliningConfig = field(default_factory=PipeliningConfig)
    monitoring: MonitoringConfig = field(default_factory=MonitoringConfig)
    targets: TargetsConfig = field(default_factory=TargetsConfig)
    shared_memory: SharedMemoryConfig = field(default_factory=SharedMemoryConfig)
    endurance: EnduranceConfig = field(default_factory=EnduranceConfig)


# ---------------------------------------------------------------------------
# Formation Configuration (G12)
# ---------------------------------------------------------------------------


@dataclass
class FormationPersonaSlot:
    """A persona slot in a formation definition."""

    role: str
    config: str = ""                    # Path to persona YAML
    position: str = "middle"            # entry | middle | terminal
    produces: list[str] = field(default_factory=list)
    consumes: list[str] = field(default_factory=list)
    review_focus: Optional[str] = None  # For parallel-review
    instance_count: int = 1             # Number of instances of this persona (Sprint 23: swarm support)
    port_start: int = 0                 # Base port; instances get port_start, port_start+1, etc.
    prompt_tier: str = ""               # "small", "medium", "large", or "" for auto-detect


@dataclass
class EscalationConfig:
    """API escalation configuration for a formation."""

    enabled: bool = False
    provider: str = "gemini"
    model: str = "gemini-2.5-flash"
    trigger: str = "complexity_threshold"
    threshold: float = 0.65


@dataclass
class PostDebateConfig:
    """Post-debate processing (e.g., Scribe)."""

    enabled: bool = True
    mode: str = "api"
    provider: str = "gemini"
    model: str = "gemini-2.5-flash"
    task: str = "sitrep_compilation"


@dataclass
class FormationDebateConfig:
    """Debate rules specific to a formation."""

    max_rounds: int = 5
    round_timeout_s: int = 300
    pass_threshold: float = 0.75
    early_termination_enabled: bool = True
    early_termination_min_round: int = 3
    zero_score_exit: bool = True
    consensus_enabled: bool = False
    consensus_mode: str = "majority"  # "majority" | "unanimous"
    consensus_auditor_count: int = 1


@dataclass
class FormationConfig:
    """A complete formation definition loaded from YAML.

    Combines topology, persona slots, debate rules, escalation,
    and post-debate processing into a single deployable unit.
    """

    name: str
    version: str = "1.0.0"
    description: str = ""
    topology_str: str = ""
    topology: Optional[TopologyGraph] = None
    secondary_topology_str: str = ""
    secondary_topology: Optional[TopologyGraph] = None
    persona_slots: dict[str, FormationPersonaSlot] = field(default_factory=dict)
    debate: FormationDebateConfig = field(default_factory=FormationDebateConfig)
    escalation: EscalationConfig = field(default_factory=EscalationConfig)
    post_debate: Optional[PostDebateConfig] = None
    tags: list[str] = field(default_factory=list)
    min_personas: int = 3
    max_personas: int = 5

    def validate(self) -> list[str]:
        """Validate the formation configuration.

        Returns list of error messages. Empty = valid.
        """
        errors: list[str] = []

        if not self.name:
            errors.append("Formation name is required")

        if not self.topology_str:
            errors.append("Topology string is required")

        # Accumulate all topology node names across primary + secondary
        all_topo_nodes: set[str] = set()

        if self.topology:
            errors.extend(self.topology.validate())
            # Check that topology nodes match persona slots
            topo_nodes = set(self.topology.node_names)
            all_topo_nodes |= topo_nodes
            slot_names = set(self.persona_slots.keys())
            # API nodes in topology might not need persona slots
            api_names = {n.name for n in self.topology.api_nodes}
            actor_nodes = topo_nodes - api_names
            missing = actor_nodes - slot_names
            if missing:
                errors.append(
                    f"Topology nodes without persona slots: {missing}"
                )

        # Validate secondary topology
        if self.secondary_topology:
            sec_errors = self.secondary_topology.validate()
            for e in sec_errors:
                errors.append(f"Secondary topology: {e}")
            sec_topo_nodes = set(self.secondary_topology.node_names)
            all_topo_nodes |= sec_topo_nodes
            # Check secondary topology nodes have persona slots
            sec_api_names = {n.name for n in self.secondary_topology.api_nodes}
            sec_actor_nodes = sec_topo_nodes - sec_api_names
            slot_names = set(self.persona_slots.keys())
            missing_sec = sec_actor_nodes - slot_names
            if missing_sec:
                errors.append(
                    f"Secondary topology nodes without persona slots: {missing_sec}"
                )

        # Warn on persona slots not present in any topology.
        # These are typically on-demand agents activated by the Command layer
        # rather than part of the debate loop topology. We log warnings but do
        # NOT add them as errors so validate() still returns [] for valid configs.
        for slot_name in self.persona_slots:
            if slot_name not in all_topo_nodes:
                role_cfg = self.persona_slots[slot_name]
                on_demand = getattr(role_cfg, "on_demand", False)
                logger.warning(
                    "Persona slot '%s' not in any topology (on_demand=%s) — "
                    "treat as on-demand agent",
                    slot_name,
                    on_demand,
                )

        n_slots = len(self.persona_slots)
        if n_slots < self.min_personas:
            errors.append(
                f"Formation requires {self.min_personas} personas, "
                f"got {n_slots}"
            )

        return errors


def load_formation(
    formation_path: str,
    project_root: Optional[Path] = None,
) -> FormationConfig:
    """Load a formation YAML file into a FormationConfig.

    Args:
        formation_path: Path to the formation YAML file.
        project_root: Project root for resolving persona config paths.

    Returns:
        Fully populated FormationConfig with parsed topology.
    """
    path = Path(formation_path)
    if not path.exists():
        raise FileNotFoundError(f"Formation file not found: {path}")

    with open(path) as f:
        data = yaml.safe_load(f)

    # Parse primary topology
    topology_str = data.get("topology", "")
    topology = parse_topology(topology_str) if topology_str else None

    # Parse secondary topology (parallel debate lane)
    secondary_topo_str = data.get("secondary_topology", "")
    secondary_topo: Optional[TopologyGraph] = None
    if secondary_topo_str:
        try:
            secondary_topo = parse_topology(secondary_topo_str)
        except Exception as exc:
            logger.warning("Failed to parse secondary_topology: %s", exc)

    # Parse persona slots
    persona_slots: dict[str, FormationPersonaSlot] = {}
    for slot_name, slot_data in data.get("personas", {}).items():
        # Derive role from slot name if not explicitly set (strip _2, _3 suffixes)
        derived_role = slot_data.get(
            "role",
            slot_name.rstrip("_0123456789").rstrip("_"),
        )
        persona_slots[slot_name] = FormationPersonaSlot(
            role=derived_role,
            config=slot_data.get("config", ""),
            position=slot_data.get("position", "middle"),
            produces=slot_data.get("produces", []),
            consumes=slot_data.get("consumes", []),
            review_focus=slot_data.get("review_focus"),
            instance_count=slot_data.get("instance_count", 1),
            port_start=slot_data.get("port_start", 0),
            prompt_tier=slot_data.get("prompt_tier", ""),
        )

    # Parse debate config
    debate_data = data.get("debate", {})
    early_term = debate_data.get("early_termination", {})
    consensus_data = debate_data.get("consensus", {})
    debate = FormationDebateConfig(
        max_rounds=debate_data.get("max_rounds", 5),
        round_timeout_s=debate_data.get("round_timeout_s", 300),
        pass_threshold=debate_data.get("pass_threshold", 0.75),
        early_termination_enabled=early_term.get("enabled", True),
        early_termination_min_round=early_term.get("min_round", 3),
        zero_score_exit=early_term.get("zero_score_exit", True),
        consensus_enabled=consensus_data.get("enabled", False),
        consensus_mode=consensus_data.get("mode", "majority"),
        consensus_auditor_count=consensus_data.get("auditor_count", 1),
    )

    # Parse escalation
    esc_data = data.get("escalation", {})
    escalation = EscalationConfig(
        enabled=esc_data.get("enabled", False),
        provider=esc_data.get("provider", "gemini"),
        model=esc_data.get("model", "gemini-2.5-flash"),
        trigger=esc_data.get("trigger", "complexity_threshold"),
        threshold=esc_data.get("threshold", 0.65),
    )

    # Parse post-debate
    post_debate = None
    pd_data = data.get("post_debate", {}).get("scribe", {})
    if pd_data.get("enabled", False):
        post_debate = PostDebateConfig(
            enabled=True,
            mode=pd_data.get("mode", "api"),
            provider=pd_data.get("provider", "gemini"),
            model=pd_data.get("model", "gemini-2.5-flash"),
            task=pd_data.get("task", "sitrep_compilation"),
        )

    return FormationConfig(
        name=data.get("name", ""),
        version=data.get("version", "1.0.0"),
        description=data.get("description", ""),
        topology_str=topology_str,
        topology=topology,
        secondary_topology_str=secondary_topo_str,
        secondary_topology=secondary_topo,
        persona_slots=persona_slots,
        debate=debate,
        escalation=escalation,
        post_debate=post_debate,
        tags=data.get("tags", []),
        min_personas=data.get("min_personas", 3),
        max_personas=data.get("max_personas", 5),
    )


def list_formations(
    formations_dir: Optional[str] = None,
) -> list[str]:
    """List available formation YAML files.

    Args:
        formations_dir: Path to formations directory.
            Default: config/formations/ under project root.

    Returns:
        List of formation file paths.
    """
    if formations_dir:
        fdir = Path(formations_dir)
    else:
        fdir = _find_project_root() / "config" / "formations"

    if not fdir.exists():
        return []

    return sorted(str(p) for p in fdir.glob("*.yaml"))


def load_all_formations(
    formations_dir: Optional[str] = None,
) -> dict[str, FormationConfig]:
    """Load all formation YAML files from a directory.

    Returns:
        Dict mapping formation name to FormationConfig.
    """
    paths = list_formations(formations_dir)
    formations: dict[str, FormationConfig] = {}
    for path in paths:
        try:
            fc = load_formation(path)
            formations[fc.name] = fc
        except Exception as exc:
            logger.warning("Failed to load formation %s: %s", path, exc)
    return formations


# ---------------------------------------------------------------------------
# Prompt Engine — role definitions + tiered prompt resolution
# ---------------------------------------------------------------------------

_TIER_MARKERS: dict[str, str] = {
    "70b": "large", "32b": "large", "14b": "large",
    "9b": "medium", "8b": "medium", "7b": "medium",
    "4b": "small", "3b": "small", "2b": "small", "1b": "small",
}

# Known models whose names don't contain a parameter size marker.
# Keys are lowercased substrings of the model ID; values are tiers.
_KNOWN_MODEL_TIERS: dict[str, str] = {
    "phi-4": "large",    # Phi-4 is 14B
    "phi4": "large",
}


def auto_detect_tier(model_id: str) -> str:
    """Detect prompt tier from model ID based on parameter count.

    Resolution order:
    1. Scan model_id for numeric size markers (70b, 14b, 7b, 3b, etc.)
    2. Match against known model name substrings (phi-4, etc.)
    3. Default to "medium" for unrecognised models.

    Args:
        model_id: HuggingFace model ID or any string containing a size marker.

    Returns:
        "large" (11B+), "medium" (5-10B), "small" (≤4B), or "medium" as default.
    """
    model_lower = model_id.lower()
    for marker, tier in _TIER_MARKERS.items():
        if marker in model_lower:
            return tier
    for known, tier in _KNOWN_MODEL_TIERS.items():
        if known in model_lower:
            return tier
    # Default to medium for unknown sizes
    return "medium"


@functools.lru_cache(maxsize=32)
def load_role_prompt(
    role: str,
    tier: str = "",
    project_root: Optional[Path] = None,
) -> str:
    """Load the system prompt for a role at a specific tier.

    Resolution order:
    1. config/prompts/{role}/{tier}.md  (if tier specified)
    2. config/prompts/{role}/medium.md  (default tier)
    3. war-room-gh200/agents/{role}.md  (legacy fallback)
    4. ""                               (role has no prompt)

    Args:
        role: Role name (e.g. "sapper", "auditor").
        tier: Prompt tier — "small", "medium", "large", or "" for default.
        project_root: Project root path. Auto-detected if None.

    Returns:
        Prompt text as a string, or "" if no prompt found.
    """
    root = project_root if project_root is not None else _find_project_root()

    if tier:
        tiered_path = root / "config" / "prompts" / role / f"{tier}.md"
        if tiered_path.exists():
            return tiered_path.read_text()

    # Default tier fallback
    default_path = root / "config" / "prompts" / role / "medium.md"
    if default_path.exists():
        return default_path.read_text()

    # Legacy fallback
    legacy_path = root / "war-room-gh200" / "agents" / f"{role}.md"
    if legacy_path.exists():
        return legacy_path.read_text()

    logger.debug("load_role_prompt: no prompt found for role=%r tier=%r", role, tier)
    return ""


def load_role_config(role: str, project_root: Optional[Path] = None) -> dict:
    """Load the role definition YAML for a given role name.

    Args:
        role: Role name (e.g. "sapper", "auditor").
        project_root: Project root path. Auto-detected if None.

    Returns:
        Parsed YAML dict, or empty dict if role file not found.
    """
    root = project_root if project_root is not None else _find_project_root()
    role_path = root / "config" / "roles" / f"{role}.yaml"

    try:
        with open(role_path) as f:
            return yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("load_role_config: failed to load %s (%s)", role_path, exc)
        return {}


def clear_prompt_cache() -> None:
    """Clear the prompt resolution cache (useful in tests or after prompt file changes)."""
    load_role_prompt.cache_clear()


# ---------------------------------------------------------------------------
# Cached singletons — simple lru_cache wrappers (no class needed)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def get_config() -> WarRoomConfig:
    """Return the main war-room.yaml config (cached singleton).

    Subsequent calls return the same object without re-reading disk.
    Call clear_config_cache() to force a reload (e.g. in tests).
    """
    return load_config()


@functools.lru_cache(maxsize=8)
def get_formation(name: str) -> FormationConfig:
    """Return a formation config by name (cached, up to 8 formations).

    Args:
        name: Formation name matching a file in config/formations/{name}.yaml.

    Raises:
        FileNotFoundError: If the formation YAML does not exist.
        ValueError: If ``name`` is empty.
    """
    if not name:
        raise ValueError("Formation name must be non-empty")
    path = _find_project_root() / "config" / "formations" / f"{name}.yaml"
    return load_formation(str(path))


def clear_config_cache() -> None:
    """Clear all cached configs and prompts (useful in tests or after config file changes)."""
    get_config.cache_clear()
    get_formation.cache_clear()
    load_role_prompt.cache_clear()


def load_persona_yaml(config_path: str) -> dict:
    """Load a persona YAML file and return the raw dict.

    Searches relative to the project root, then relative to cwd.
    Returns an empty dict if the file is not found.

    This is the canonical raw-YAML loader for persona files so that
    formation_bridge.py and similar modules do not need to open YAML
    directly.
    """
    if not config_path:
        return {}

    root = _find_project_root()
    for base in (root, Path.cwd()):
        full = base / config_path
        if full.exists():
            with open(full) as f:
                return yaml.safe_load(f) or {}

    logger.warning("Persona YAML not found: %s", config_path)
    return {}


def load_router_yaml(config_path: Optional[Path] = None) -> dict:
    """Load router.yaml and return the raw dict.

    Args:
        config_path: Explicit path to router.yaml.  When None, the file is
            auto-detected from the project root.

    Returns:
        Parsed YAML dict, or empty dict on any error.
    """
    if config_path is not None:
        path = config_path
    else:
        root = _find_project_root()
        path = root / "config" / "router.yaml"

    try:
        with open(path) as f:
            data = yaml.safe_load(f) or {}
        logger.info("load_router_yaml: loaded from %s", path)
        return data
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("load_router_yaml: failed to load %s (%s); returning {}", path, exc)
        return {}


def load_formation_yaml(name_or_path: str) -> dict:
    """Load a formation YAML file and return the raw dict.

    Args:
        name_or_path: Formation name (looked up in config/formations/) or an
            explicit file path.

    Returns:
        Parsed YAML dict, or empty dict on error.
    """
    p = Path(name_or_path)
    if not p.suffix:
        # Treat as a name: resolve to config/formations/{name}.yaml
        p = _find_project_root() / "config" / "formations" / f"{name_or_path}.yaml"

    try:
        with open(p) as f:
            return yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("load_formation_yaml: failed to load %s (%s); returning {}", p, exc)
        return {}


def _find_project_root() -> Path:
    """Walk up from this file to find the project root (contains config/)."""
    current = Path(__file__).resolve().parent
    for _ in range(10):
        if (current / "config" / "war-room.yaml").exists():
            return current
        current = current.parent
    raise FileNotFoundError("Cannot find project root with config/war-room.yaml")


def _load_persona(persona_path: Path) -> PersonaConfig:
    """Load a single persona YAML file into a PersonaConfig."""
    with open(persona_path) as f:
        data = yaml.safe_load(f)

    model_data = data.get("model", {})
    model = ModelConfig(
        primary=model_data.get("primary", ""),
        fallback=model_data.get("fallback"),
        quantization=model_data.get("quantization", "AWQ-INT4"),
        max_tokens=model_data.get("max_tokens", 1024),
        temperature=model_data.get("temperature", 0.2),
        max_model_len=model_data.get("max_model_len", 4096),
    )

    zmq_data = data.get("zmq", {})
    zmq = ZmqPersonaConfig(
        receives_from=zmq_data.get("receives_from", []),
        sends_to=zmq_data.get("sends_to", []),
        socket_type=zmq_data.get("socket_type", "PUSH"),
    )

    vllm_data = data.get("vllm", {})
    vllm = VllmConfig(
        port=vllm_data.get("port", 8000),
        gpu_memory_utilization=vllm_data.get("gpu_memory_utilization", 0.10),
        served_model_name=vllm_data.get("served_model_name", data.get("name", "")),
        enforce_eager=vllm_data.get("enforce_eager", True),
        dtype=vllm_data.get("dtype", "float16"),
    )

    return PersonaConfig(
        name=data.get("name", ""),
        role=data.get("role", ""),
        description=data.get("description", ""),
        model=model,
        scope=data.get("scope", {}),
        zmq=zmq,
        vllm=vllm,
        prompt_file=data.get("prompt_file", ""),
    )


def load_config(
    config_path: Optional[str] = None,
    overrides: Optional[dict] = None,
) -> WarRoomConfig:
    """Load War Room configuration from YAML files.

    Args:
        config_path: Path to war-room.yaml. Auto-detected if None.
        overrides: Dict of CLI overrides (e.g. {"debate.max_rounds": 3}).

    Returns:
        Fully populated WarRoomConfig dataclass.
    """
    if config_path:
        root = Path(config_path).resolve().parent.parent
        wr_path = Path(config_path)
    else:
        root = _find_project_root()
        wr_path = root / "config" / "war-room.yaml"

    with open(wr_path) as f:
        wr_data = yaml.safe_load(f)

    # Load persona configs
    personas = {}
    for persona_name, persona_ref in wr_data.get("personas", {}).items():
        persona_config_path = persona_ref.get("config", "")
        full_path = root / persona_config_path
        if full_path.exists():
            pc = _load_persona(full_path)
            # Override gpu_memory_utilization and port from war-room.yaml
            if "gpu_memory_utilization" in persona_ref:
                pc.vllm.gpu_memory_utilization = persona_ref["gpu_memory_utilization"]
            if "port" in persona_ref:
                pc.vllm.port = persona_ref["port"]
            personas[persona_name] = pc
        else:
            logger.warning("Persona YAML not found: %s — using defaults", full_path)
            # Minimal config from war-room.yaml reference
            personas[persona_name] = PersonaConfig(
                name=persona_name,
                role="unknown",
                vllm=VllmConfig(
                    port=persona_ref.get("port", 8000),
                    gpu_memory_utilization=persona_ref.get("gpu_memory_utilization", 0.10),
                ),
            )

    # Build debate config
    debate_data = wr_data.get("debate", {})
    debate = DebateConfig(
        max_rounds=debate_data.get("max_rounds", 5),
        round_timeout_s=debate_data.get("round_timeout_s", 60),
        pass_threshold=debate_data.get("pass_threshold", 0.75),
        max_model_len=debate_data.get("max_model_len", 4096),
        architect_max_model_len=debate_data.get("architect_max_model_len", 7168),
    )

    # Build inference config
    inf_data = wr_data.get("inference", {})
    inference = InferenceConfig(
        engine=inf_data.get("engine", "vllm"),
        host=inf_data.get("host", "localhost"),
        docker_image=inf_data.get("docker_image", "vllm/vllm-openai:latest"),
        launch_order=inf_data.get("launch_order", ["auditor", "sapper", "architect"]),
        enforce_eager=inf_data.get("enforce_eager", True),
        quantization=inf_data.get("quantization", "awq"),
        dtype=inf_data.get("dtype", "float16"),
    )

    # Build zmq config
    zmq_data = wr_data.get("zmq", {})
    zmq = ZmqConfig(
        transport=zmq_data.get("transport", "ipc"),
        ipc_dir=zmq_data.get("ipc_dir", "/tmp/hekaton"),
        topology=zmq_data.get("topology", ""),
        heartbeat_interval_ms=zmq_data.get("heartbeat_interval_ms", 5000),
    )

    # Build storage config
    stor_data = wr_data.get("storage", {})
    db_url = stor_data.get("database_url", "postgresql://hekaton@localhost:5470/hekaton")
    # Expand environment variables in database_url
    db_url = os.path.expandvars(db_url)
    storage = StorageConfig(
        database_url=db_url,
        evidence_dir=stor_data.get("evidence_dir", "results/"),
        sitrep_dir=stor_data.get("sitrep_dir", "results/missions/"),
    )

    # Build security config
    sec_data = wr_data.get("security", {})
    ks_data = sec_data.get("kill_switches", {})
    security = SecurityConfig(
        encryption=sec_data.get("encryption", "AES-256-GCM"),
        kill_switches=KillSwitchConfig(
            max_tokens=ks_data.get("max_tokens", 50000),
            max_runtime_minutes=ks_data.get("max_runtime_minutes", 30),
            max_cost_usd=ks_data.get("max_cost_usd", 0.50),
            max_hbm3e_percent=ks_data.get("max_hbm3e_percent", 95),
        ),
        context_wipe=sec_data.get("context_wipe", True),
        audit_trail=sec_data.get("audit_trail", True),
    )

    # Build pipelining config
    pip_data = wr_data.get("pipelining", {})
    pipelining = PipeliningConfig(
        max_concurrent_missions=pip_data.get("max_concurrent_missions", 3),
        stagger_delay_s=pip_data.get("stagger_delay_s", 10),
        gpu_util_target=pip_data.get("gpu_util_target", 0.75),
        backpressure_threshold=pip_data.get("backpressure_threshold", 0.90),
    )

    # Build monitoring config
    mon_data = wr_data.get("monitoring", {})
    dcgm_data = mon_data.get("dcgm_exporter", {})
    dcgm = DcgmConfig(
        enabled=dcgm_data.get("enabled", True),
        port=dcgm_data.get("port", 9400),
        image=dcgm_data.get("image", "nvcr.io/nvidia/k8s/dcgm-exporter:4.5.2-4.8.1-distroless"),
        cpuset=dcgm_data.get("cpuset", "65"),
    )
    hbm_data = mon_data.get("hbm3e_monitor", {})
    hbm3e_monitor = Hbm3eMonitorConfig(
        enabled=hbm_data.get("enabled", True),
        poll_interval_s=hbm_data.get("poll_interval_s", 5),
        warning_threshold_gb=hbm_data.get("warning_threshold_gb", 90),
        critical_threshold_gb=hbm_data.get("critical_threshold_gb", 94),
        cpuset=hbm_data.get("cpuset", "64"),
    )
    app_metrics_data = mon_data.get("app_metrics", {})
    monitoring = MonitoringConfig(
        dcgm_exporter=dcgm,
        app_metrics_port=app_metrics_data.get("port", 9401),
        app_metrics_cpuset=app_metrics_data.get("cpuset", "66"),
        hbm3e_monitor=hbm3e_monitor,
        sitrep_scorer_cpuset=mon_data.get("sitrep_scorer", {}).get("cpuset", "67,68"),
    )

    # Build targets config
    tgt_data = wr_data.get("targets", {})
    available_targets = [
        TargetEntry(
            name=t.get("name", ""),
            type=t.get("type", "elf-binary"),
            path=t.get("path", ""),
            complexity=t.get("complexity", "low"),
            goal=t.get("goal", ""),
            language=t.get("language", "python"),
        )
        for t in tgt_data.get("available", [])
    ]
    targets = TargetsConfig(
        available=available_targets,
        rotation_strategy=tgt_data.get("rotation_strategy", "round-robin"),
    )

    # Build shared memory config
    shm_data = wr_data.get("shared_memory", {})
    shared_memory = SharedMemoryConfig(
        enabled=shm_data.get("enabled", True),
        prefix=shm_data.get("prefix", "hekaton_"),
        debate_buffer_mb=shm_data.get("debate_buffer_mb", 256),
        numa_node=shm_data.get("numa_node", 0),
    )

    # Build endurance config
    end_data = wr_data.get("endurance", {})
    endurance = EnduranceConfig(
        duration_hours=end_data.get("duration_hours", 4),
        checkpoint_interval_minutes=end_data.get("checkpoint_interval_minutes", 15),
        min_missions_total=end_data.get("min_builds_total", end_data.get("min_missions_total", 5)),
        min_pass_rate=end_data.get("min_pass_rate", 0.50),
        min_gpu_util_avg=end_data.get("min_gpu_util_avg", 0.60),
        hbm3e_stability_tolerance=end_data.get("hbm3e_stability_tolerance", 0.05),
        sitrep_quality_tolerance=end_data.get("sitrep_quality_tolerance", 0.20),
        grace_cpu_active=end_data.get("grace_cpu_active", False),
    )

    config = WarRoomConfig(
        name=wr_data.get("name", "default-war-room"),
        description=wr_data.get("description", ""),
        personas=personas,
        debate=debate,
        inference=inference,
        zmq=zmq,
        storage=storage,
        security=security,
        pipelining=pipelining,
        monitoring=monitoring,
        targets=targets,
        shared_memory=shared_memory,
        endurance=endurance,
    )

    # Apply CLI overrides (dot-separated paths)
    if overrides:
        for key, value in overrides.items():
            parts = key.split(".")
            obj = config
            for part in parts[:-1]:
                obj = getattr(obj, part)
            setattr(obj, parts[-1], value)

    return config
