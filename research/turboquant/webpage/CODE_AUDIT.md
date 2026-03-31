# TurboQuant Webpage Code Audit

**Date:** 2026-03-28
**Auditor:** Code Quality Engineer (V11)
**Scope:** Verify every numerical claim in `index.html` against the Python implementation

---

## Method

All numbers were computed by running the actual Python implementation:

```
research/turboquant/lloyd_max.LloydMaxCodebook
research/turboquant/core.TurboQuantMSE
research/turboquant/core.TurboQuantProd
research/turboquant/core.TurboQuantKVCache
research/turboquant/memory_accounting.FormationMemoryPlanner
```

Seed 42 was used throughout for reproducibility.

---

## Findings

### MISMATCH 1 — Compression ratio (multiple locations)

**Severity: High**

The page consistently claims `5.33x` compression at 3-bit. The actual implementation measures `5.22x`.

**Root cause:** The formula `R = 16/b` assumes keys store `b*d` bits per token (same as values). The actual `TurboQuantProd` key quantizer stores:

- MSE indices: `(b-1)*d = 2*128 = 256` bits per token
- QJL signs: `proj_dim = 128` bits per token
- Residual norm: `16` bits per token (one FP16 scalar)

Total key: `400` bits per token. Value (MSE only): `b*d = 3*128 = 384` bits per token.
Combined KV: `784` bits vs FP16 `4096` bits. Ratio: `4096/784 = 5.2245`.

**Locations that need fixing:**

| Line | Current | Correct |
|------|---------|---------|
| 1257 | `5.3×` (hero stat) | `5.2×` |
| 1647 | `5.33×` (theorem bounds table, 3-bit row) | `5.22×` |
| 2091 | `5.33×` (VRAM derivation text) | `5.22×` |
| 2146 | `8.8 / 5.33 = 1.65 GB` | `8.95 / 5.22 = 1.71 GB` (see Finding 2) |
| 2159 (JS `cr-bits-label`) | `3.0 bit — 5.33× compression` | `3.0 bit — 5.22× compression` |
| 2316 (code comment) | `compression_ratio: 5.33` | `5.22` |
| 2497 (code comment) | `compression_ratio: 5.33` | `5.22` |
| 3522 (JS `COMPRESSION_BARS data`) | `{ label: '3-bit', ratio: 5.33 }` | `ratio: 5.22` |
| 3703 (JS `COMPRESSION_BARS data`) | `ratio: 5.33` | `ratio: 5.22` |
| 5021 (JS slider label) | `5.33×` (default label) | `5.22×` |

Note: `FormationMemoryPlanner.plan()` also uses `5.3333` internally (the simplified formula). That is a separate issue in the planner code, not the webpage.

---

### MISMATCH 2 — Memory accounting (FP16 total, TQ total, freed)

**Severity: High**

The page uses `8.8 GB` as the FP16 baseline throughout. The implementation returns `8.95 GB`.

| Quantity | Page claims | Implementation | Locations in index.html |
|----------|------------|----------------|------------------------|
| FP16 total KV | 8.8 GB | **8.95 GB** | Lines 1470, 2050, 2145, 2295, 2316(code comment), 3390 (JS `kvGB`), 3571, 3605, 3802 |
| TQ total (3-bit) | 1.65 GB | **1.68 GB** | Lines 2050, 2146, 2316, 2347, 3390, 3571, 3811 |
| Freed | 7.15 GB | **7.27 GB** | Lines 2050, 2147, 2350, 3813 |
| VRAM total label | 86.8 / 96.0 GB | should be **87.0 / 96.0 GB** (60+8.95+18) | Line 2110 |
| "81% reduction" | 81% | 76.8% (7.27/8.95) or 81.1% (7.15/8.8) | Line 2147 |

**Secondary inconsistency at lines 1473-1476:**
The stat box shows `8.8 GB` and `~9.3%`. But `8.8/96 = 9.17%`, not 9.3%. The percentage `~9.3%` is only consistent with the actual value `8.95 GB` (`8.95/96 = 9.3%`). The GB and percentage are internally inconsistent.

Correct values from `FormationMemoryPlanner("config/formations/precision-swarm.yaml").plan(bit_width=3)`:

```
total_fp16_gb = 8.95 GB
total_tq_gb   = 1.68 GB
total_saved_gb = 7.27 GB
```

---

### MISMATCH 3 — Cosine similarity claims

**Severity: High**

