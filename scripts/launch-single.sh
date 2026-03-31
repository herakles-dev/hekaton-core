#!/usr/bin/env bash
# Launch a single War Room persona on GH200
set -euo pipefail
GH200_IP="${1:-192.222.50.201}"
PERSONA="${2:?Usage: launch-single.sh <IP> <persona> [ctx] [util]}"
CTX="${3:-4096}"
SSH_OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10"

# Formation selection: HEKATON_FORMATION=precision-strike for Formation A (Sprint 23)
if [ "${HEKATON_FORMATION:-default}" = "precision-strike" ]; then
  declare -A MODEL_MAP=(
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002"
    [sapper]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8001"
    [architect]="stelterlab/phi-4-AWQ|0.12|8000"
  )
elif [ "${HEKATON_FORMATION:-default}" = "precision-strike-qwen3" ]; then
  declare -A MODEL_MAP=(
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002"
    [sapper]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8001"
    [architect]="Qwen/Qwen3-8B-AWQ|0.08|8000"
  )
else
  declare -A MODEL_MAP=(
    [scribe]="Qwen/Qwen2.5-7B-Instruct-AWQ|0.10|8003"
    [auditor]="Qwen/Qwen2.5-Coder-14B-Instruct-AWQ|0.14|8002"
    [sapper]="Qwen/Qwen2.5-Coder-32B-Instruct-AWQ|0.24|8001"
    [architect]="ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4|0.44|8000"
  )
fi

IFS='|' read -r MODEL UTIL PORT <<< "${MODEL_MAP[$PERSONA]}"
UTIL="${4:-$UTIL}"

echo "Stopping $PERSONA..."
ssh $SSH_OPTS ubuntu@$GH200_IP "docker rm -f vllm-$PERSONA 2>/dev/null || true"

echo "Launching $PERSONA ($MODEL, util=$UTIL, ctx=$CTX)..."
ssh $SSH_OPTS ubuntu@$GH200_IP "docker run -d \
    --name vllm-$PERSONA \
    --gpus all \
    -p $PORT:8000 \
    --ipc=host \
    vllm/vllm-openai:latest \
    --model $MODEL \
    --served-model-name $PERSONA \
    --quantization awq \
    --gpu-memory-utilization $UTIL \
    --max-model-len $CTX \
    --enforce-eager \
    --trust-remote-code \
    --dtype float16"

echo "Waiting for health (max 300s)..."
elapsed=0
while [ $elapsed -lt 300 ]; do
    if ssh $SSH_OPTS ubuntu@$GH200_IP "curl -sf http://localhost:$PORT/health" &>/dev/null; then
        echo "[OK] $PERSONA healthy after ${elapsed}s"
        ssh $SSH_OPTS ubuntu@$GH200_IP "nvidia-smi --query-gpu=memory.used,memory.total,memory.free --format=csv,noheader"
        exit 0
    fi
    sleep 5
    elapsed=$((elapsed + 5))
    [ $((elapsed % 30)) -eq 0 ] && echo "  Waiting... ${elapsed}s"
done
echo "[FAIL] $PERSONA not healthy after 300s"
ssh $SSH_OPTS ubuntu@$GH200_IP "docker logs vllm-$PERSONA 2>&1 | grep -E 'Error|error|memory' | tail -5"
exit 1
