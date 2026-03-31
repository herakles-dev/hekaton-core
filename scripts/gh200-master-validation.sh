#!/usr/bin/env bash
#
# Hekaton Phase 0 — GH200 Master Validation Script
# ==================================================
# Runs ALL Phase 0 experiments in a single GH200 session.
# Pre-written scripts, zero improvisation, maximize $/measurement.
#
# Tasks executed:
#   1. Hardware probes (NVLink-C2C, bandwidth, memory placement)
#   2. Mamba-2 baseline on GPU (FP16, fast)
#   3. INT4 quantization + quality measurement
#   4. Existential test (ghost graph → Mamba-2, anomaly detection)
#
# Expected runtime: 30-60 minutes
# Expected cost: $1.25-$2.50 at $2.50/hr
#
# Usage:
#   scp -r scripts/ user@gh200:/workspace/hekaton/
#   ssh user@gh200 "cd /workspace/hekaton && bash scripts/gh200-master-validation.sh"
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
RESULTS_DIR="$PROJECT_DIR/results/phase0-$(date +%Y%m%d-%H%M%S)"
VENV_DIR="$PROJECT_DIR/scripts/mamba2-test/venv"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log() { echo -e "${BLUE}[$(date +%H:%M:%S)]${NC} $*"; }
ok()  { echo -e "${GREEN}[PASS]${NC} $*"; }
warn(){ echo -e "${YELLOW}[WARN]${NC} $*"; }
fail(){ echo -e "${RED}[FAIL]${NC} $*"; }

mkdir -p "$RESULTS_DIR"

# ============================================================================
# PHASE 0 MASTER LOG
# ============================================================================

MASTER_LOG="$RESULTS_DIR/master.log"
exec > >(tee -a "$MASTER_LOG") 2>&1

log "=========================================="
log "Hekaton Phase 0 — GH200 Master Validation"
log "=========================================="
log "Timestamp: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
log "Results dir: $RESULTS_DIR"
log "Hostname: $(hostname)"
log ""

START_TIME=$(date +%s)

# ============================================================================
# STEP 0: Environment setup
# ============================================================================

log "STEP 0: Environment setup"
log "========================="

# Check CUDA
if ! command -v nvidia-smi &>/dev/null; then
    fail "nvidia-smi not found. Is this a GPU machine?"
    exit 1
fi
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -1
log ""

# Python venv
if [ ! -d "$VENV_DIR" ]; then
    log "Creating venv..."
    python3 -m venv "$VENV_DIR"
fi
source "$VENV_DIR/bin/activate"

# Install dependencies (GPU versions)
log "Installing Python dependencies (GPU)..."
pip install --quiet --upgrade pip
pip install --quiet \
    "torch>=2.3.0" \
    transformers \
    tokenizers \
    datasets \
    numpy \
    scipy \
    psutil \
    networkx \
    "python-louvain>=0.16" \
    2>&1 | tail -5

# Verify CUDA in PyTorch
python3 -c "
import torch
assert torch.cuda.is_available(), 'CUDA not available in PyTorch!'
print(f'PyTorch {torch.__version__}, CUDA {torch.version.cuda}')
print(f'GPU: {torch.cuda.get_device_name(0)}')
print(f'VRAM: {torch.cuda.get_device_properties(0).total_mem / 1e9:.1f} GB')
"
ok "Environment ready"
log ""

# ============================================================================
# STEP 1: Hardware probes (Task 0.1 / 0.6)
# ============================================================================

log "STEP 1: GH200 Hardware Probes"
log "=============================="

HW_DIR="$RESULTS_DIR/hardware"
mkdir -p "$HW_DIR"

