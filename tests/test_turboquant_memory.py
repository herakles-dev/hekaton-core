"""
test_turboquant_memory.py — Memory accounting tests for FormationMemoryPlanner.

Validates:
1. FP16 KV calc: Qwen2.5-14B (48 layers, 8 KV heads, 128 head_dim, 16K ctx) ≈ 3.0GB
2. FP16 KV calc: Phi-4 14B (40 layers, 10 KV heads, 128 head_dim, 16K ctx) ≈ 3.2GB
3. FP16 KV calc: Qwen2.5-3B (36 layers, 2 KV heads, 128 head_dim, 4K ctx) ≈ 0.14GB
4. TQ 3-bit projection = FP16 / 5.33 (within 5%)
5. Formation-wide total matches spec: ~8.93GB FP16, ~1.7GB TQ
6. YAML parsing reads config/formations/precision-swarm.yaml correctly
7. GQA head counts handled (different num_kv_heads per model)

API (memory_accounting.py):
  Module-level:
    kv_cache_bytes_fp16(num_kv_heads, head_dim, num_layers, max_seq_len) → int
    tq_compression_ratio(bits) → float  (= 16/bits)
  FormationMemoryPlanner(yaml_path: str = ''):
    .formation_name: str
    .models: list[dict]   — keys: persona, model, layers, kv_heads, head_dim, ctx_len
    .plan(bit_width=3.0) → dict{formation_name, bit_width, compression_ratio,
                                 per_model, total_fp16_gb, total_tq_gb, total_saved_gb}

Task #21 [30b.T.4]
"""

import os
import pytest

memory_mod = pytest.importorskip(
    "research.turboquant.memory_accounting",
    reason="memory_accounting.py not yet implemented",
)

FormationMemoryPlanner = memory_mod.FormationMemoryPlanner
kv_cache_bytes_fp16 = memory_mod.kv_cache_bytes_fp16
tq_compression_ratio = memory_mod.tq_compression_ratio

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

HEKATON_ROOT = os.environ.get("HEKATON_ROOT", str(Path(__file__).parent.parent))
PRECISION_SWARM_YAML = os.path.join(HEKATON_ROOT, "config/formations/precision-swarm.yaml")

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def planner():
    """FormationMemoryPlanner loaded from precision-swarm.yaml."""
    assert os.path.exists(PRECISION_SWARM_YAML), (
        f"precision-swarm.yaml not found at {PRECISION_SWARM_YAML}"
    )
    return FormationMemoryPlanner(PRECISION_SWARM_YAML)


@pytest.fixture(scope="module")
def plan_3bit(planner):
    """Pre-computed plan at 3-bit."""
    return planner.plan(bit_width=3.0)


# ---------------------------------------------------------------------------
# 1. FP16 KV calc — Qwen2.5-14B (sapper)
# ---------------------------------------------------------------------------

class TestFP16KVQwen14B:
    """Qwen2.5-Coder-14B: 48 layers, 8 KV heads, 128 head_dim, 16K ctx → ~3.0GB."""

    LAYERS = 48
    KV_HEADS = 8
    HEAD_DIM = 128
    CTX_LEN = 16384  # 16K

    def test_fp16_kv_abs_value(self):
        """kv_cache_bytes_fp16 for Qwen2.5-14B is approximately 3.0GB (within 10%)."""
        bytes_val = kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN)
        gb = bytes_val / (1024**3)
        assert abs(gb - 3.0) < 0.3, f"Expected ~3.0GB, got {gb:.3f}GB"

    def test_fp16_kv_formula_correct(self):
        """Result matches manual formula: 2 * kv_heads * dim * layers * ctx * 2 bytes."""
        expected = 2 * self.KV_HEADS * self.HEAD_DIM * self.LAYERS * self.CTX_LEN * 2
        actual = kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN)
        assert actual == expected, f"Expected {expected}, got {actual}"

    def test_fp16_kv_positive(self):
        """FP16 KV size is strictly positive."""
        assert kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN) > 0


# ---------------------------------------------------------------------------
# 2. FP16 KV calc — Phi-4 14B (architect)
# ---------------------------------------------------------------------------

class TestFP16KVPhi4:
    """Phi-4 14B: 40 layers, 10 KV heads (GQA), 128 head_dim, 16K ctx → ~3.2GB."""

    LAYERS = 40
    KV_HEADS = 10
    HEAD_DIM = 128
    CTX_LEN = 16384

    def test_fp16_kv_abs_value(self):
        """kv_cache_bytes_fp16 for Phi-4 14B is approximately 3.2GB (within 10%)."""
        gb = kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN) / (1024**3)
        assert abs(gb - 3.2) < 0.32, f"Expected ~3.2GB, got {gb:.3f}GB"

    def test_phi4_larger_than_qwen3b(self):
        """Phi-4 KV > Qwen2.5-3B KV (sanity: more layers and heads)."""
        phi4 = kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN)
        qwen3b = kv_cache_bytes_fp16(2, 128, 36, 4096)
        assert phi4 > qwen3b, "Phi-4 KV should be > Qwen2.5-3B KV"