The page claims cosine similarity `> 0.995` for all Hekaton models at 3-bit (hero stat `0.997`, per-model gauges `0.995–0.998`). Our implementation measures `mean = 0.9685` (range `0.817–1.0`) at `d=128, b=3` on 1000 random unit vectors.

```python
# Computed (seed 42, d=128, b=3, n=1000)
mean cosine sim = 0.9685
min  cosine sim = 0.8171
```

These numbers are not reproducible from the codebase. The formula `sim ≈ 1 - MSE/2` gives `0.9826` as an upper estimate (d=128, MSE=0.035), still below the claimed `0.997`.

The per-model values in `GAUGE_DATA` (JS lines 3665-3671) are hardcoded without any benchmark that produces them:

```javascript
{ model: 'Phi-4 14B',         sim: 0.997, bits: 3 }  // unverified
{ model: 'Qwen2.5-Coder-14B', sim: 0.998, bits: 3 }  // unverified
{ model: 'DeepSeek-R1-7B',    sim: 0.996, bits: 3 }  // unverified
{ model: 'Qwen2.5-Coder-7B',  sim: 0.997, bits: 3 }  // unverified
{ model: 'Qwen2.5-3B',        sim: 0.995, bits: 3 }  // unverified
```

**Locations that need fixing or caveat added:**

| Line | Current | Correct |
|------|---------|---------|
| 1261 | `0.997` (hero stat) | `0.969` (measured) or caveat added |
| 3665-3671 (JS `GAUGE_DATA`) | `0.995–0.998` | Measured values or remove per-model claim |
| 2345 (code comment) | `# Benchmark confirms cosine similarity > 0.995` | `> 0.96` or remove |

**Note:** If the intent is to measure cosine similarity of inner product estimates rather than vector reconstruction, that is a different (and higher) metric that should be defined explicitly.

---

### MISMATCH 4 — `memory_usage_bits()` return type (code example)

**Severity: Medium**

The code example comment at line 2316 claims:

```python
# → {'compression_ratio': 5.33, 'total_bits': '1.65GB', 'fp16_equivalent': '8.80GB'}
```

The actual method returns a plain integer:

```python
cache.memory_usage_bits()  # → 6422528  (integer, bits)
```

The dict interface described does not exist. The correct call to get a compression ratio is `cache.compression_ratio()`, which returns `5.22` (a float), not `5.33`.

**Lines to fix:** 2316, 2497

---

### MISMATCH 5 — Lloyd-Max LLOYD_DATA centroid scale in JS

**Severity: Low (visualization only)**

The JS visualization data `LLOYD_DATA` (lines 3097-3101) uses centroids scaled for `N(0, 1)` (standard normal):

```javascript
3: { centroids: [-0.865, -0.620, -0.380, -0.125, 0.125, 0.380, 0.620, 0.865], ... }
```

The actual implementation computes centroids for `N(0, 1/128)` (sigma = 1/sqrt(128) = 0.0884):

```
Actual 3-bit centroids: [-0.190, -0.118, -0.067, -0.022, 0.022, 0.067, 0.118, 0.190]
```

The `mse` values in `LLOYD_DATA` are correct (full-vector distortion is scale-invariant). The centroid positions only drive the Gaussian region visualization. The codebook regions will display with incorrect x-axis proportions, but this does not affect any computations or numerical claims on the page.

---

### MISMATCH 6 — 4-bit Lloyd-Max MSE display

**Severity: Low**

In `LLOYD_DATA` (line 3101):

```javascript
4: { ..., mse: 0.010, ... }
```

Implementation gives `full-vector MSE = 0.0095` at 4-bit, which rounds to `0.010` (correct to 2 decimal places) but displays as `0.010` where `0.009` or `0.0095` would be more accurate. Minor display rounding.

---

### PASS — Theorem bounds table

All four theorem bounds round correctly:

| Bit width | Page | Formula `√(3π)/2 / 4^b` | Match |
|-----------|------|--------------------------|-------|
| 1 | 0.384 | 0.3837 | Yes |
| 2 | 0.096 | 0.0959 | Yes |
| 3 | 0.024 | 0.0240 | Yes |
| 4 | 0.006 | 0.0060 | Yes |

---

### PASS — Inner product unbiasedness

Measured: `bias = -0.000840` (statistically consistent with zero), `MAE = 0.0275`. The page's claim of "unbiased inner products" is confirmed. The statement `σ ≈ 0.046` on the page (line 2260, 2270) is in the right ballpark given the MAE.

