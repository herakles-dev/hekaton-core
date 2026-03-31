# TurboQuant Webpage — Paper Audit Report

**Audit date**: 2026-03-28
**Paper**: arXiv:2504.19874v1 — "TurboQuant: Online Vector Quantization with Near-optimal Distortion Rate"
**Authors**: Zandieh (Google Research), Daliri (NYU), Hadian (Google DeepMind), Mirrokni (Google Research)
**Venue**: ICLR 2026
**Community code cross-referenced**: github.com/0xSero/turboquant (vLLM integration)
**Auditor**: General-purpose research agent

---

## Summary

16 claims confirmed correct. 10 discrepancies found, ranging from critical formula errors to minor rounding issues. The most important problem is an internal inconsistency: the webpage's rendered MSE formula and the table "Theorem Bound" column use different mathematical expressions, producing values that are inconsistent with each other by a factor of sqrt(pi) ≈ 1.77.

---

## Confirmed Correct Claims

1. **Beta distribution PDF** — the formula `f_X(x) = Γ(d/2)/(√π·Γ((d-1)/2)) · (1-x²)^((d-3)/2)` exactly matches the paper's Lemma 1.

2. **MSE bound formula** — the KaTeX render `D_mse ≤ √3·π/2 · 1/4^b` uses the correct LaTeX `\frac{\sqrt{3}\pi}{2}` which is `sqrt(3)*pi/2 = 2.7207/4^b`, matching the paper's Theorem 1.

3. **Near-optimal factor "approximately 2.7"** — confirmed. The paper writes `≈2.7` and the exact value is `sqrt(3)*pi/2 ≈ 2.7207`. The page correctly states 2.7× from optimal.

4. **Information-theoretic lower bound** — Theorem 3 says `D_mse(Q) >= 1/4^b` for TOTAL MSE. The page renders `1/4^b ≤ D_mse(Q) ≤ 2.7/4^b` which is correct.

5. **Inner product estimator form** — `⟨y, x̃⟩ = ⟨y, x̂_mse⟩ + ‖r‖ · √(π/2)/m · ⟨Sy, sign(Sr)⟩` is correct when m=d (see Discrepancy 8 for the m=d nuance).

6. **Unbiasedness** — `E[⟨y, x̃⟩] = ⟨y, x⟩` confirmed by paper Theorem 2 (first bullet) and Lemma 4.

7. **QJL inverse formula** — paper Definition 1: `Q_qjl^{-1}(z) = √(π/2)/d · S^⊤ · z`. The page uses `√(π/2)/m` with m as the projection dimension. Algebraically equivalent to the paper's form when m=d.

8. **S matrix entries** — paper says `S_{i,j} ~ N(0,1)`, not normalised by `1/√m`. Page correctly uses raw N(0,1) entries.

9. **Stored data: (idx, qjl, ‖r‖)** — Algorithm 2 outputs `(idx, qjl, ‖r‖_2)`. Page says "store only the sign" (qjl) plus index and residual norm. Correct.

10. **Bit allocation: (b-1) bits for MSE + 1 bit QJL** — confirmed. Algorithm 2 instantiates TurboQuant_mse with bit-width `b-1`, then applies 1-bit QJL. The page's `B_key = (b-1)·d + 1·d + 16 = b·d + 16` correctly represents this.

11. **Needle-in-a-haystack score 0.997** — Figure 4 of the paper shows TurboQuant = 0.997 and Full-Precision = 0.997. Hero stat 0.997 is confirmed.

12. **TurboQuant 3.5-bit matches full cache quality** — Table 1 shows TurboQuant (3.5) avg = 50.06 vs Full Cache avg = 50.06 on LongBench Llama-3.1-8B. Confirmed exact match.

13. **TurboQuant 2.5-bit = marginal degradation** — Table 1: TurboQuant (2.5) avg = 49.44 vs 50.06 full cache, delta = -0.62. "Marginal" is accurate. Paper abstract says "marginal quality degradation with 2.5 bits per channel".

