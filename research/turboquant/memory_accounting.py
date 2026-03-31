"""
Formation-aware VRAM planner with TurboQuant projection.

Module-level functions:
    kv_cache_bytes_fp16(num_kv_heads, head_dim, num_layers, max_seq_len) -> int
    tq_compression_ratio(bits) -> float

FormationMemoryPlanner:
    FormationMemoryPlanner(yaml_path)        # Pass YAML path directly
    .formation_name                          # "precision-swarm"
    .models                                  # list of model dicts
    .plan(bit_width=3.0)                     # returns VRAM breakdown dict
    .report(bit_width=3.0)                   # human-readable string

Compression ratio: FP16 (16 bits) / target_bits = e.g. 16/3 ≈ 5.33x at 3-bit.
"""

import yaml
from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Module-level functions
# ---------------------------------------------------------------------------


def kv_cache_bytes_fp16(
    num_kv_heads: int,
    head_dim: int,
    num_layers: int,
    max_seq_len: int,
    batch_size: int = 1,
) -> int:
    """Compute KV cache size in bytes at FP16.

    Formula:
        2 (K and V) * num_kv_heads * head_dim * num_layers * max_seq_len * 2 bytes

    Args:
        num_kv_heads: Number of KV heads (GQA-aware — already reduced).
        head_dim: Dimension of each KV head.
        num_layers: Number of transformer layers.
        max_seq_len: Maximum sequence length in tokens.
        batch_size: Batch size (default 1).

    Returns:
        Size in bytes (integer).
    """
    return (
        2  # K + V
        * num_kv_heads
        * head_dim
        * num_layers
        * max_seq_len
        * 2  # fp16 bytes
        * batch_size
    )


def tq_compression_ratio(bits: float) -> float:
    """Compression ratio vs FP16 for TurboQuant at a given bit width.

    ratio = 16 / bits  (FP16 is 16 bits, TQ stores `bits` bits per coordinate)

    Args:
        bits: TurboQuant bit width (e.g., 2, 3, 4, or float like 3.5).

    Returns:
        Compression ratio (e.g., 5.333 at 3-bit, 4.0 at 4-bit, 8.0 at 2-bit).
    """
    return 16.0 / bits


# ---------------------------------------------------------------------------
# Model architecture registry
# ---------------------------------------------------------------------------

MODEL_ARCH_REGISTRY = {
    "phi-4": {"head_dim": 128, "kv_heads": 10, "layers": 40},
    "phi4": {"head_dim": 128, "kv_heads": 10, "layers": 40},
    "stelterlab/phi-4": {"head_dim": 128, "kv_heads": 10, "layers": 40},
    "qwen2.5-coder-14b": {"head_dim": 128, "kv_heads": 8, "layers": 48},
    "qwen2.5-coder-14b-instruct": {"head_dim": 128, "kv_heads": 8, "layers": 48},
    "deepseek-r1-distill-qwen-7b": {"head_dim": 128, "kv_heads": 4, "layers": 28},
    "deepseek-r1-distill": {"head_dim": 128, "kv_heads": 4, "layers": 28},
    "casperhansen/deepseek-r1-distill-qwen-7b-awq": {
        "head_dim": 128, "kv_heads": 4, "layers": 28,
    },
    "qwen2.5-coder-7b": {"head_dim": 128, "kv_heads": 4, "layers": 28},
    "qwen2.5-coder-7b-instruct": {"head_dim": 128, "kv_heads": 4, "layers": 28},
    "qwen2.5-7b": {"head_dim": 128, "kv_heads": 4, "layers": 28},
    "qwen2.5-7b-instruct": {"head_dim": 128, "kv_heads": 4, "layers": 28},
    "qwen2.5-3b": {"head_dim": 128, "kv_heads": 2, "layers": 36},
    "qwen2.5-3b-instruct": {"head_dim": 128, "kv_heads": 2, "layers": 36},
    "llama-3.2-3b": {"head_dim": 128, "kv_heads": 8, "layers": 28},
    "meta-llama/llama-3.2-3b": {"head_dim": 128, "kv_heads": 8, "layers": 28},
}

_FALLBACK_ARCH = {"head_dim": 128, "kv_heads": 4, "layers": 28}

CONTEXT_DEFAULTS = {
    "large": 16384,
    "medium": 8192,
    "small": 4096,
}


def _lookup_arch(model_name: str) -> dict:
    """Find architecture by fuzzy model name matching (longest key wins)."""
    name_lower = model_name.lower()
    best_match = None
    best_len = 0
    for key, arch in MODEL_ARCH_REGISTRY.items():
        if key.lower() in name_lower and len(key) > best_len:
            best_match = arch
            best_len = len(key)
    return best_match or _FALLBACK_ARCH


# ---------------------------------------------------------------------------
# FormationMemoryPlanner
# ---------------------------------------------------------------------------