# Run the pre-written validation suite
if [ -f "$SCRIPT_DIR/gh200-probe/validate.sh" ]; then
    log "Running hardware probe suite..."
    bash "$SCRIPT_DIR/gh200-probe/validate.sh" 2>&1 | tee "$HW_DIR/probe.log" || true

    # Copy results if they exist
    PROBE_RESULTS="$SCRIPT_DIR/gh200-probe/results"
    if [ -d "$PROBE_RESULTS" ]; then
        cp -r "$PROBE_RESULTS"/* "$HW_DIR/" 2>/dev/null || true
    fi

    # Extract key numbers for the summary
    if [ -f "$HW_DIR/summary.json" ]; then
        ok "Hardware probes complete"
        python3 -c "
import json
with open('$HW_DIR/summary.json') as f:
    s = json.load(f)
g0 = s.get('gate0', {})
print(f'  NVLink active: {g0.get(\"nvlink_active\", \"unknown\")}')
print(f'  Bandwidth: {g0.get(\"bandwidth_lpddr5x_to_hbm3e_gbps\", \"unknown\")} GB/s')
print(f'  Placement works: {g0.get(\"placement_works\", \"unknown\")}')
print(f'  Verdict: {g0.get(\"verdict\", \"unknown\")}')
" 2>/dev/null || warn "Could not parse summary.json"
    else
        warn "No summary.json produced — check $HW_DIR/probe.log"
    fi
else
    warn "gh200-probe/validate.sh not found — skipping hardware probes"
fi
log ""

# ============================================================================
# STEP 2: Mamba-2 GPU baseline (Task 0.3 on GPU)
# ============================================================================

log "STEP 2: Mamba-2 GPU Baseline (FP16)"
log "====================================="

BASELINE_DIR="$RESULTS_DIR/baseline"
mkdir -p "$BASELINE_DIR"

python3 "$SCRIPT_DIR/mamba2-test/inference_harness.py" \
    --model AntonV/mamba2-2.7b-hf \
    --device cuda \
    --benchmark wikitext \
    --max-chunks 64 \
    --output "$BASELINE_DIR/gpu_baseline.json" \
    -v 2>&1 | tee "$BASELINE_DIR/baseline.log"

if [ -f "$BASELINE_DIR/gpu_baseline.json" ]; then
    ok "GPU baseline complete"
    python3 -c "
import json
with open('$BASELINE_DIR/gpu_baseline.json') as f:
    r = json.load(f)
print(f'  Path: {r.get(\"inference_path\")}')
print(f'  Perplexity: {r.get(\"perplexity\")}')
print(f'  Tokens/sec: {r.get(\"tokens_per_sec\")}')
print(f'  Peak VRAM: {r.get(\"peak_memory_gb\"):.2f} GB')
" 2>/dev/null || warn "Could not parse baseline"
else
    fail "GPU baseline failed — check $BASELINE_DIR/baseline.log"
fi
log ""

# ============================================================================
# STEP 3: INT4 Quantization (Task 0.4)
# ============================================================================

log "STEP 3: INT4 Mixed-Precision Quantization"
log "==========================================="

QUANT_DIR="$RESULTS_DIR/quantization"
mkdir -p "$QUANT_DIR"

# First: dry-run to get the plan
log "Step 3a: Quantization plan (dry-run)..."
python3 "$SCRIPT_DIR/mamba2-test/quantize.py" \
    --model AntonV/mamba2-2.7b-hf \
    --method dry-run \
    --result-file "$QUANT_DIR/quant_plan.json" \
    -v 2>&1 | tee "$QUANT_DIR/dryrun.log" || true

# Try AWQ if autoawq is available, otherwise try FP16 cast as fallback
log "Step 3b: Attempting AWQ quantization..."
pip install --quiet autoawq 2>/dev/null || true

if python3 -c "import awq" 2>/dev/null; then
    python3 "$SCRIPT_DIR/mamba2-test/quantize.py" \
        --model AntonV/mamba2-2.7b-hf \
        --method awq \
        --output "$QUANT_DIR/mamba2-awq-int4" \
        --measure-perplexity \
        --result-file "$QUANT_DIR/quant_report.json" \
        -v 2>&1 | tee "$QUANT_DIR/awq.log" || {
            warn "AWQ failed — trying FP16 cast as fallback"
            python3 "$SCRIPT_DIR/mamba2-test/quantize.py" \
                --model AntonV/mamba2-2.7b-hf \
                --method fp32-to-fp16 \
                --measure-perplexity \
                --result-file "$QUANT_DIR/quant_report.json" \
                -v 2>&1 | tee "$QUANT_DIR/fp16.log" || true
        }
else
    log "autoawq not available — trying GPTQ..."
    pip install --quiet auto-gptq 2>/dev/null || true
    if python3 -c "import auto_gptq" 2>/dev/null; then
        python3 "$SCRIPT_DIR/mamba2-test/quantize.py" \
            --model AntonV/mamba2-2.7b-hf \
            --method gptq \
            --output "$QUANT_DIR/mamba2-gptq-int4" \
            --measure-perplexity \
            --result-file "$QUANT_DIR/quant_report.json" \
            -v 2>&1 | tee "$QUANT_DIR/gptq.log" || true
    else
        warn "No quantization library available — measuring FP16 vs FP32 only"
        python3 "$SCRIPT_DIR/mamba2-test/quantize.py" \
            --model AntonV/mamba2-2.7b-hf \
            --method fp32-to-fp16 \
            --measure-perplexity \
            --result-file "$QUANT_DIR/quant_report.json" \
            -v 2>&1 | tee "$QUANT_DIR/fp16.log" || true
    fi
fi

if [ -f "$QUANT_DIR/quant_report.json" ]; then
    ok "Quantization complete"
    python3 -c "
import json
with open('$QUANT_DIR/quant_report.json') as f:
    r = json.load(f)
print(f'  Method: {r.get(\"method\")}')
print(f'  Baseline size: {r.get(\"baseline_size_gb\")} GB')
print(f'  Quantized size: {r.get(\"quantized_size_gb\")} GB')
print(f'  Baseline PPL: {r.get(\"baseline_perplexity\")}')
print(f'  Quantized PPL: {r.get(\"quantized_perplexity\")}')
print(f'  Delta: {r.get(\"perplexity_delta\")}')
" 2>/dev/null || warn "Could not parse quant report"
else
    warn "Quantization report not generated"
fi
log ""

# ============================================================================
# STEP 4: Existential Test — Ghost Graph → Mamba-2 (Task 0.5)
# ============================================================================

log "STEP 4: EXISTENTIAL TEST — Graph Anomaly Detection"
log "===================================================="

EXIST_DIR="$RESULTS_DIR/existential"
mkdir -p "$EXIST_DIR"

# First regenerate ghost graph if output doesn't exist
GHOST_OUTPUT="$SCRIPT_DIR/ghost-graph/output"
if [ ! -f "$GHOST_OUTPUT/seq_bfs_minimal.txt" ]; then
    log "Generating ghost graph..."
    if [ -f "$SCRIPT_DIR/ghost-graph/run.sh" ]; then
        bash "$SCRIPT_DIR/ghost-graph/run.sh" 2>&1 | tee "$EXIST_DIR/ghost_gen.log"
    else
        warn "Ghost graph scripts not found — cannot run existential test"
    fi
fi

if [ -f "$GHOST_OUTPUT/seq_bfs_minimal.txt" ]; then
    log "Running existential test on GPU (FP16, full sequences)..."

    # On GPU: use large chunks (2048 tokens) — fast forward pass
    python3 "$SCRIPT_DIR/existential-test/run_existential_test.py" \
        --device cuda \
        --chunk-size 2048 \
        --orderings bfs random community \
        -v 2>&1 | tee "$EXIST_DIR/experiment.log"

    # Copy results
    if [ -d "$SCRIPT_DIR/existential-test/output" ]; then
        cp -r "$SCRIPT_DIR/existential-test/output"/* "$EXIST_DIR/" 2>/dev/null || true
    fi

    if [ -f "$EXIST_DIR/existential_test_report.json" ]; then
        ok "Existential test complete"
        python3 -c "
import json
with open('$EXIST_DIR/existential_test_report.json') as f:
    r = json.load(f)
print(f'  VERDICT: {r.get(\"verdict\")}')
print(f'  Recommendation: {r.get(\"recommendation\")}')
bu = r.get('bayesian_update', {})
print(f'  P(H2) prior: {bu.get(\"prior_h2\")} -> posterior: {bu.get(\"posterior_h2\"):.3f}')
print(f'  Evidence strength: {bu.get(\"evidence_strength\")}')
print()
for ordering, res in r.get('results', {}).items():
    sig = res.get('significant_p05', 'N/A')
    p = res.get('p_value_mannwhitney', 'N/A')
    d = res.get('cohens_d', 'N/A')
    print(f'  {ordering}: significant={sig}, p={p}, cohens_d={d}')
" 2>/dev/null || warn "Could not parse existential test report"
    else
        fail "No existential test report — check $EXIST_DIR/experiment.log"
    fi
else
    fail "Ghost graph data missing — cannot run existential test"
fi
log ""

# ============================================================================
# STEP 5: Summary
# ============================================================================

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))

log "=========================================="
log "PHASE 0 VALIDATION COMPLETE"
log "=========================================="
log "Duration: ${DURATION}s ($((DURATION / 60))m $((DURATION % 60))s)"
log "Results: $RESULTS_DIR"
log ""

# Build master summary JSON
python3 -c "
import json, os, glob

results_dir = '$RESULTS_DIR'
summary = {
    'timestamp': '$(date -u +%Y-%m-%dT%H:%M:%SZ)',
    'hostname': '$(hostname)',
    'duration_seconds': $DURATION,
    'results_dir': results_dir,
}

# Hardware
hw_file = os.path.join(results_dir, 'hardware', 'summary.json')
if os.path.exists(hw_file):
    with open(hw_file) as f:
        summary['hardware'] = json.load(f)

# Baseline
bl_file = os.path.join(results_dir, 'baseline', 'gpu_baseline.json')
if os.path.exists(bl_file):
    with open(bl_file) as f:
        summary['gpu_baseline'] = json.load(f)

# Quantization
qt_file = os.path.join(results_dir, 'quantization', 'quant_report.json')
if os.path.exists(qt_file):
    with open(qt_file) as f:
        summary['quantization'] = json.load(f)

# Existential test
ex_file = os.path.join(results_dir, 'existential', 'existential_test_report.json')
if os.path.exists(ex_file):
    with open(ex_file) as f:
        summary['existential_test'] = json.load(f)

# Gate 0 decision inputs
gate0 = {}
hw = summary.get('hardware', {}).get('gate0', {})
gate0['nvlink_active'] = hw.get('nvlink_active', 'unknown')
gate0['bandwidth_gbps'] = hw.get('bandwidth_lpddr5x_to_hbm3e_gbps', 'unknown')
gate0['placement_works'] = hw.get('placement_works', 'unknown')

bl = summary.get('gpu_baseline', {})
gate0['gpu_perplexity'] = bl.get('perplexity', 'unknown')
gate0['gpu_tokens_per_sec'] = bl.get('tokens_per_sec', 'unknown')

qt = summary.get('quantization', {})
gate0['quant_method'] = qt.get('method', 'unknown')
gate0['quant_perplexity_delta'] = qt.get('perplexity_delta', 'unknown')

ex = summary.get('existential_test', {})
gate0['graph_embedding_verdict'] = ex.get('verdict', 'unknown')
gate0['graph_embedding_recommendation'] = ex.get('recommendation', 'unknown')
bu = ex.get('bayesian_update', {})
gate0['posterior_h2'] = bu.get('posterior_h2', 'unknown')

summary['gate0_inputs'] = gate0

out_path = os.path.join(results_dir, 'phase0_summary.json')
with open(out_path, 'w') as f:
    json.dump(summary, f, indent=2)
print(json.dumps(gate0, indent=2))
print(f'\nFull summary: {out_path}')
" 2>&1 | tee -a "$MASTER_LOG"

log ""
log "Next step: /hekaton-gate review gate-0"
log "Use phase0_summary.json as evidence for the gate review."
log ""
