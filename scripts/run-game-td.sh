#!/bin/bash
# Run a single game build: War Room Tower Defense
set -e
cd /home/ubuntu/hekaton

export HEKATON_MAX_TOKENS=4096
# Sprint 11: LPDDR5X offload enables 8K context (validated on GH200)
export HEKATON_SAPPER_CTX=8192
export HEKATON_ARCHITECT_CTX=8192
export HEKATON_AUDITOR_CTX=8192
export HEKATON_SCRIBE_CTX=8192

rm -rf /workspace/WR-* 2>/dev/null

TASK=$(cat config/game-specs/01-war-room-td.md)

echo "=== GAME BUILD: War Room Tower Defense ==="
echo "Spec: $(wc -w < config/game-specs/01-war-room-td.md) words"
echo ""

python3 scripts/war-room-mock/adversarial_loop_gh200.py \
  --task "$TASK" \
  --vllm-host localhost \
  --gate g2 \
  --max-rounds 5 \
  --language node

echo ""
echo "=== OUTPUT FILES ==="
find /workspace -type f \( -name "*.html" -o -name "*.css" -o -name "*.js" -o -name "*.json" \) 2>/dev/null | sort
