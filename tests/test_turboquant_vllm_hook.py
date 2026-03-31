"""
test_turboquant_vllm_hook.py — vLLM attention hook tests.

Validates TurboQuantAttentionWrapper, TurboQuantVLLMHook, and make_hook_from_env
from vllm_hook.py.

API (matching vllm_hook.py):
  TurboQuantAttentionWrapper(original_forward, kv_cache, model_name, layer_idx, enabled):
    - forward(query, key, value, **kwargs) → tensor
    - stats() → dict with total_calls, total_tokens, etc.
    - enabled: bool

  TurboQuantVLLMHook(model_name, bit_width, dim, enabled_layers, seed, proj_dim, force_enabled):
    - patch(attention_module, layer_idx) → bool
    - patch_all(attention_modules, start_idx) → int
    - unpatch(layer_idx) → bool
    - unpatch_all() → int
    - reset_caches()
    - stats() → dict
    - memory_usage_gb() → float
    - enable() / disable()
    - is_active() → bool

  make_hook_from_env(model_name, dim, default_bits, seed) → TurboQuantVLLMHook

Environment variables:
  HEKATON_TURBOQUANT_ENABLED: "1" enables globally
  HEKATON_TURBOQUANT_BITS: Override bit width
  HEKATON_TURBOQUANT_MODELS: Comma-separated model names to enable

Task #23 [30b.T.6]
"""

import logging
import pytest
import torch
import torch.nn as nn

hook_mod = pytest.importorskip(
    "research.turboquant.vllm_hook",
    reason="vllm_hook.py — import skipped until available",
)

TurboQuantAttentionWrapper = hook_mod.TurboQuantAttentionWrapper
TurboQuantVLLMHook = hook_mod.TurboQuantVLLMHook
make_hook_from_env = hook_mod.make_hook_from_env

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

D = 128    # Standard head_dim for all Formation D models
SEED = 42


# ---------------------------------------------------------------------------
# Mock attention module
# ---------------------------------------------------------------------------

class MockAttention(nn.Module):
    def __init__(self):
        super().__init__()

    def forward(self, query, key, value, **kwargs):
        return query + 0  # simple identity-like operation


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_attn():
    return MockAttention()


@pytest.fixture
def mock_attn_list():
    return [MockAttention() for _ in range(4)]


@pytest.fixture
def force_hook():
    return TurboQuantVLLMHook(
        model_name="sapper",
        bit_width=3,
        dim=D,
        seed=SEED,
        force_enabled=True,
    )


@pytest.fixture
def kv_cache():
    core = pytest.importorskip("research.turboquant.core")
    return core.TurboQuantKVCache(dim=D, bits=3, seed=SEED)


# ---------------------------------------------------------------------------
# 1. Inactive by default (no env var)
# ---------------------------------------------------------------------------

def test_hook_inactive_by_default(monkeypatch):
    monkeypatch.delenv("HEKATON_TURBOQUANT_ENABLED", raising=False)
    hook = TurboQuantVLLMHook(model_name="sapper", dim=D, seed=SEED)
    assert hook.is_active() is False


# ---------------------------------------------------------------------------
# 2. force_enabled bypasses env
# ---------------------------------------------------------------------------

def test_hook_force_enabled(monkeypatch):
    monkeypatch.delenv("HEKATON_TURBOQUANT_ENABLED", raising=False)
    hook = TurboQuantVLLMHook(model_name="sapper", dim=D, seed=SEED, force_enabled=True)
    assert hook.is_active() is True


# ---------------------------------------------------------------------------
# 3. HEKATON_TURBOQUANT_ENABLED=1 activates hook
# ---------------------------------------------------------------------------

def test_hook_env_enabled(monkeypatch):
    monkeypatch.setenv("HEKATON_TURBOQUANT_ENABLED", "1")
    monkeypatch.delenv("HEKATON_TURBOQUANT_MODELS", raising=False)
    hook = TurboQuantVLLMHook(model_name="sapper", dim=D, seed=SEED)
    assert hook.is_active() is True


# ---------------------------------------------------------------------------
# 4. HEKATON_TURBOQUANT_BITS overrides bit_width
# ---------------------------------------------------------------------------

def test_hook_env_bits_override(monkeypatch):
    monkeypatch.setenv("HEKATON_TURBOQUANT_BITS", "4")
    hook = TurboQuantVLLMHook(model_name="sapper", bit_width=3, dim=D, seed=SEED)
    assert hook.bit_width == 4


