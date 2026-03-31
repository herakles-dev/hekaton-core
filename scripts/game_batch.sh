#!/bin/bash
# HEKATON Game Build Batch — run 5 Hekaton-themed browser games on GH200
#
# Each game spec is a full design document in config/game-specs/*.md
# The War Room reads the spec as its task and builds multi-file projects.
#
# Usage: ./game_batch.sh [vllm_host]
#
# After completion, game projects are in results/games/<name>/
# SCP to local machine and open index.html in browser.

set -e
cd "${HEKATON_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"

VLLM_HOST="${1:-localhost}"
SPECS_DIR="config/game-specs"
GAMES_OUT="results/games"
mkdir -p "$GAMES_OUT"

# Game builds need more output tokens than default 1024 (APIs/CLIs).
# 4096 output tokens ≈ 16KB of code — enough for 10-14 file game projects.
export HEKATON_MAX_TOKENS=4096

# Sapper context must handle: ~1800 system prompt + ~700 game spec + ~500 feedback + 4096 output = ~7100
# At max_model_len=8192, this leaves ~1100 tokens of headroom — tight but sufficient.
# Sprint 11: LPDDR5X offload enables 8K context across all personas (validated)
export HEKATON_SAPPER_CTX=8192
export HEKATON_ARCHITECT_CTX=8192
export HEKATON_AUDITOR_CTX=8192
export HEKATON_SCRIBE_CTX=8192

SPECS=(
    "01-war-room-td.md"
    "02-debate-arena.md"
    "03-neural-dungeon.md"
    "04-swarm-command.md"
    "05-code-heist.md"
)

NAMES=(war-room-td debate-arena neural-dungeon swarm-command code-heist)

echo "=== HEKATON GAME BUILD BATCH (5 games) ==="
echo "Host: $VLLM_HOST"
echo "Specs: $SPECS_DIR"
echo "Output: $GAMES_OUT"
echo ""

for i in 0 1 2 3 4; do
    SPEC_FILE="$SPECS_DIR/${SPECS[$i]}"
    GAME_NAME="${NAMES[$i]}"

    if [ ! -f "$SPEC_FILE" ]; then
        echo "ERROR: $SPEC_FILE not found"
        continue
    fi

    # Read full spec as the task
    TASK=$(cat "$SPEC_FILE")

    # Clean workspace for this mission
    rm -rf /workspace/WR-* 2>/dev/null

    echo "=========================================="
    echo "Game $((i+1))/5: $GAME_NAME"
    echo "Spec: $SPEC_FILE ($(wc -l < "$SPEC_FILE") lines)"
    echo "=========================================="

    python3 scripts/war-room-mock/adversarial_loop_gh200.py \
        --task "$TASK" \
        --vllm-host "$VLLM_HOST" \
        --gate g2 \
        --max-rounds 5 \
        --language node \
        2>&1 | tee "/tmp/hekaton-game-${GAME_NAME}.log" \
        | grep -E "Verdict|Rounds|Debate:|Total:|tokens|PASS|FAIL|Score" | head -10

    # Collect the built project files
    WR_DIR=$(find /workspace -maxdepth 1 -name "WR-*" -type d 2>/dev/null | head -1)
    if [ -n "$WR_DIR" ]; then
        GAME_OUT="$GAMES_OUT/$GAME_NAME"
        rm -rf "$GAME_OUT"
        cp -r "$WR_DIR" "$GAME_OUT"

        FILE_COUNT=$(find "$GAME_OUT" -type f \( -name "*.html" -o -name "*.css" -o -name "*.js" \) | wc -l)
        TOTAL_SIZE=$(du -sh "$GAME_OUT" 2>/dev/null | cut -f1)
        echo ""
        echo "  Output: $GAME_OUT"
        echo "  Files: $FILE_COUNT web files, $TOTAL_SIZE total"
        find "$GAME_OUT" -type f \( -name "*.html" -o -name "*.css" -o -name "*.js" \) | sort | while read f; do
            echo "    $(basename "$f") ($(wc -c < "$f") bytes)"
        done
    else
        echo "  -> No workspace output produced"
    fi
    echo ""
done

echo "=== GAME BATCH COMPLETE ==="
echo ""
echo "Built games:"
for name in "${NAMES[@]}"; do
    DIR="$GAMES_OUT/$name"
    if [ -d "$DIR" ] && [ -f "$DIR/index.html" ]; then
        echo "  [BUILT] $name/ ($(find "$DIR" -type f | wc -l) files)"
    else
        echo "  [MISS]  $name/"
    fi
done
echo ""
echo "To play locally:"
echo "  scp -r ubuntu@GH200_IP:$PROJECT_ROOT/results/games/ $PROJECT_ROOT-games/"
echo "  cd $PROJECT_ROOT-games && python3 -m http.server 8888"
echo "  Open http://localhost:8888 in browser"