# ---------------------------------------------------------------------------
# 3. FP16 KV calc — Qwen2.5-3B
# ---------------------------------------------------------------------------

class TestFP16KVQwen3B:
    """Qwen2.5-3B: 36 layers, 2 KV heads, 128 head_dim, 4K ctx → ~0.14GB."""

    LAYERS = 36
    KV_HEADS = 2
    HEAD_DIM = 128
    CTX_LEN = 4096

    def test_fp16_kv_abs_value(self):
        """kv_cache_bytes_fp16 for Qwen2.5-3B is approximately 0.14GB (within 30%)."""
        gb = kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN) / (1024**3)
        assert abs(gb - 0.14) < 0.05, f"Expected ~0.14GB, got {gb:.4f}GB"

    def test_formula_matches_manual(self):
        """Result matches manual formula."""
        expected = 2 * self.KV_HEADS * self.HEAD_DIM * self.LAYERS * self.CTX_LEN * 2
        actual = kv_cache_bytes_fp16(self.KV_HEADS, self.HEAD_DIM, self.LAYERS, self.CTX_LEN)
        assert actual == expected


# ---------------------------------------------------------------------------
# 4. TQ 3-bit projection = FP16 / 5.33
# ---------------------------------------------------------------------------

class TestTQProjection:
    """tq_compression_ratio(3) = 16/3 ≈ 5.33; TQ size = FP16 / ratio."""

    def test_compression_ratio_3bit(self):
        """tq_compression_ratio(3) = 16/3 ≈ 5.333."""
        ratio = tq_compression_ratio(3)
        assert abs(ratio - 16.0 / 3.0) < 1e-9, (
            f"tq_compression_ratio(3) = {ratio:.6f}, expected {16/3:.6f}"
        )

    def test_compression_ratio_4bit(self):
        """tq_compression_ratio(4) = 16/4 = 4.0."""
        assert abs(tq_compression_ratio(4) - 4.0) < 1e-9

    def test_compression_ratio_2bit(self):
        """tq_compression_ratio(2) = 16/2 = 8.0."""
        assert abs(tq_compression_ratio(2) - 8.0) < 1e-9

    @pytest.mark.parametrize("layers,kv_heads,head_dim,ctx_len", [
        (48, 8, 128, 16384),   # Qwen2.5-14B
        (40, 10, 128, 16384),  # Phi-4 14B
        (36, 2, 128, 4096),    # Qwen2.5-3B
    ])
    def test_tq_projection_within_5pct(self, layers, kv_heads, head_dim, ctx_len):
        """TQ 3-bit bytes = FP16_bytes / (16/3) within 5%."""
        fp16_bytes = kv_cache_bytes_fp16(kv_heads, head_dim, layers, ctx_len)
        ratio = tq_compression_ratio(3)
        tq_gb = (fp16_bytes / ratio) / (1024**3)
        fp16_gb = fp16_bytes / (1024**3)
        expected_tq = fp16_gb / 5.33
        rel_diff = abs(tq_gb - expected_tq) / expected_tq
        assert rel_diff < 0.05, (
            f"TQ 3-bit {tq_gb:.4f}GB deviates {rel_diff:.1%} from FP16/5.33"
        )

    def test_compression_monotone_with_bits(self):
        """tq_compression_ratio increases (more compression) at lower bits."""
        ratio_2 = tq_compression_ratio(2)
        ratio_3 = tq_compression_ratio(3)
        ratio_4 = tq_compression_ratio(4)
        assert ratio_2 > ratio_3 > ratio_4, (
            f"Ratios not monotone: {ratio_2:.2f} > {ratio_3:.2f} > {ratio_4:.2f}"
        )


# ---------------------------------------------------------------------------
# 5. Formation-wide total
# ---------------------------------------------------------------------------

class TestFormationTotals:
    """Formation D total: total_fp16_gb ≈ 8.93, total_tq_gb ≈ 1.7."""

    def test_formation_fp16_total_within_10pct_of_spec(self, plan_3bit):
        """total_fp16_gb ≈ 8.93GB (within 10%)."""
        total_gb = plan_3bit["total_fp16_gb"]
        spec_total = 8.93
        assert abs(total_gb - spec_total) / spec_total < 0.10, (
            f"Formation D FP16 total {total_gb:.3f}GB deviates > 10% from spec {spec_total}GB"
        )

    def test_formation_tq_total_within_10pct_of_spec(self, plan_3bit):
        """total_tq_gb ≈ 1.7GB (within 10%)."""
        total_gb = plan_3bit["total_tq_gb"]
        spec_total = 1.7
        assert abs(total_gb - spec_total) / spec_total < 0.10, (
            f"Formation D TQ 3-bit total {total_gb:.3f}GB deviates > 10% from spec {spec_total}GB"
        )

    def test_tq_less_than_fp16(self, plan_3bit):
        """total_tq_gb < total_fp16_gb."""
        assert plan_3bit["total_tq_gb"] < plan_3bit["total_fp16_gb"]

    def test_total_saved_is_difference(self, plan_3bit):
        """total_saved_gb = total_fp16_gb - total_tq_gb."""
        expected = plan_3bit["total_fp16_gb"] - plan_3bit["total_tq_gb"]
        actual = plan_3bit["total_saved_gb"]
        assert abs(actual - expected) < 0.001

    def test_vram_savings_approximately_7gb(self, plan_3bit):
        """VRAM savings ≈ 7.2GB (within 15%)."""
        savings = plan_3bit["total_saved_gb"]
        spec_savings = 7.2
        assert abs(savings - spec_savings) / spec_savings < 0.15, (
            f"Savings {savings:.2f}GB deviates > 15% from spec {spec_savings}GB"
        )