# ---------------------------------------------------------------------------
# 5. HEKATON_TURBOQUANT_MODELS filters which models are active
# ---------------------------------------------------------------------------

def test_hook_env_models_filter(monkeypatch):
    monkeypatch.setenv("HEKATON_TURBOQUANT_ENABLED", "1")
    monkeypatch.setenv("HEKATON_TURBOQUANT_MODELS", "sapper,auditor")

    hook_sapper = TurboQuantVLLMHook(model_name="sapper", dim=D, seed=SEED)
    hook_researcher = TurboQuantVLLMHook(model_name="researcher", dim=D, seed=SEED)

    assert hook_sapper.is_active() is True
    assert hook_researcher.is_active() is False


# ---------------------------------------------------------------------------
# 6. Patching replaces the attention module's forward method
# ---------------------------------------------------------------------------

def test_patch_mock_attention(force_hook, mock_attn):
    original_forward = mock_attn.forward
    force_hook.patch(mock_attn, layer_idx=0)
    assert mock_attn.forward is not original_forward


# ---------------------------------------------------------------------------
# 7. Unpatch restores original forward
# ---------------------------------------------------------------------------

def test_patch_restores_on_unpatch(force_hook, mock_attn):
    # Capture the underlying function — bound method identity changes on each access
    original_func = mock_attn.forward.__func__
    force_hook.patch(mock_attn, layer_idx=0)
    # After patching the forward is replaced; after unpatch it should be the original method
    force_hook.unpatch(0)
    assert mock_attn.forward.__func__ is original_func


# ---------------------------------------------------------------------------
# 8. patch_all returns enabled layer count
# ---------------------------------------------------------------------------

def test_patch_all_layers(force_hook, mock_attn_list):
    enabled_count = force_hook.patch_all(mock_attn_list, start_idx=0)
    # force_enabled=True and enabled_layers=None means all 4 are enabled
    assert enabled_count == 4


# ---------------------------------------------------------------------------
# 9. unpatch_all restores all modules
# ---------------------------------------------------------------------------

def test_unpatch_all(force_hook, mock_attn_list):
    # Capture the underlying functions before patching
    original_funcs = [m.forward.__func__ for m in mock_attn_list]
    force_hook.patch_all(mock_attn_list, start_idx=0)
    unpatched_count = force_hook.unpatch_all()

    assert unpatched_count == 4
    for module, orig_func in zip(mock_attn_list, original_funcs):
        assert module.forward.__func__ is orig_func


# ---------------------------------------------------------------------------
# 10. Wrapper pass-through when disabled
# ---------------------------------------------------------------------------

def test_wrapper_passthrough_when_disabled(kv_cache):
    attn = MockAttention()
    original_forward = attn.forward

    wrapper = TurboQuantAttentionWrapper(
        original_forward=original_forward,
        kv_cache=kv_cache,
        model_name="test",
        layer_idx=0,
        enabled=False,
    )

    torch.manual_seed(10)
    q = torch.randn(1, 4, D)
    k = torch.randn(1, 4, D)
    v = torch.randn(1, 4, D)

    expected = original_forward(q, k, v)
    result = wrapper(q, k, v)
    assert torch.allclose(result, expected)


# ---------------------------------------------------------------------------
# 11. Wrapper compresses when enabled
# ---------------------------------------------------------------------------

def test_wrapper_compresses_when_enabled(kv_cache):
    attn = MockAttention()
    wrapper = TurboQuantAttentionWrapper(
        original_forward=attn.forward,
        kv_cache=kv_cache,
        model_name="test",
        layer_idx=0,
        enabled=True,
    )

    torch.manual_seed(11)
    q = torch.randn(1, 4, D)
    k = torch.randn(1, 4, D)
    v = torch.randn(1, 4, D)

    result = wrapper(q, k, v)
    assert result is not None
    assert result.shape == q.shape


# ---------------------------------------------------------------------------
# 12. Wrapper stats tracks total_calls
# ---------------------------------------------------------------------------

def test_wrapper_stats(kv_cache):
    attn = MockAttention()
    wrapper = TurboQuantAttentionWrapper(
        original_forward=attn.forward,
        kv_cache=kv_cache,
        model_name="sapper",
        layer_idx=2,
        enabled=True,
    )

    torch.manual_seed(12)
    q = torch.randn(1, 4, D)
    k = torch.randn(1, 4, D)
    v = torch.randn(1, 4, D)

    wrapper(q, k, v)
    wrapper(q, k, v)
    wrapper(q, k, v)

    s = wrapper.stats()
    assert s["total_calls"] == 3
    assert s["layer"] == 2
    assert s["model"] == "sapper"