14. **Variance bound formula** — `Var[⟨y,x̃⟩] ≤ √3·π²·‖y‖²/d · 1/4^b` matches Theorem 2 of the paper (D_prod bound, which equals the variance for the unbiased estimator).

15. **Bivariate normal identity** — `E[Z₁·sign(Z₂)] = σ₁·√(2/π)·ρ` is correct (classical result). The page's derivation uses this correctly in qjl-step3.

16. **LongBench models** — paper uses Llama-3.1-8B-Instruct and Ministral-7B-Instruct. The page's KV cache example uses Qwen2.5-Coder-14B as a worked example for memory calculation (not for LongBench results), which is appropriate as a Hekaton-specific context.

---

## Discrepancies

### CRITICAL: Table "Theorem Bound" Values Are Wrong

**Page location**: Section 03 "Snapping to Optimal Points", table with columns Bit Width / Theorem Bound / Compression Ratio / Typical Use.

**What the page shows**:

| Bit Width | Theorem Bound |
|-----------|--------------|
| 1-bit | 0.384 |
| 2-bit | 0.096 |
| 3-bit | 0.024 |
| 4-bit | 0.006 |

**What the correct Theorem 1 bound is** (`D_mse ≤ √3·π/2 · 1/4^b = 2.7207/4^b`):

| Bit Width | Correct Bound |
|-----------|--------------|
| 1-bit | 0.680 |
| 2-bit | 0.170 |
| 3-bit | 0.043 |
| 4-bit | 0.011 |

**What the table values actually are**: The table values match `√(3π)/2 / 4^b = 1.5350/4^b` exactly, not the paper's formula `√3·π/2 / 4^b = 2.7207/4^b`. The difference is a factor of √π ≈ 1.772.

