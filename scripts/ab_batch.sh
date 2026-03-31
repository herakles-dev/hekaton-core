#!/bin/bash
# Sprint 10 A/B batch runner
# Usage: ./ab_batch.sh [v1|v2]

set -e
cd /home/ubuntu/hekaton

MODE="${1:-v2}"
PE_FLAG=""
if [ "$MODE" = "v1" ]; then
    PE_FLAG="--no-prompt-engine"
fi

export HEKATON_ARCHITECT_CTX=2048
export HEKATON_SAPPER_CTX=4096
export HEKATON_AUDITOR_CTX=4096
export HEKATON_SCRIBE_CTX=2048

TASKS=(
    "Write a Python function to compute Fibonacci numbers."
    "Write a Python function to find the GCD of two numbers."
    "Write a Python stack class with push pop and peek."
    "Write a Python binary search function."
    "Write a Python function to flatten nested lists."
)

echo "=== $MODE BATCH (5 missions) ==="
echo ""

for i in 0 1 2 3 4; do
    rm -rf /workspace/WR-* 2>/dev/null
    echo "--- Mission $((i+1))/5: ${TASKS[$i]} ---"
    python3 scripts/war-room-mock/adversarial_loop_gh200.py \
        --task "${TASKS[$i]}" \
        --vllm-host localhost \
        --gate g2 \
        --max-rounds 3 \
        $PE_FLAG 2>&1 \
        | grep -E "Verdict|Rounds|Debate:|Total:|GATE G2:|tokens" | head -8
    echo ""
done

echo "=== $MODE BATCH COMPLETE ==="