# ---------------------------------------------------------------------------
# 13. Double-patching same layer logs warning and returns True
# ---------------------------------------------------------------------------

def test_double_patch_warns(force_hook, mock_attn, caplog):
    force_hook.patch(mock_attn, layer_idx=0)

    with caplog.at_level(logging.WARNING, logger="research.turboquant.vllm_hook"):
        result = force_hook.patch(mock_attn, layer_idx=0)

    assert result is True
    assert any("already patched" in r.message.lower() for r in caplog.records)


# ---------------------------------------------------------------------------
# 14. Unpatch on non-patched layer returns False
# ---------------------------------------------------------------------------

def test_unpatch_nonexistent_returns_false(force_hook):
    result = force_hook.unpatch(99)
    assert result is False


# ---------------------------------------------------------------------------
# 15. reset_caches resets seq_len to 0
# ---------------------------------------------------------------------------

def test_reset_caches(force_hook, mock_attn):
    force_hook.patch(mock_attn, layer_idx=0)

    torch.manual_seed(15)
    q = torch.randn(1, 4, D)
    k = torch.randn(1, 4, D)
    v = torch.randn(1, 4, D)
    mock_attn.forward(q, k, v)

    # Access the wrapper's kv_cache to confirm it may have been used
    _, _, wrapper = force_hook._patched[0]

    force_hook.reset_caches()
    assert wrapper.kv_cache.seq_len == 0


# ---------------------------------------------------------------------------
# 16. stats() reports correct patched_layers count
# ---------------------------------------------------------------------------

def test_hook_stats_aggregate(force_hook):
    modules = [MockAttention() for _ in range(3)]
    force_hook.patch_all(modules, start_idx=0)

    s = force_hook.stats()
    assert s["patched_layers"] == 3
    assert s["model"] == "sapper"
    assert s["active"] is True


# ---------------------------------------------------------------------------
# 17. enable/disable toggle
# ---------------------------------------------------------------------------

def test_enable_disable_toggle():
    hook = TurboQuantVLLMHook(
        model_name="sapper",
        dim=D,
        seed=SEED,
        force_enabled=True,
    )
    assert hook.is_active() is True

    hook.disable()
    assert hook.is_active() is False

    hook.enable()
    assert hook.is_active() is True


# ---------------------------------------------------------------------------
# 18. make_hook_from_env returns a TurboQuantVLLMHook with correct defaults
# ---------------------------------------------------------------------------

def test_make_hook_from_env(monkeypatch):
    monkeypatch.delenv("HEKATON_TURBOQUANT_ENABLED", raising=False)
    monkeypatch.delenv("HEKATON_TURBOQUANT_BITS", raising=False)
    monkeypatch.delenv("HEKATON_TURBOQUANT_MODELS", raising=False)

    hook = make_hook_from_env(model_name="architect", dim=D, default_bits=3.0, seed=SEED)

    assert isinstance(hook, TurboQuantVLLMHook)
    assert hook.model_name == "architect"
    assert hook.dim == D
    assert hook.bit_width == 3.0
    assert hook.seed == SEED


# ---------------------------------------------------------------------------
# 19. enabled_layers restricts which layers get TQ enabled
# ---------------------------------------------------------------------------

def test_layer_selective_enable():
    hook = TurboQuantVLLMHook(
        model_name="sapper",
        dim=D,
        seed=SEED,
        enabled_layers={0, 2},
        force_enabled=True,
    )

    modules = [MockAttention() for _ in range(3)]
    hook.patch_all(modules, start_idx=0)

    s = hook.stats()
    enabled = set(s["enabled_layers"])
    assert 0 in enabled
    assert 2 in enabled
    assert 1 not in enabled


# ---------------------------------------------------------------------------
# 20. memory_usage_gb returns non-negative float
# ---------------------------------------------------------------------------

def test_memory_usage_gb(force_hook):
    modules = [MockAttention() for _ in range(2)]
    force_hook.patch_all(modules, start_idx=0)

    torch.manual_seed(20)
    q = torch.randn(1, 8, D)
    k = torch.randn(1, 8, D)
    v = torch.randn(1, 8, D)

    for mod in modules:
        mod.forward(q, k, v)

    mem_gb = force_hook.memory_usage_gb()
    assert isinstance(mem_gb, float)
    assert mem_gb >= 0.0