# ---------------------------------------------------------------------------
# 6. YAML parsing
# ---------------------------------------------------------------------------

class TestYAMLParsing:
    """FormationMemoryPlanner(yaml_path) reads precision-swarm.yaml correctly."""

    def test_yaml_file_exists(self):
        """precision-swarm.yaml exists."""
        assert os.path.exists(PRECISION_SWARM_YAML)

    def test_from_yaml_does_not_raise(self):
        """FormationMemoryPlanner(path) constructs without error."""
        p = FormationMemoryPlanner(PRECISION_SWARM_YAML)
        assert p is not None

    def test_formation_name_is_precision_swarm(self, planner):
        """Parsed formation name is 'precision-swarm'."""
        assert planner.formation_name == "precision-swarm", (
            f"Expected 'precision-swarm', got '{planner.formation_name}'"
        )

    def test_yaml_extracts_10_models(self, planner):
        """Formation D has 10 agent personas in .models list."""
        assert len(planner.models) == 10, (
            f"Expected 10 models, got {len(planner.models)}"
        )

    def test_yaml_models_have_required_fields(self, planner):
        """Each model dict has persona, layers, kv_heads, head_dim, ctx_len."""
        required_fields = {"persona", "layers", "kv_heads", "head_dim", "ctx_len"}
        for model in planner.models:
            missing = required_fields - set(model.keys())
            assert not missing, (
                f"Model {model.get('persona', '?')} missing fields: {missing}"
            )

    def test_plan_has_required_keys(self, plan_3bit):
        """plan() result contains all required keys."""
        required = {
            "formation_name", "bit_width", "compression_ratio",
            "per_model", "total_fp16_gb", "total_tq_gb", "total_saved_gb",
        }
        assert required.issubset(set(plan_3bit.keys()))


# ---------------------------------------------------------------------------
# 7. GQA head counts
# ---------------------------------------------------------------------------

class TestGQAHeadCounts:
    """Different num_kv_heads (GQA) compute proportionally correct KV sizes."""

    @pytest.mark.parametrize("num_kv_heads,expected_ratio", [
        (2, 1.0),    # baseline
        (4, 2.0),    # 2x KV heads
        (8, 4.0),    # 4x KV heads
        (10, 5.0),   # 5x KV heads (Phi-4)
    ])
    def test_kv_scales_linearly_with_heads(self, num_kv_heads, expected_ratio):
        """KV cache scales linearly with num_kv_heads."""
        base = kv_cache_bytes_fp16(2, 128, 36, 4096)   # 2 KV heads
        scaled = kv_cache_bytes_fp16(num_kv_heads, 128, 36, 4096)
        actual_ratio = scaled / base
        assert actual_ratio == pytest.approx(expected_ratio, rel=1e-6), (
            f"num_kv_heads={num_kv_heads}: ratio {actual_ratio:.2f} != {expected_ratio}"
        )

    def test_gqa_kv_smaller_than_mha(self):
        """4 KV heads (GQA) uses less memory than 32 KV heads (full MHA)."""
        mha = kv_cache_bytes_fp16(32, 128, 28, 8192)
        gqa = kv_cache_bytes_fp16(4, 128, 28, 8192)
        assert gqa < mha

    def test_all_formation_d_kv_heads_produce_positive_size(self):
        """KV head counts from all Formation D models compute non-zero sizes."""
        for kv_heads in [10, 8, 4, 4, 4, 4, 2, 2, 2, 2]:  # from spec
            assert kv_cache_bytes_fp16(kv_heads, 128, 36, 4096) > 0

    def test_plan_per_model_varied_kv_heads(self, plan_3bit):
        """Formation D plan has at least 2 distinct kv_heads values (GQA variety)."""
        kv_heads_set = {m["kv_heads"] for m in plan_3bit["per_model"]}
        assert len(kv_heads_set) >= 2, (
            f"Expected multiple distinct kv_heads in Formation D, got: {kv_heads_set}"
        )

    def test_plan_all_models_fp16_positive(self, plan_3bit):
        """All models in the plan have positive FP16 KV cache GB."""
        for model in plan_3bit["per_model"]:
            assert model["fp16_gb"] > 0.0, (
                f"Model {model['persona']} has fp16_gb={model['fp16_gb']}"
            )
