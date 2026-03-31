#!/usr/bin/env bash
# =============================================================================
# TurboQuant Benchmark CLI Runner — scripts/turboquant-bench.sh
# =============================================================================
# Runs research/turboquant/benchmark.py with formatted output + JSON export.
#
# Usage:
#   ./scripts/turboquant-bench.sh quality            # Cosine sim + KL divergence
#   ./scripts/turboquant-bench.sh memory             # Compression ratio + VRAM savings
#   ./scripts/turboquant-bench.sh latency            # Per-token timing (CPU or GPU)
#   ./scripts/turboquant-bench.sh full               # All suites
#   ./scripts/turboquant-bench.sh paper              # Theorem validation (distortion bounds)
#
# Options:
#   --gpu             Use CUDA GPU (default: CPU-only for dev)
#   --bits 2 3 4      Bit widths to test (default: 2 3 4)
#   --output FILE     Override output JSON path (default: results/tq_bench_SUITE.json)
#   --verbose         Print per-config progress
#   --no-export       Skip JSON file export (just print to stdout)
#
# Examples:
#   ./scripts/turboquant-bench.sh quality --verbose
#   ./scripts/turboquant-bench.sh latency --gpu
#   ./scripts/turboquant-bench.sh full --output results/sprint30b/tq_full.json
#   ./scripts/turboquant-bench.sh paper --bits 3
#
# Dependencies:
#   - Python 3.10+ in .venv or PATH
#   - PyTorch (CPU-only is sufficient; GPU optional)
#   - research/turboquant/benchmark.py (this repo)
#   - research/turboquant/core.py (hekaton-hpc Task #10 — optional, benchmark runs
#     with placeholders if missing)
#
# Secrets:
#   Sources .env if present (not required for CPU-only benchmarks).
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEKATON_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# --- Colours ---
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

log()  { echo -e "${CYAN}[tq-bench]${NC} $*"; }
ok()   { echo -e "${GREEN}[OK]${NC} $*"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }
fail() { echo -e "${RED}[FAIL]${NC} $*"; exit 1; }
header() { echo -e "\n${BOLD}${CYAN}=== $* ===${NC}"; }

# --- Defaults ---
SUITE="${1:-quality}"
GPU_FLAG=""
BITS="2 3 4"
OUTPUT_FILE=""
VERBOSE_FLAG=""
EXPORT=1
LATENCY_TOKENS=1000

# --- Shift past suite name ---
if [ $# -ge 1 ]; then
    shift
fi

# --- Parse options ---
while [ $# -gt 0 ]; do
    case "$1" in
        --gpu)
            GPU_FLAG="--gpu"
            shift
            ;;
        --bits)
            shift
            BITS=""
            while [ $# -gt 0 ] && [[ "$1" =~ ^[0-9]+$ ]]; do
                BITS="$BITS $1"
                shift
            done
            BITS="${BITS# }"  # Trim leading space
            ;;
        --output)
            OUTPUT_FILE="$2"
            shift 2
            ;;
        --latency-tokens)
            LATENCY_TOKENS="$2"
            shift 2
            ;;
        --verbose)
            VERBOSE_FLAG="--verbose"
            shift
            ;;
        --no-export)
            EXPORT=0
            shift
            ;;
        --help|-h)
            sed -n '3,40p' "$0" | grep '^#' | sed 's/^# \?//'
            exit 0
            ;;
        *)
            warn "Unknown option: $1"
            shift
            ;;
    esac
done

# --- Validate suite ---
case "$SUITE" in
    quality|memory|latency|full|paper) ;;
    *)
        fail "Unknown suite '$SUITE'. Use: quality, memory, latency, full, paper"
        ;;
esac

# --- Source secrets (optional — needed if GEMINI_API_KEY required) ---
if [ -f "$HOME/.env" ] || [ -f ".env" ]; then
    source "$HOME/.env" 2>/dev/null || source ".env" 2>/dev/null && log "Secrets loaded" || warn "Secrets load failed (non-fatal)"
fi

