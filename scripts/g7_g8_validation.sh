#!/usr/bin/env bash
# G7+G8 Combined Validation Script
# Run AFTER gh200-deploy.sh has launched all models
# Usage: g7_g8_validation.sh <GH200_IP>
set -euo pipefail

GH200_IP="${1:?Usage: $0 <GH200_IP>}"
REMOTE_BASE="/home/ubuntu/hekaton"
SSH="ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 ubuntu@$GH200_IP"
SCP="scp -o StrictHostKeyChecking=no"

echo "=== G7+G8 Combined Validation ==="
echo "GH200: $GH200_IP"
echo "Started: $(date -u +%Y-%m-%dT%H:%M:%SZ)"

# Phase 1: G7 Memory Missions (5 missions with memory enabled)
echo ""
echo "=== PHASE 1: G7 Memory Missions ==="
# Run 5 diverse missions with WITH_MEMORY=1
GOALS=("Build a Python REST API with Flask"
       "Build a calculator with pytest tests"
       "Build a Node.js Express server"
       "Build a Python CLI tool with argparse"
       "Build a Flask API with authentication")
LANGS=(python python node python python)
for i in 1 2 3 4 5; do
    echo "  Mission $i/5: ${GOALS[$((i-1))]}"
    $SSH "cd $REMOTE_BASE && WITH_MEMORY=1 python3 scripts/war-room-mock/adversarial_loop_gh200.py \
      --goal '${GOALS[$((i-1))]}' --language ${LANGS[$((i-1))]} \
      --vllm-host localhost --prompt-engine \
      --max-rounds 5 --output-dir results/g7/" 2>&1 | tail -5
done

# Phase 2: Sprint 12 Game Batch Retest (5 games)
echo ""
echo "=== PHASE 2: Sprint 12 Game Batch Retest ==="
GAMES=("Build a tower defense game"
       "Build a debate arena game"
       "Build a dungeon crawler game"
       "Build a code heist puzzle game"
       "Build a swarm command RTS game")
for i in 1 2 3 4 5; do
    echo "  Game $i/5: ${GAMES[$((i-1))]}"
    $SSH "cd $REMOTE_BASE && python3 scripts/war-room-mock/adversarial_loop_gh200.py \
      --goal '${GAMES[$((i-1))]}' --language node \
      --vllm-host localhost --prompt-engine \
      --max-rounds 5 --output-dir results/g8_games/" 2>&1 | tail -5
done

# Phase 3: G8 Router A/B (5 missions: 5 with router, compare to Phase 1 without)
echo ""
echo "=== PHASE 3: G8 Router Validation ==="
echo "  (Same goals as Phase 1, with --router flag)"
for i in 1 2 3 4 5; do
    echo "  Router mission $i/5: ${GOALS[$((i-1))]}"
    $SSH "cd $REMOTE_BASE && python3 scripts/war-room-mock/adversarial_loop_gh200.py \
      --goal '${GOALS[$((i-1))]}' --language ${LANGS[$((i-1))]} \
      --vllm-host localhost --prompt-engine --router \
      --max-rounds 5 --output-dir results/g8_router/" 2>&1 | tail -5
done

# Collect results
echo ""
echo "=== COLLECTING RESULTS ==="
mkdir -p results/g7 results/g8_games results/g8_router
$SCP -r "ubuntu@$GH200_IP:$REMOTE_BASE/results/g7/" results/
$SCP -r "ubuntu@$GH200_IP:$REMOTE_BASE/results/g8_games/" results/
$SCP -r "ubuntu@$GH200_IP:$REMOTE_BASE/results/g8_router/" results/

echo ""
echo "=== VALIDATION COMPLETE ==="
echo "Results in: results/g7/, results/g8_games/, results/g8_router/"
echo "Next: /hekaton-gate review g7, /hekaton-gate review g8"
