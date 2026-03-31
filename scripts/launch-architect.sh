#!/usr/bin/env bash
# Quick script to launch just the architect model on GH200
set -euo pipefail
GH200_IP="${1:-192.222.50.201}"
SSH_OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10"
CTX="${HEKATON_CTX_LEN:-7168}"

echo "Removing old architect container..."
ssh $SSH_OPTS ubuntu@$GH200_IP "docker rm -f vllm-architect 2>/dev/null || true"

echo "Launching architect (70B, util=0.44, ctx=$CTX, enforce-eager)..."
ssh $SSH_OPTS ubuntu@$GH200_IP "docker run -d \
    --name vllm-architect \
    --gpus all \
    -p 8000:8000 \
    --ipc=host \
    vllm/vllm-openai:latest \
    --model ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4 \
    --served-model-name architect \
    --quantization awq \
    --gpu-memory-utilization 0.44 \
    --max-model-len $CTX \
    --enforce-eager \
    --trust-remote-code \
    --dtype float16"

echo "Waiting for architect health (max 300s)..."
elapsed=0
while [ $elapsed -lt 300 ]; do
    if ssh $SSH_OPTS ubuntu@$GH200_IP "curl -sf http://localhost:8000/health" &>/dev/null; then
        echo "[✓] architect healthy after ${elapsed}s"
        ssh $SSH_OPTS ubuntu@$GH200_IP "nvidia-smi --query-gpu=memory.used,memory.total,memory.free --format=csv,noheader"
        exit 0
    fi
    sleep 5
    elapsed=$((elapsed + 5))
    [ $((elapsed % 30)) -eq 0 ] && echo "  Still waiting... ${elapsed}s / 300s"
done
echo "[✗] architect failed after 300s"
ssh $SSH_OPTS ubuntu@$GH200_IP "docker logs vllm-architect 2>&1 | grep -E 'Error|error|memory' | tail -5"
exit 1