# --- Locate Python interpreter ---
# Prefer venv if it has torch; fall back to system python3 which has torch on GH200.
_VENV_PY="$HEKATON_ROOT/.venv/bin/python3"
if [ -f "$_VENV_PY" ] && "$_VENV_PY" -c "import torch" 2>/dev/null; then
    PYTHON="$_VENV_PY"
elif command -v python3 &>/dev/null && python3 -c "import torch" 2>/dev/null; then
    PYTHON="python3"
elif [ -f "$_VENV_PY" ]; then
    PYTHON="$_VENV_PY"
    warn "Using venv Python (torch not found in venv — install with: pip install torch)"
elif command -v python3 &>/dev/null; then
    PYTHON="python3"
elif command -v python &>/dev/null; then
    PYTHON="python"
else
    fail "Python 3 not found. Activate venv or install Python 3."
fi

PYTHON_VER=$("$PYTHON" --version 2>&1 | awk '{print $2}')
log "Python: $PYTHON ($PYTHON_VER)"

# --- Verify benchmark module exists ---
BENCH_MODULE="$HEKATON_ROOT/research/turboquant/benchmark.py"
if [ ! -f "$BENCH_MODULE" ]; then
    fail "Benchmark module not found: $BENCH_MODULE"
fi

# --- Check for core.py (warn if missing — benchmark still runs with stubs) ---
CORE_MODULE="$HEKATON_ROOT/research/turboquant/core.py"
if [ ! -f "$CORE_MODULE" ]; then
    warn "core.py not found ($CORE_MODULE)"
    warn "TurboQuant core (Task #10, hekaton-hpc) is pending. Quality metrics will use identity placeholders."
    warn "Memory + structure benchmarks are fully functional."
    echo ""
fi

# --- Set output path ---
if [ -z "$OUTPUT_FILE" ] && [ "$EXPORT" = "1" ]; then
    TIMESTAMP=$(date +%Y%m%d_%H%M%S)
    OUTPUT_DIR="$HEKATON_ROOT/results/turboquant"
    mkdir -p "$OUTPUT_DIR"
    OUTPUT_FILE="$OUTPUT_DIR/tq_bench_${SUITE}_${TIMESTAMP}.json"
fi

# --- Build benchmark command ---
BENCH_CMD=(
    "$PYTHON"
    "$BENCH_MODULE"
    --suite "$SUITE"
    --bits $BITS
    --latency-tokens "$LATENCY_TOKENS"
)
[ -n "$GPU_FLAG" ]      && BENCH_CMD+=("$GPU_FLAG")
[ -n "$VERBOSE_FLAG" ]  && BENCH_CMD+=("$VERBOSE_FLAG")
[ -n "$OUTPUT_FILE" ] && [ "$EXPORT" = "1" ] && BENCH_CMD+=(--output "$OUTPUT_FILE")

# --- Print run header ---
header "TurboQuant Benchmark — Suite: $SUITE"
log "Bits: $BITS"
log "Device: ${GPU_FLAG:+GPU (CUDA)}${GPU_FLAG:-CPU}"
log "Tokens (latency): $LATENCY_TOKENS"
[ "$EXPORT" = "1" ] && log "Output: $OUTPUT_FILE"
echo ""

# --- Run ---
START_TIME=$(date +%s)

cd "$HEKATON_ROOT"
"${BENCH_CMD[@]}"
EXIT_CODE=$?

END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))

echo ""
header "Results"
echo -e "  Suite:     ${BOLD}$SUITE${NC}"
echo -e "  Duration:  ${BOLD}${ELAPSED}s${NC}"
echo -e "  Exit code: ${BOLD}$EXIT_CODE${NC}"

