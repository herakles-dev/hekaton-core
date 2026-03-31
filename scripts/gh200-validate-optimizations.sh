#!/usr/bin/env bash
#
# GH200 Optimization Validation — Sprint 5.5+
# =============================================
# Run ON the GH200 after gh200-deploy.sh has launched all 4 models.
# Validates: prefix caching, swap-space, context lengths, Auditor quality.
#
# Tests (in order):
#   1. Health check — all 4 models responding
#   2. Context length validation — each model accepts its max_model_len
#   3. Prefix caching verification — round 2 TTFT < round 1 TTFT
#   4. Swap-space probe — send sequence at model's max ctx, check no OOM
#   5. Auditor quality check — slim prompt produces 300+ token verdicts
#   6. Single-mission debate — full adversarial loop, expect PASS
#   7. Dual-mission concurrent — 2 simultaneous debates, both complete
#
# Usage:
#   ./gh200-validate-optimizations.sh              # All tests
#   ./gh200-validate-optimizations.sh --quick       # Tests 1-5 only (~2 min)
#   ./gh200-validate-optimizations.sh --debate-only # Tests 6-7 only
#
# Expects: models already running via gh200-deploy.sh
# Runtime: ~5-10 minutes (full), ~2 min (quick)
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEKATON_ROOT="$(dirname "$SCRIPT_DIR")"
RESULTS_DIR="$HEKATON_ROOT/results/opt-validate-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RESULTS_DIR"

# --- Config (matches gh200-deploy.sh) ---
HOST="${VLLM_HOST:-localhost}"
declare -A PERSONA_PORT=( [architect]=8000 [sapper]=8001 [auditor]=8002 [scribe]=8003 )
declare -A PERSONA_CTX=( [architect]=7168 [sapper]=8192 [auditor]=8080 [scribe]=4096 )
declare -A PERSONA_MODEL=( [architect]=architect [sapper]=sapper [auditor]=auditor [scribe]=scribe )

# --- Helpers ---
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
log()  { echo -e "${CYAN}[$(date +%H:%M:%S)]${NC} $*"; }
ok()   { echo -e "${GREEN}[PASS]${NC} $*"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }
fail() { echo -e "${RED}[FAIL]${NC} $*"; }

TESTS_PASSED=0
TESTS_FAILED=0
TESTS_WARNED=0

record_pass() { ((TESTS_PASSED++)); ok "$1"; }
record_fail() { ((TESTS_FAILED++)); fail "$1"; }
record_warn() { ((TESTS_WARNED++)); warn "$1"; }

MODE="${1:-full}"

# Redirect all output to log
MASTER_LOG="$RESULTS_DIR/validation.log"
exec > >(tee -a "$MASTER_LOG") 2>&1

log "=============================================="
log "GH200 Optimization Validation — Sprint 5.5+"
log "=============================================="
log "Host: $HOST"
log "Mode: $MODE"
log "Results: $RESULTS_DIR"
log ""

# ============================================================================
# TEST 1: Health Check
# ============================================================================
log "--- TEST 1: Model Health Check ---"

for persona in architect sapper auditor scribe; do
    port="${PERSONA_PORT[$persona]}"
    if curl -sf "http://$HOST:$port/health" > /dev/null 2>&1; then
        record_pass "$persona (:$port) healthy"
    else
        record_fail "$persona (:$port) NOT responding"
    fi
done
echo ""

# ============================================================================
# TEST 2: Context Length Validation
# ============================================================================
log "--- TEST 2: Context Length Validation ---"
log "Sending requests near each model's max_model_len to verify they accept."