---

### PASS — KV cache formula example

The worked example (lines 1331-1333): `L=48, n_kv=8, d_head=128, T=16384, p=2` gives `3,221,225,472 bytes ≈ 3.0 GiB`. Verified: `48 * 2 * 8 * 128 * 16384 * 2 = 3,221,225,472 bytes = 3.0 GiB`. Correct.

---

### PASS — "Near-optimality" ratio 2.72

The ratio `√(3π)/2 ≈ 2.72` (lines 1924, 1932, 3485) is correct: `sqrt(3*pi)/2 = 2.7217`.

---

### INFORMATIONAL — Static HTML stat box placeholders

The HTML static values at lines 1747-1760 (`lm-mse=0.036, unif-mse=0.057, theory=0.029, improvement=37%`) are placeholders for the b=1 state. JavaScript overwrites them on page load with `LLOYD_DATA[1]` values (`lm-mse=0.364, unif-mse=0.446, theory=0.25, improvement=18%`). The stale HTML values are never visible to a user with JavaScript enabled.

---

## Summary Table

| Finding | Severity | Lines in index.html | Status |
|---------|----------|---------------------|--------|
| Compression ratio 5.33x should be 5.22x | High | 1257, 1647, 2091, 2146, 2159, 2316, 2497, 3522, 3703 | **MISMATCH** |
| FP16=8.8 GB should be 8.95 GB | High | 1470, 2050, 2145, 2295, 2316, 3390, 3571, 3605, 3802 | **MISMATCH** |
| TQ=1.65 GB should be 1.68 GB | High | 2050, 2146, 2316, 2347, 3390, 3571, 3811 | **MISMATCH** |
| Freed=7.15 GB should be 7.27 GB | High | 2050, 2147, 2350, 3813 | **MISMATCH** |
| 8.8 GB / ~9.3% internal inconsistency | High | 1470-1476 | **INCONSISTENT** |
| Cosine sim 0.997 not reproducible | High | 1261, 3665-3671, 2345 | **MISMATCH** |
| `memory_usage_bits()` returns int, not dict | Medium | 2316, 2497 | **MISMATCH** |
| LLOYD_DATA centroids wrong scale | Low | 3097-3101 | **MISMATCH** (visual only) |
| 4-bit MSE rounding (0.010 vs 0.0095) | Low | 3101 | **MINOR** |
| Theorem bounds table | — | 1645-1648 | PASS |
| Inner product unbiasedness | — | throughout | PASS |
| KV cache formula example | — | 1331-1333 | PASS |
| Near-optimality ratio 2.72 | — | 1924, 1932 | PASS |

---

## Recommended Fixes (Priority Order)

**1. Update all memory numbers from the planner:**
```python
from research.turboquant.memory_accounting import FormationMemoryPlanner
plan = FormationMemoryPlanner("config/formations/precision-swarm.yaml").plan(bit_width=3)
# total_fp16_gb = 8.95, total_tq_gb = 1.68, total_saved_gb = 7.27
```
Replace every occurrence of `8.8`, `1.65`, `7.15` with `8.95`, `1.68`, `7.27`.
Fix the percentage: `~9.3%` is correct but the GB value must be updated to `8.95` to match.

**2. Update compression ratio to 5.22x:**
The key formula stores `(b-1)*d + proj_dim + 16` bits, not `b*d`. Either update the page to 5.22x, or if the intent is to advertise the simplified upper bound, clearly label it as "approximate" or "up to".

**3. Fix or remove per-model cosine similarity gauges:**
Either run actual benchmarks to produce the per-model values, or replace the hardcoded `0.995-0.998` values with the measured `0.969` mean, or change the metric definition to something the implementation actually achieves.

**4. Fix `memory_usage_bits()` code example:**
```python
# Actual API:
cache.compression_ratio()        # → 5.22 (float)
cache.memory_usage_bits()        # → 6422528 (int, bits)
cache.memory_usage_gb()          # if this method exists, use it
```

**5. Fix LLOYD_DATA centroids to use correct sigma:**
```javascript
// Scale N(0,1) centroids by sigma = 1/sqrt(128) = 0.0884
const sigma = 1 / Math.sqrt(128);
const LLOYD_DATA = {
  3: { centroids: [-0.865,-0.620,-0.380,-0.125,0.125,0.380,0.620,0.865].map(c => c * sigma), ... }
}
```
