#!/usr/bin/env bash
# Re-launch Auditor (0.14, ctx 8000) + Architect (0.44, ctx 7168)
# Total util: 0.10 + 0.14 + 0.24 + 0.44 = 0.92 (same as G3)
set -euo pipefail

GH200_IP="${1:-192.222.50.211}"
SSH="ssh -o StrictHostKeyChecking=no ubuntu@$GH200_IP"

echo "[$(date +%H:%M:%S)] Removing failed containers..."
$SSH "docker rm -f vllm-auditor vllm-architect 2>/dev/null || true"

echo "[$(date +%H:%M:%S)] Re-launching Auditor (14B, util=0.14, ctx=8000)..."
$SSH "docker run -d --name vllm-auditor --gpus all -p 8002:8000 --ipc=host --memory=0 --shm-size=64g \
  vllm/vllm-openai:latest \
  --model Qwen/Qwen2.5-Coder-14B-Instruct-AWQ --served-model-name auditor \
  --quantization awq --gpu-memory-utilization 0.14 --max-model-len 8000 \
  --enforce-eager --trust-remote-code --dtype float16 \
  --enable-prefix-caching --swap-space 200"

echo "Waiting for Auditor health..."
while ! $SSH "curl -sf http://localhost:8002/health" 2>/dev/null; do sleep 5; done
echo "[$(date +%H:%M:%S)] ✓ Auditor healthy"

echo "[$(date +%H:%M:%S)] Launching Architect (70B, util=0.44, ctx=7168)..."
$SSH "docker run -d --name vllm-architect --gpus all -p 8000:8000 --ipc=host --memory=0 --shm-size=64g \
  -e PYTORCH_ALLOC_CONF=expandable_segments:True \
  vllm/vllm-openai:latest \
  --model ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4 --served-model-name architect \
  --quantization awq --gpu-memory-utilization 0.44 --max-model-len 7168 \
  --enforce-eager --trust-remote-code --dtype float16 \
  --enable-prefix-caching --swap-space 200"

echo "[$(date +%H:%M:%S)] Waiting for Architect health (70B, ~2-3 min)..."
TRIES=0
while ! $SSH "curl -sf http://localhost:8000/health" 2>/dev/null; do
  sleep 5; TRIES=$((TRIES+1))
  [ $((TRIES % 12)) -eq 0 ] && echo "  Still loading... $((TRIES*5))s"
  [ $TRIES -gt 120 ] && echo "TIMEOUT" && exit 1
done
echo "[$(date +%H:%M:%S)] ✓ Architect healthy"

echo ""
echo "=== ALL 4 MODELS ==="
for p in 8003 8002 8001 8000; do
  echo -n "Port $p: "; $SSH "curl -sf http://localhost:$p/health" 2>/dev/null && echo "UP" || echo "DOWN"
done
$SSH "nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits" | \
  awk -F', ' '{printf "GPU: %s / %s MB (%.1f%%)\n", $1, $2, $1/$2*100}'