class FormationMemoryPlanner:
    """Reads a formation YAML and projects KV cache VRAM with/without TurboQuant.

    Constructor:
        FormationMemoryPlanner(yaml_path)

    Attributes:
        formation_name: Name from the YAML.
        models: List of dicts with per-model architecture info.

    Methods:
        plan(bit_width=3.0) -> dict
        report(bit_width=3.0) -> str
    """

    def __init__(self, formation_yaml_path: str = ""):
        """Create planner, loading from YAML if a path is given.

        Args:
            formation_yaml_path: Path to the formation YAML file.
                                 If empty string, creates a stateless planner.
        """
        self.formation_name = ""
        self.models: list[dict] = []
        self._formation_data: Optional[dict] = None
        self._base_dir: Optional[Path] = None

        if formation_yaml_path:
            self._load_yaml(formation_yaml_path)

    def _load_yaml(self, formation_yaml_path: str):
        """Load and parse a formation YAML file."""
        path = Path(formation_yaml_path)
        if not path.is_absolute():
            abs_path = Path.cwd() / formation_yaml_path
            if abs_path.exists():
                path = abs_path

        self._base_dir = path.parent.parent.parent  # hekaton root

        with open(path) as f:
            self._formation_data = yaml.safe_load(f)

        self.formation_name = self._formation_data.get("name", path.stem)
        self.models = self._extract_models()

    def _extract_models(self) -> list[dict]:
        """Extract per-model architecture from loaded formation YAML."""
        if self._formation_data is None:
            return []

        personas = self._formation_data.get("personas", {})
        models = []
        for persona_name, persona_cfg in personas.items():
            if not isinstance(persona_cfg, dict):
                continue

            config_file = persona_cfg.get("config", "")
            persona_doc = self._resolve_persona_config(config_file) if config_file else None

            if persona_doc:
                model_name = persona_doc.get("model", {}).get("primary", persona_name)
                max_model_len = (
                    persona_doc.get("model", {}).get("max_model_len")
                    or persona_doc.get("vllm", {}).get("max_model_len")
                )
            else:
                model_name = persona_name
                max_model_len = None

            arch = _lookup_arch(model_name)

            if max_model_len:
                ctx_len = int(max_model_len)
            else:
                prompt_tier = persona_cfg.get("prompt_tier", "medium")
                ctx_len = CONTEXT_DEFAULTS.get(prompt_tier, 8192)

            models.append({
                "persona": persona_name,
                "model": model_name,
                "layers": arch["layers"],
                "kv_heads": arch["kv_heads"],
                "head_dim": arch["head_dim"],
                "ctx_len": ctx_len,
            })

        return models

    def _resolve_persona_config(self, config_path: str) -> Optional[dict]:
        """Load a persona YAML config."""
        if not config_path:
            return None
        candidates = []
        if self._base_dir:
            candidates.append(self._base_dir / config_path)
        candidates += [Path(config_path), Path.cwd() / config_path]
        for candidate in candidates:
            if candidate.exists():
                with open(candidate) as f:
                    return yaml.safe_load(f)
        return None

    def plan(self, bit_width: float = 3.0) -> dict:
        """Compute per-model and total VRAM breakdown with and without TurboQuant.

        Args:
            bit_width: Target TurboQuant bit width (default 3.0 = 5.33x compression).

        Returns:
            Dict with keys: formation_name, bit_width, compression_ratio,
            per_model (list), total_fp16_gb, total_tq_gb, total_saved_gb.
        """
        ratio = tq_compression_ratio(bit_width)
        per_model = []

        for m in self.models:
            bytes_fp16 = kv_cache_bytes_fp16(
                num_kv_heads=m["kv_heads"],
                head_dim=m["head_dim"],
                num_layers=m["layers"],
                max_seq_len=m["ctx_len"],
            )
            fp16_gb = bytes_fp16 / (1024**3)
            tq_gb = fp16_gb / ratio

            per_model.append({
                "persona": m["persona"],
                "model": m["model"],
                "layers": m["layers"],
                "kv_heads": m["kv_heads"],
                "head_dim": m["head_dim"],
                "max_seq_len": m["ctx_len"],
                "fp16_gb": round(fp16_gb, 4),
                "tq_gb": round(tq_gb, 4),
                "saved_gb": round(fp16_gb - tq_gb, 4),
                "compression_ratio": round(ratio, 4),
            })

        total_fp16 = sum(m["fp16_gb"] for m in per_model)
        total_tq = sum(m["tq_gb"] for m in per_model)

        return {
            "formation_name": self.formation_name,
            "bit_width": bit_width,
            "compression_ratio": round(ratio, 4),
            "per_model": per_model,
            "total_fp16_gb": round(total_fp16, 4),
            "total_tq_gb": round(total_tq, 4),
            "total_saved_gb": round(total_fp16 - total_tq, 4),
        }

    def report(self, bit_width: float = 3.0) -> str:
        """Human-readable VRAM breakdown report."""
        result = self.plan(bit_width=bit_width)
        lines = [
            f"Formation: {result['formation_name']}",
            f"TurboQuant bit_width: {result['bit_width']} "
            f"({result['compression_ratio']:.2f}x compression vs FP16)",
            "",
            f"{'Persona':<18} {'Model':<45} {'Ctx':<8} {'FP16 GB':>8} "
            f"{'TQ GB':>8} {'Saved GB':>10}",
            "-" * 100,
        ]
        for m in result["per_model"]:
            lines.append(
                f"{m['persona']:<18} {m['model']:<45} {m['max_seq_len']:<8} "
                f"{m['fp16_gb']:>8.4f} {m['tq_gb']:>8.4f} {m['saved_gb']:>10.4f}"
            )
        lines += [
            "-" * 100,
            f"{'TOTAL':<64} {result['total_fp16_gb']:>8.4f} "
            f"{result['total_tq_gb']:>8.4f} {result['total_saved_gb']:>10.4f}",
        ]
        return "\n".join(lines)