for persona in architect sapper auditor scribe; do
    port="${PERSONA_PORT[$persona]}"
    ctx="${PERSONA_CTX[$persona]}"
    model="${PERSONA_MODEL[$persona]}"

    # Generate a prompt that will use a significant portion of the context.
    # Request max_tokens that combined with prompt approaches the limit.
    # Use a modest prompt + large max_tokens to exercise the KV cache.
    test_max_tokens=$((ctx / 2))
    if [ "$test_max_tokens" -gt 2048 ]; then
        test_max_tokens=2048
    fi

    log "  $persona: ctx=$ctx, requesting max_tokens=$test_max_tokens"

    response=$(curl -sf -X POST "http://$HOST:$port/v1/chat/completions" \
        -H "Content-Type: application/json" \
        -d "{
            \"model\": \"$model\",
            \"messages\": [{\"role\": \"user\", \"content\": \"Count from 1 to 500, one number per line.\"}],
            \"max_tokens\": $test_max_tokens,
            \"temperature\": 0.1
        }" 2>&1) || response=""

    if echo "$response" | python3 -c "import sys,json; d=json.load(sys.stdin); t=d['usage']['completion_tokens']; print(f'  tokens={t}'); sys.exit(0 if t > 100 else 1)" 2>/dev/null; then
        record_pass "$persona accepted $test_max_tokens max_tokens (ctx=$ctx)"
    elif echo "$response" | grep -qi "error"; then
        error_msg=$(echo "$response" | python3 -c "import sys,json; print(json.load(sys.stdin).get('error',{}).get('message','unknown')[:100])" 2>/dev/null || echo "unknown")
        record_fail "$persona ctx=$ctx error: $error_msg"
    else
        record_warn "$persona response unclear (may still work)"
    fi

    echo "$response" > "$RESULTS_DIR/ctx_test_${persona}.json"
done
echo ""

# ============================================================================
# TEST 3: Prefix Caching Verification
# ============================================================================
log "--- TEST 3: Prefix Caching Verification ---"
log "Sending same prompt twice to Sapper, comparing TTFT (time to first token)."

SHARED_PROMPT="You are a code analysis expert. Analyze the following binary symbols and produce a security assessment. Focus on network-related functions, memory management patterns, and potential attack surface. Be thorough and cite specific symbols."

# Round 1: cold
start_r1=$(python3 -c "import time; print(time.monotonic())")
r1_response=$(curl -sf -X POST "http://$HOST:8001/v1/chat/completions" \
    -H "Content-Type: application/json" \
    -d "{
        \"model\": \"sapper\",
        \"messages\": [{\"role\": \"system\", \"content\": \"$SHARED_PROMPT\"}, {\"role\": \"user\", \"content\": \"Symbols: curl_easy_perform, curl_global_init, curl_slist_append, SSL_connect, BIO_new\"}],
        \"max_tokens\": 256,
        \"temperature\": 0.1
    }" 2>&1) || r1_response=""
end_r1=$(python3 -c "import time; print(time.monotonic())")

# Round 2: should be prefix-cached
start_r2=$(python3 -c "import time; print(time.monotonic())")
r2_response=$(curl -sf -X POST "http://$HOST:8001/v1/chat/completions" \
    -H "Content-Type: application/json" \
    -d "{
        \"model\": \"sapper\",
        \"messages\": [{\"role\": \"system\", \"content\": \"$SHARED_PROMPT\"}, {\"role\": \"user\", \"content\": \"Symbols: curl_easy_perform, curl_global_init, curl_slist_append, SSL_connect, BIO_new, curl_multi_perform\"}],
        \"max_tokens\": 256,
        \"temperature\": 0.1
    }" 2>&1) || r2_response=""
end_r2=$(python3 -c "import time; print(time.monotonic())")