if [ "$EXPORT" = "1" ] && [ -f "$OUTPUT_FILE" ]; then
    ok "JSON report: $OUTPUT_FILE"
    echo ""
    # Pretty-print summary section from JSON if jq is available
    if command -v jq &>/dev/null; then
        header "Summary (from JSON)"
        jq '.summary' "$OUTPUT_FILE" 2>/dev/null || true
        echo ""
        # Print formation-level memory table if memory suite was run
        if [ "$SUITE" = "memory" ] || [ "$SUITE" = "full" ]; then
            header "Memory Compression Table"
            printf "%-20s %6s %10s %10s %8s %6s\n" "Model" "Bits" "FP16 (GB)" "TQ (GB)" "Ratio" "Pass"
            printf "%-20s %6s %10s %10s %8s %6s\n" "-----" "----" "---------" "-------" "-----" "----"
            jq -r '.memory[] |
                [.model_name, .bit_width, (.kv_baseline_gb|tostring), (.kv_compressed_gb|tostring), (.measured_ratio|tostring), (if .passed then "PASS" else "FAIL" end)] |
                @tsv' "$OUTPUT_FILE" 2>/dev/null | \
            while IFS=$'\t' read -r model bits fp16 tq ratio pass; do
                printf "%-20s %6s %10.4f %10.4f %8.2f %6s\n" "$model" "$bits" "$fp16" "$tq" "$ratio" "$pass"
            done 2>/dev/null || true
            echo ""
            # Total KV savings at 3-bit
            jq -r '
                [.memory[] | select(.bit_width == 3)] |
                {
                  total_fp16_gb: ([.[].kv_baseline_gb] | add),
                  total_tq_gb: ([.[].kv_compressed_gb] | add),
                  total_savings_gb: ([.[].savings_gb] | add)
                } |
                "Total KV (FP16): \(.total_fp16_gb | . * 100 | round / 100) GB | TQ-3bit: \(.total_tq_gb | . * 100 | round / 100) GB | Saved: \(.total_savings_gb | . * 100 | round / 100) GB"
            ' "$OUTPUT_FILE" 2>/dev/null || true
            echo ""
        fi
        # Print cosine similarity summary if quality suite was run
        if [ "$SUITE" = "quality" ] || [ "$SUITE" = "full" ]; then
            header "Cosine Similarity @ 3-bit"
            printf "%-20s %12s %12s %8s\n" "Model" "Mean CosSim" "Min CosSim" "Pass"
            printf "%-20s %12s %12s %8s\n" "-----" "-----------" "----------" "----"
            jq -r '.cosine_similarity[] | select(.bit_width == 3) |
                [.model_name, (.mean_cosine_sim|tostring), (.min_cosine_sim|tostring), (if .passed then "PASS" else "FAIL" end)] |
                @tsv' "$OUTPUT_FILE" 2>/dev/null | \
            while IFS=$'\t' read -r model mean_cs min_cs pass; do
                printf "%-20s %12.6f %12.6f %8s\n" "$model" "$mean_cs" "$min_cs" "$pass"
            done 2>/dev/null || true
            echo ""
        fi
        # Print latency table if latency suite was run
        if [ "$SUITE" = "latency" ] || [ "$SUITE" = "full" ]; then
            header "Latency @ 3-bit (per token)"
            printf "%-20s %12s %14s %12s %6s\n" "Model" "Quantize(ms)" "Dequantize(ms)" "Roundtrip" "Pass"
            printf "%-20s %12s %14s %12s %6s\n" "-----" "------------" "--------------" "---------" "----"
            jq -r '.latency[] |
                [.model_name, (.quantize_ms|tostring), (.dequantize_ms|tostring), (.roundtrip_ms|tostring), (if .passed then "PASS" else "FAIL" end)] |
                @tsv' "$OUTPUT_FILE" 2>/dev/null | \
            while IFS=$'\t' read -r model q dq rt pass; do
                printf "%-20s %12.4f %14.4f %12.4f %6s\n" "$model" "$q" "$dq" "$rt" "$pass"
            done 2>/dev/null || true
            echo ""
        fi
    fi
fi

# --- Final status ---
if [ $EXIT_CODE -eq 0 ]; then
    ok "Benchmark complete (${ELAPSED}s)"
else
    warn "Benchmark exited with code $EXIT_CODE"
fi

exit $EXIT_CODE