**Root cause**: The table header uses the tooltip `"Theorem 1 upper bound: √(3π)/2 · 1/4^b"` which contains ambiguous notation. `√(3π)` could mean `√3·π` (= 2.72, the paper's formula) or `√(3π)` (= 1.535). The table values were computed using the latter interpretation.

**What the table values actually represent**: The values 0.384, 0.096, 0.024, 0.006 closely approximate the actual empirical D_mse of TurboQuant (the paper's Theorem 1 "fine-grained" values: 0.36, 0.117, 0.03, 0.009). They represent actual quantizer performance, not the theoretical bound.

**Required fix**: Either:
- Rename the column to "Typical D_mse" or "Actual Performance" and keep the values (which reflect real TQ performance), OR
- Keep the column name "Theorem Bound" and change the values to 0.680, 0.170, 0.043, 0.011

**Paper section**: Theorem 1, page result section (Table after the theorem statement shows numerical approximations D_mse ≈ 0.36, 0.117, 0.03, 0.009 for b=1,2,3,4).

---

### CRITICAL: Proof Sketch Text Uses Wrong Formula Variant

**Page location**: Section 05 "Near-Optimal by Mathematics", Theorem 1 Proof Sketch text.

**What the page says**:
> "The per-coordinate MSE bound for Lloyd-Max quantization of N(0,σ²) at b bits is `√(3π)/2 · σ²/4^b`."

**What it should say**:
> "The per-coordinate MSE bound... is `√3·π/2 · σ²/4^b`."

**Issue**: The proof sketch text uses `√(3π)/2` (= 1.535) but the KaTeX formula rendered immediately above it correctly shows `√3·π/2` (= 2.72). This creates an internal inconsistency: the formula says one thing, the proof text below it says another.

The paper's Theorem 1 proof uses `\frac{\sqrt{3}\pi}{2}` throughout. The `√(3π)/2` form does not appear in the paper.

**Paper section**: Theorem 1 proof, Section 3.1.

---

### MODERATE: "40% Less Error" Claim Is Slightly Overstated

**Page location**: Section 03, text: "This gives 40% less error than uniform quantization at 3-bit".

**What the page's own data says**: LLOYD_DATA at 3 bits: mse=0.035, uniformMse=0.055. Reduction = (0.055-0.035)/0.055 = **36.4%**, not 40%.

**Paper says**: The paper does not compare Lloyd-Max vs uniform quantization with a percentage reduction claim. This comparison is a page-original illustration.

**Required fix**: Change "40% less error" to "36% less error" (or "over 35% less error") to match the LLOYD_DATA in the page itself.

---

### MODERATE: Compression Ratio "5.33×" Is a Simplified Approximation

**Page location**: Section 03 table (5.33× at 3-bit), Section 06 VRAM savings ("8.8 / 5.33 = 1.65 GB"), and the compression ratio explorer.

**What "5.33×" means**: This is `16/b = 16/3 ≈ 5.33`, obtained by ignoring the `+16` term for the stored residual norm.

**More accurate calculation**: At d=128, b=3:
- Keys: b·d + 16 = 400 bits
- Values: b·d = 384 bits
- Total TQ: 784 bits, FP16: 4096 bits
- Ratio: 4096/784 ≈ **5.22×**

**What the paper says**:
- Abstract/intro: "compressing the KV cache by a factor exceeding 5×"
- LongBench section: "at least a factor of 4.5×"
- The adversarial audit (0xSero repo) explicitly flags this: "~4.6x at 4k tokens, ~5x at 32k+" because the norm storage matters at shorter contexts.

**Assessment**: 5.33× is the theoretical ideal (long sequence, large d). In practice the ratio is 4.5–5.22× depending on context length and head dimension. The page's own formula `R = 32d / ((2b+1)d + 16)` gives 4.49× at d=128, inconsistent with the 5.33× headline.

**Required fix**: Clarify that 5.33× is an upper bound / large-context approximation. State "approximately 5×" or use the more precise formula. Update VRAM savings text to reflect ~5.2× or use "exceeding 5×" as the paper's introduction says.

---

### MINOR: Hero Stat "5.3×" Is Inconsistent with Table "5.33×"

**Page location**: Hero section stat shows "5.3×", table shows "5.33×".

Both are approximations (the true value is ~5.22×), but they should be consistent. The paper's claim is "exceeding 5×" for the simple 16-bit to 3-bit ratio.

**Required fix**: Pick one value and use it consistently (preferably the paper-aligned "exceeding 5×" phrasing, or a consistent 5.33× everywhere).

---

### MINOR: Displayed Lloyd-Max MSE Stat Shows 0.036 Not 0.035

**Page location**: Section 03, "Lloyd-Max MSE" stat box.

The page's own LLOYD_DATA[3].mse = 0.035, but the stat box displays `0.036`. The paper's Theorem 1 gives empirical D_mse ≈ 0.03 at b=3.

**Required fix**: Change the displayed stat from 0.036 to 0.035 to match the LLOYD_DATA source. (The value 0.036 is likely a residual from an earlier version with different codebook data.)

---

### MINOR: Concentration Formula — Constant and Sourcing

**Page location**: Section 02 "Random Rotation Makes Chaos Predictable", the rendered formula:
```
Pr[|y_j² - 1/d| > ε] ≤ 2·exp(-d·ε²/8)
```

**What the paper says**: The TurboQuant paper does not state this formula explicitly. Lemma 1 proves the Beta distribution form but does not provide a tail bound with the constant 8.

**Assessment**: This is a plausible concentration-of-measure result for coordinates of a uniform sphere vector (y_j² concentrates around 1/d). The form and constant 8 are consistent with standard results from probability theory, but are not directly from the TurboQuant paper. The constant 8 specifically appears in some proofs about chi-squared concentration.

**Required fix**: Add a note that this formula is a standard concentration inequality (cite a reference such as a random matrix theory textbook or the original QJL paper), not a result stated in TurboQuant itself. Alternatively, use Lemma 1's convergence statement without the specific tail bound.

---

### MINOR: QJL Projection Dimension m vs Paper's d

**Page location**: Throughout Section 04 proof derivation (qjl-step1 through qjl-step5).

**What the page uses**: Variable `m` for the number of QJL projections/rows in S.

**What the paper uses**: S is defined as `S ∈ R^{d×d}` (square matrix). The paper always uses `d` as both the input dimension and the projection dimension — there is no separate `m`.

**Assessment**: Using `m` is mathematically equivalent when m=d. However, the page never explicitly defines `m=d`, leaving readers to wonder whether m is a separate hyperparameter (it isn't in the paper's formulation).

**Required fix**: Define `m = d` explicitly near the first use of `m`, or replace all occurrences of `m` with `d` in the proof derivation to match the paper.

---

### INFORMATIONAL: Paper Experiments Use Llama/Ministral, Not Qwen2-7B

**Page location**: Section 07 "What We Measured" describes "Hekaton Formation D evaluation."

**What the paper measures**: LongBench experiments use Llama-3.1-8B-Instruct and Ministral-7B-Instruct. Needle-in-a-haystack uses Llama-3.1-8B-Instruct.

**What the page shows**: The cosine similarity gauges (0.997, 0.998, etc.) for Phi-4 14B, Qwen2.5-Coder-14B, etc. are labeled as "Real benchmark data from the Hekaton Formation D evaluation" — meaning these are Hekaton-internal measurements, not numbers from the paper.

**Assessment**: This is not a discrepancy per se, since the page correctly attributes these numbers to "Formation D evaluation" rather than the paper. However, the section heading "What We Measured" could mislead readers into thinking these are paper-validated results.

**Recommendation**: Add a brief note clarifying that cosine similarity numbers are from Hekaton's internal validation against FP16 baselines, while the paper validates on Llama-3.1-8B and Ministral-7B via LongBench and Needle benchmarks.

---

### INFORMATIONAL: Paper Says "3.5 bits" and "2.5 bits", Not "3 bits"

**Page location**: Meta description ("5× with near-zero accuracy loss"), hero stats, and throughout.

**What the paper says**: The KV cache experiments use 2.5-bit and 3.5-bit (non-integer effective bit rates achieved by mixing outlier and non-outlier channels). The paper does NOT test plain 3-bit KV quantization end-to-end.

**What the page says**: The page consistently presents 3-bit as the headline case ("Hekaton default: 5.33×"). The paper experiments compress at "at least 4.5×" which corresponds to 3.5-bit.

**Assessment**: The theoretical 5.33× at b=3 is valid math. But readers should understand that the paper's empirical quality results are at 2.5-bit and 3.5-bit, not 3-bit. The 3-bit case is extrapolated from theory, not directly from the paper's experiments.

**Recommendation**: Mention that the paper's quality-neutral result is at 3.5 bits (not 3 bits), consistent with the abstract: "absolute quality neutrality with 3.5 bits per channel."

---

## Formulas Cross-Reference Table

| Formula | Paper (correct) | Webpage | Status |
|---------|-----------------|---------|--------|
| Beta PDF | `Γ(d/2)/(√π·Γ((d-1)/2)) · (1-x²)^((d-3)/2)` | Same | CORRECT |
| MSE bound (formula) | `√3·π/2 · 1/4^b` (= 2.72/4^b) | `\frac{\sqrt{3}\pi}{2}` | CORRECT |
| MSE bound (table values) | 0.680, 0.170, 0.043, 0.011 | 0.384, 0.096, 0.024, 0.006 | **WRONG** |
| Proof sketch formula | `√3·π/2 · σ²/4^b` | `√(3π)/2 · σ²/4^b` | **WRONG** |
| Lower bound | `1/4^b` (total MSE) | `1/4^b` | CORRECT |
| Near-optimal factor | `√3·π/2 ≈ 2.7` | `≈ 2.7` | CORRECT |
| QJL inverse | `√(π/2)/d · S^T · z` | `√(π/2)/m · S^T · z` | CORRECT (m=d) |
| Unbiasedness | `E[⟨y,x̃⟩] = ⟨y,x⟩` | Same | CORRECT |
| Variance bound | `√3·π²·‖y‖²/d · 1/4^b` | Same | CORRECT |
| Prod lower bound | `‖y‖²/(d·4^b)` | Not shown | N/A |
| Concentration (tail bound) | Not in paper | `2·exp(-d·ε²/8)` | UNSOURCED |

---

## Numbers Cross-Reference Table

| Claim | Paper | Webpage | Status |
|-------|-------|---------|--------|
| Near-optimal factor | ≈2.7 (exact: 2.7207) | 2.7× | CORRECT |
| Compression at 3-bit | "exceeding 5×" (intro), "at least 4.5×" (experiments) | 5.33× | APPROXIMATELY CORRECT (simplified) |
| KV cache quality neutral at | 3.5 bits | 3-bit (headline) | INCOMPLETE |
| KV cache marginal degradation at | 2.5 bits | not explicitly stated | MISSING |
| Needle score TurboQuant | 0.997 | 0.997 | CORRECT |
| LLMs tested in paper | Llama-3.1-8B, Ministral-7B | Qwen2.5 models (Hekaton internal) | CORRECT (different context) |
| 40% MSE reduction (Lloyd-Max vs uniform) | Not in paper | 40% | WRONG (36.4%) |
| Lloyd-Max MSE at 3-bit | ≈0.03 (empirical) | 0.036 (stat), 0.035 (data) | MINOR DISCREPANCY |

---

## Priority Fix List

Ordered by severity:

1. **(Critical) Fix table "Theorem Bound" values** — either rename the column to reflect actual TQ performance (keep values) or use the correct theoretical bound values (0.680, 0.170, 0.043, 0.011).

2. **(Critical) Fix proof sketch text** — change `\sqrt{3\pi}/2` to `\sqrt{3}\pi/2` (= `√3·π/2`) in the per-coordinate MSE bound description.

3. **(Moderate) Fix "40% less error" claim** — change to "36% less error" to match the LLOYD_DATA used in the interactive demo.

4. **(Moderate) Clarify compression ratio** — the 5.33× is an approximation for large d. Add "approximately" or note that the paper says "exceeding 5×". Consider noting that 5.22× is the more accurate figure at d=128.

5. **(Minor) Fix displayed Lloyd-Max MSE stat** — change `0.036` to `0.035` to match LLOYD_DATA source.

6. **(Minor) Define m=d in QJL derivation** — add "where m=d in the paper's formulation" when m first appears.

7. **(Minor) Source the concentration formula** — add reference for `Pr[|y_j² - 1/d| > ε] ≤ 2·exp(-d·ε²/8)`.

8. **(Informational) Clarify bit widths** — note that paper achieves quality neutrality at 3.5 bits (not 3 bits), and the 3-bit case is the theoretical Hekaton configuration.

9. **(Minor) Make hero stats consistent** — hero shows 5.3×, table shows 5.33×, VRAM section shows 5.33×. Unify.

---

## Appendix: Community Code Findings

**0xSero/turboquant** (vLLM integration, the implementation used as Hekaton's base):
- Reports "5.1x compression" as misleading — honest ~4.6x at 4k tokens, ~5x at 32k+ (due to Pi/S matrix storage overhead not counted). This corroborates the compression ratio discrepancy above.
- Validates Theorems 1-3: "Distortion 1/4^b scaling PASS" with 2-bit=0.70x, 3-bit=0.82x, 4-bit=0.97x of bound (all below bound as expected).
- Reports Unbiasedness as PASS with relative bias < 0.1%.
- Adversarial audit flags "Needle-in-haystack passes" as "True but trivial" — the benchmark uses query=key which is too easy for real LLM queries.

**tonbistudio/turboquant-pytorch** (reference implementation):
- Repository not found (404). The file listing was accessible but the code was not publicly available at time of audit.

---

*Report generated by general-purpose research agent. Do not edit index.html — this report is for the fix agent.*