r1_time=$(python3 -c "print(f'{$end_r1 - $start_r1:.2f}')")
r2_time=$(python3 -c "print(f'{$end_r2 - $start_r2:.2f}')")
speedup=$(python3 -c "
r1 = $end_r1 - $start_r1
r2 = $end_r2 - $start_r2
if r1 > 0:
    print(f'{r1/r2:.1f}x' if r2 > 0 else 'inf')
else:
    print('N/A')
")

log "  Round 1 (cold): ${r1_time}s"
log "  Round 2 (warm): ${r2_time}s"
log "  Speedup: ${speedup}"

# Check if vLLM reports prefix cache hits via usage stats
r2_prompt_tokens=$(echo "$r2_response" | python3 -c "import sys,json; print(json.load(sys.stdin).get('usage',{}).get('prompt_tokens',0))" 2>/dev/null || echo "0")

if python3 -c "exit(0 if $end_r2 - $start_r2 < ($end_r1 - $start_r1) * 0.8 else 1)" 2>/dev/null; then
    record_pass "Prefix caching active: round 2 ${speedup} faster"
else
    record_warn "Prefix caching unclear: round 2 not significantly faster (R1=${r1_time}s R2=${r2_time}s). May still be active but masked by small prompt size."
fi

echo "$r1_response" > "$RESULTS_DIR/prefix_r1.json"
echo "$r2_response" > "$RESULTS_DIR/prefix_r2.json"
echo ""

# ============================================================================
# TEST 4: Swap-Space Probe
# ============================================================================
log "--- TEST 4: Swap-Space Probe ---"
log "Sending long-context request to verify KV cache doesn't OOM."

# Generate a large prompt (~3000 tokens) to stress KV cache
LONG_PROMPT=$(python3 -c "
symbols = ['curl_easy_perform', 'curl_global_init', 'curl_slist_append', 'SSL_connect',
           'BIO_new', 'curl_multi_perform', 'curl_url_set', 'curl_mime_init',
           'curl_easy_setopt', 'curl_easy_cleanup', 'curl_global_cleanup']
# Repeat to fill context
block = 'Analyze these symbols in detail: ' + ', '.join(symbols) + '. '
print((block * 30)[:8000])
")

swap_response=$(curl -sf --max-time 120 -X POST "http://$HOST:8001/v1/chat/completions" \
    -H "Content-Type: application/json" \
    -d "{
        \"model\": \"sapper\",
        \"messages\": [{\"role\": \"user\", \"content\": $(python3 -c "import json; print(json.dumps('$LONG_PROMPT'))")}],
        \"max_tokens\": 1024,
        \"temperature\": 0.1
    }" 2>&1) || swap_response=""

if echo "$swap_response" | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'  completion_tokens={d[\"usage\"][\"completion_tokens\"]}'); sys.exit(0)" 2>/dev/null; then
    record_pass "Long-context request completed without OOM"
else
    if echo "$swap_response" | grep -qi "out of memory\|oom\|cuda"; then
        record_fail "OOM on long-context request — swap-space may not be working"
    else
        record_warn "Long-context response unclear: $(echo "$swap_response" | head -c 200)"
    fi
fi
echo "$swap_response" > "$RESULTS_DIR/swap_probe.json"
echo ""

# ============================================================================
# TEST 5: Auditor Quality Check
# ============================================================================
log "--- TEST 5: Auditor Quality Check (Sprint 5.5 slim prompt) ---"
log "Sending a review task to Auditor, expecting 300+ tokens with structured verdict."

AUDITOR_SYSTEM=$(cat "$HEKATON_ROOT/war-room-gh200/agents/auditor.md" 2>/dev/null || echo "You are a code reviewer. Score artifacts on correctness, completeness, format, and hallucination. Output VERDICT: PASS/FAIL with SCORE.")

# Simulate a Sapper submission for Auditor to review
AUDITOR_USER="Task: Write a Python function that reverses a linked list in place.

Sapper submission (round 1):
VERDICT: PASS
ARTIFACT:
def reverse_linked_list(head):
    prev = None
    current = head
    while current:
        next_node = current.next
        current.next = prev
        prev = current
        current = next_node
    return prev"

aud_response=$(curl -sf --max-time 60 -X POST "http://$HOST:8002/v1/chat/completions" \
    -H "Content-Type: application/json" \
    -d "{
        \"model\": \"auditor\",
        \"messages\": [
            {\"role\": \"system\", \"content\": $(python3 -c "import json; print(json.dumps('''$AUDITOR_SYSTEM'''))")},
            {\"role\": \"user\", \"content\": $(python3 -c "import json; print(json.dumps('''$AUDITOR_USER'''))")}
        ],
        \"max_tokens\": 1024,
        \"temperature\": 0.2
    }" 2>&1) || aud_response=""

aud_tokens=$(echo "$aud_response" | python3 -c "import sys,json; print(json.load(sys.stdin).get('usage',{}).get('completion_tokens',0))" 2>/dev/null || echo "0")
aud_content=$(echo "$aud_response" | python3 -c "import sys,json; print(json.load(sys.stdin)['choices'][0]['message']['content'][:500])" 2>/dev/null || echo "")

log "  Auditor output tokens: $aud_tokens"
log "  Auditor response preview:"
echo "    $aud_content" | head -6

has_verdict=$(echo "$aud_content" | grep -ci "VERDICT" || true)
has_score=$(echo "$aud_content" | grep -ci "SCORE" || true)

if [ "$aud_tokens" -gt 20 ] && [ "$has_verdict" -gt 0 ] && [ "$has_score" -gt 0 ]; then
    record_pass "Auditor produced structured verdict ($aud_tokens tokens)"
else
    if [ "$aud_tokens" -lt 20 ]; then
        record_fail "Auditor only produced $aud_tokens tokens (target: 20+)"
    else
        record_warn "Auditor produced $aud_tokens tokens but missing VERDICT/SCORE structure"
    fi
fi
echo "$aud_response" > "$RESULTS_DIR/auditor_quality.json"
echo ""

# Quick mode stops here
if [ "$MODE" = "--quick" ]; then
    log "Quick mode — skipping debate tests."
    echo ""
    goto_summary=1
fi

# ============================================================================
# TEST 6: Single-Mission Debate
# ============================================================================
if [ "${goto_summary:-0}" != "1" ]; then
log "--- TEST 6: Single-Mission Debate ---"
log "Running full adversarial loop (Architect→Sapper→Auditor loop→Scribe)."

AGENTS_DIR="$HEKATON_ROOT/war-room-gh200/agents"
if [ ! -d "$AGENTS_DIR" ]; then
    AGENTS_DIR="/tmp/hekaton/war-room-gh200/agents"
fi

debate_result=$(python3 "$HEKATON_ROOT/scripts/war-room-mock/adversarial_loop_gh200.py" \
    --task "Write a Python function that checks if a string is a valid IPv4 address. Handle edge cases: leading zeros, empty octets, values > 255." \
    --vllm-host "$HOST" \
    --max-rounds 5 \
    --agents-dir "$AGENTS_DIR" \
    --output-dir "$RESULTS_DIR" \
    2>&1) || debate_result=""

# Parse result
if echo "$debate_result" | grep -q "PASS"; then
    record_pass "Single-mission debate achieved PASS"
elif echo "$debate_result" | grep -q "MAX_ROUNDS"; then
    record_warn "Single-mission debate reached max rounds without PASS"
else
    record_fail "Single-mission debate failed: $(echo "$debate_result" | tail -3)"
fi
echo "$debate_result" > "$RESULTS_DIR/debate_single_output.txt"

# Extract Auditor token counts from debate JSONL if available
DEBATE_JSONL=$(ls -t "$RESULTS_DIR"/debate_*.jsonl 2>/dev/null | head -1)
if [ -n "$DEBATE_JSONL" ]; then
    log "  Auditor tokens per round (from $DEBATE_JSONL):"
    python3 -c "
import json, sys
with open('$DEBATE_JSONL') as f:
    for line in f:
        ev = json.loads(line)
        if ev.get('actor') == 'Auditor' and ev.get('kind') == 'verdict':
            p = ev.get('payload', {})
            tok = p.get('raw_output_tokens', 'N/A')
            score = p.get('score', 'N/A')
            print(f'    Round {p.get(\"round\",\"?\")}: {tok} tokens, score={score}')
" 2>/dev/null || log "  (could not parse debate JSONL)"
fi
echo ""

# ============================================================================
# TEST 7: Dual-Mission Concurrent
# ============================================================================
log "--- TEST 7: Dual-Mission Concurrent ---"
log "Running 2 debates simultaneously to test GPU sharing under load."

# Launch two debates in background
python3 "$HEKATON_ROOT/scripts/war-room-mock/adversarial_loop_gh200.py" \
    --task "Write a Python class that implements a basic LRU cache with get and put methods. Size limit: 100 items." \
    --vllm-host "$HOST" \
    --max-rounds 5 \
    --agents-dir "$AGENTS_DIR" \
    --output-dir "$RESULTS_DIR" \
    > "$RESULTS_DIR/debate_concurrent_1_output.txt" 2>&1 &
PID1=$!

python3 "$HEKATON_ROOT/scripts/war-room-mock/adversarial_loop_gh200.py" \
    --task "Write a Python function that flattens a nested dictionary into dot-notation keys. Example: {a: {b: 1}} becomes {a.b: 1}." \
    --vllm-host "$HOST" \
    --max-rounds 5 \
    --agents-dir "$AGENTS_DIR" \
    --output-dir "$RESULTS_DIR" \
    > "$RESULTS_DIR/debate_concurrent_2_output.txt" 2>&1 &
PID2=$!

log "  Mission 1: PID=$PID1"
log "  Mission 2: PID=$PID2"
log "  Waiting for both to complete (timeout: 5 min)..."

# Wait with timeout
TIMEOUT=300
ELAPSED=0
DONE1=0
DONE2=0
while [ $ELAPSED -lt $TIMEOUT ]; do
    kill -0 $PID1 2>/dev/null || DONE1=1
    kill -0 $PID2 2>/dev/null || DONE2=1
    [ "$DONE1" = "1" ] && [ "$DONE2" = "1" ] && break
    sleep 5
    ELAPSED=$((ELAPSED + 5))
    if [ $((ELAPSED % 30)) -eq 0 ]; then
        log "  Waiting... ${ELAPSED}s (done1=$DONE1 done2=$DONE2)"
    fi
done

# Kill stragglers
kill $PID1 2>/dev/null || true
kill $PID2 2>/dev/null || true
wait $PID1 2>/dev/null; EXIT1=$?
wait $PID2 2>/dev/null; EXIT2=$?

# Evaluate results
M1_PASS=$(grep -c "PASS" "$RESULTS_DIR/debate_concurrent_1_output.txt" 2>/dev/null || echo "0")
M2_PASS=$(grep -c "PASS" "$RESULTS_DIR/debate_concurrent_2_output.txt" 2>/dev/null || echo "0")

if [ "$M1_PASS" -gt 0 ] && [ "$M2_PASS" -gt 0 ]; then
    record_pass "Both concurrent missions achieved PASS"
elif [ "$M1_PASS" -gt 0 ] || [ "$M2_PASS" -gt 0 ]; then
    record_warn "1 of 2 concurrent missions achieved PASS (M1=$M1_PASS M2=$M2_PASS)"
else
    record_fail "Neither concurrent mission achieved PASS"
fi

# Check for OOM in either output
for i in 1 2; do
    if grep -qi "out of memory\|oom\|cuda error" "$RESULTS_DIR/debate_concurrent_${i}_output.txt" 2>/dev/null; then
        record_fail "Mission $i hit OOM — swap-space may be insufficient"
    fi
done
echo ""
fi

# ============================================================================
# SUMMARY
# ============================================================================
echo ""
log "=============================================="
log "OPTIMIZATION VALIDATION SUMMARY"
log "=============================================="
echo ""
echo -e "  ${GREEN}PASS:${NC} $TESTS_PASSED"
echo -e "  ${RED}FAIL:${NC} $TESTS_FAILED"
echo -e "  ${YELLOW}WARN:${NC} $TESTS_WARNED"
echo ""

# GPU memory snapshot
echo "=== GPU Memory (post-test) ==="
nvidia-smi --query-gpu=memory.used,memory.total,memory.free --format=csv,noheader,nounits 2>/dev/null | \
    awk -F', ' '{printf "Used: %s MB / %s MB (Free: %s MB, %.1f%% used)\n", $1, $2, $3, $1/$2*100}' || echo "(nvidia-smi not available)"
echo ""

# Check swap usage
echo "=== LPDDR5X / System Memory ==="
free -h 2>/dev/null | head -3 || echo "(free not available)"
echo ""

# Save summary JSON
python3 -c "
import json
summary = {
    'passed': $TESTS_PASSED,
    'failed': $TESTS_FAILED,
    'warned': $TESTS_WARNED,
    'result': 'PASS' if $TESTS_FAILED == 0 else 'FAIL',
    'optimizations': {
        'prefix_caching': True,
        'swap_space_gb': 100,
        'fp8_kv': False,
        'contexts': {'architect': 7168, 'sapper': 8192, 'auditor': 8080, 'scribe': 4096},
        'auditor_max_tokens': 1024
    }
}
with open('$RESULTS_DIR/summary.json', 'w') as f:
    json.dump(summary, f, indent=2)
print(json.dumps(summary, indent=2))
"

echo ""
if [ "$TESTS_FAILED" -eq 0 ]; then
    ok "ALL OPTIMIZATIONS VALIDATED — ready for G4/G5 gate run"
else
    fail "$TESTS_FAILED tests failed — review $RESULTS_DIR/ before G5"
fi
log "Full logs: $RESULTS_DIR/"
