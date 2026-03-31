#!/usr/bin/env bash
# =============================================================================
# GH200 War Room Benchmark — A/B test optimization flags
# =============================================================================
# Usage:
#   ./gh200-benchmark.sh <GH200_IP> --flag prefix-caching
#   ./gh200-benchmark.sh <GH200_IP> --flag fp8-kv
#   ./gh200-benchmark.sh <GH200_IP> --flag swap-space
#   ./gh200-benchmark.sh <GH200_IP> --flag cpu-offload
#   ./gh200-benchmark.sh <GH200_IP> --all          # Benchmark all flags
#   ./gh200-benchmark.sh <GH200_IP> --baseline      # Baseline only
#
# Outputs: results/benchmarks/<flag>_<timestamp>.json
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEKATON_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DEPLOY_SCRIPT="$SCRIPT_DIR/gh200-deploy.sh"

SSH_USER="ubuntu"
SSH_OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10"
RESULTS_DIR="$HEKATON_ROOT/results/benchmarks"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
log()  { echo -e "${CYAN}[$(date +%H:%M:%S)]${NC} $*"; }
ok()   { echo -e "${GREEN}[OK]${NC} $*"; }
warn() { echo -e "${YELLOW}[!]${NC} $*"; }
fail() { echo -e "${RED}[FAIL]${NC} $*"; exit 1; }

ssh_cmd() { ssh $SSH_OPTS "$SSH_USER@$GH200_IP" "$@"; }

if [ $# -lt 1 ]; then
    echo "Usage: $0 <GH200_IP> [--flag <flag>|--all|--baseline]"
    exit 1
fi

GH200_IP="$1"
MODE="${2:---baseline}"
FLAG="${3:-}"

mkdir -p "$RESULTS_DIR"

BENCHMARK_PROMPT="Write a Python function that implements binary search on a sorted array. Include error handling and type hints."
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

# --- Run a single benchmark ---
run_benchmark() {
    local label="$1"
    local persona="sapper"  # Benchmark the coding model
    local port=8001
    local output_file="$RESULTS_DIR/${label}_${TIMESTAMP}.json"

    log "Running benchmark: $label"

    # Warmup request
    ssh_cmd "curl -sf http://localhost:$port/v1/completions \
        -H 'Content-Type: application/json' \
        -d '{\"model\": \"sapper\", \"prompt\": \"Hello\", \"max_tokens\": 10}'" > /dev/null 2>&1 || true

    # Timed benchmark (5 requests)
    local total_ttft=0
    local total_tps=0
    local count=5

    for i in $(seq 1 $count); do
        local result
        result=$(ssh_cmd "python3 -c \"
import time, json, urllib.request

start = time.time()
req = urllib.request.Request(
    'http://localhost:$port/v1/completions',
    data=json.dumps({
        'model': 'sapper',
        'prompt': '$BENCHMARK_PROMPT',
        'max_tokens': 256,
        'temperature': 0.2
    }).encode(),
    headers={'Content-Type': 'application/json'}
)
resp = urllib.request.urlopen(req)
data = json.loads(resp.read())
elapsed = time.time() - start
tokens = data['usage']['completion_tokens']
tps = tokens / elapsed if elapsed > 0 else 0
print(json.dumps({'elapsed': round(elapsed, 3), 'tokens': tokens, 'tps': round(tps, 1)}))
\"" 2>/dev/null) || { warn "Request $i failed"; continue; }

        local elapsed=$(echo "$result" | python3 -c "import sys,json; print(json.load(sys.stdin)['elapsed'])")
        local tps=$(echo "$result" | python3 -c "import sys,json; print(json.load(sys.stdin)['tps'])")
        total_ttft=$(python3 -c "print($total_ttft + $elapsed)")
        total_tps=$(python3 -c "print($total_tps + $tps)")
        log "  Request $i: ${elapsed}s, ${tps} tok/s"
    done

    # GPU memory snapshot
    local gpu_mem
    gpu_mem=$(ssh_cmd "nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits" 2>/dev/null || echo "0, 0")
    local mem_used=$(echo "$gpu_mem" | cut -d',' -f1 | tr -d ' ')
    local mem_total=$(echo "$gpu_mem" | cut -d',' -f2 | tr -d ' ')

    # Write results
    python3 -c "
import json
results = {
    'label': '$label',
    'timestamp': '$TIMESTAMP',
    'gh200_ip': '$GH200_IP',
    'requests': $count,
    'avg_latency_s': round($total_ttft / $count, 3),
    'avg_tokens_per_s': round($total_tps / $count, 1),
    'gpu_memory_used_mb': $mem_used,
    'gpu_memory_total_mb': $mem_total,
    'gpu_utilization_pct': round($mem_used / $mem_total * 100, 1) if $mem_total > 0 else 0
}
with open('$output_file', 'w') as f:
    json.dump(results, f, indent=2)
print(json.dumps(results, indent=2))
"
    ok "Benchmark '$label' complete → $output_file"
}

# --- Run A/B comparison ---
run_ab_test() {
    local flag="$1"
    local env_var=""

    case "$flag" in
        prefix-caching) env_var="HEKATON_PREFIX_CACHE" ;;
        fp8-kv)         env_var="HEKATON_FP8_KV" ;;
        swap-space)     env_var="HEKATON_SWAP_SPACE" ;;
        cpu-offload)    env_var="HEKATON_CPU_OFFLOAD" ;;
        *) fail "Unknown flag: $flag. Use: prefix-caching, fp8-kv, swap-space, cpu-offload" ;;
    esac

    log "=== A/B Test: $flag ==="

    # A: Baseline (no flag)
    log "Phase A: Baseline (flag OFF)"
    "$DEPLOY_SCRIPT" "$GH200_IP" --teardown
    "$DEPLOY_SCRIPT" "$GH200_IP" --launch
    run_benchmark "baseline_for_${flag}"

    # B: With flag
    log "Phase B: With $flag (flag ON)"
    "$DEPLOY_SCRIPT" "$GH200_IP" --teardown
    export "$env_var=1"
    "$DEPLOY_SCRIPT" "$GH200_IP" --launch
    run_benchmark "with_${flag}"
    unset "$env_var"

    ok "A/B test complete for $flag"
    log "Compare: $RESULTS_DIR/baseline_for_${flag}_${TIMESTAMP}.json vs $RESULTS_DIR/with_${flag}_${TIMESTAMP}.json"
}

# --- Main ---
case "$MODE" in
    --baseline)
        run_benchmark "baseline"
        ;;
    --flag)
        [ -z "$FLAG" ] && fail "Specify flag: --flag <prefix-caching|fp8-kv|swap-space|cpu-offload>"
        run_ab_test "$FLAG"
        ;;
    --all)
        for flag in prefix-caching fp8-kv swap-space cpu-offload; do
            run_ab_test "$flag"
        done
        ok "All A/B tests complete"
        ;;
    *)
        echo "Usage: $0 <GH200_IP> [--flag <flag>|--all|--baseline]"
        exit 1
        ;;
esac
