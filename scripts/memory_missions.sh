#!/bin/bash
# HEKATON G7 Memory Missions — run 5 missions WITH memory enabled
# Compares against the 18 seeded episodes to test retrieval quality
#
# Usage: ./memory_missions.sh [vllm_host]

set -e
cd /home/ubuntu/hekaton 2>/dev/null || cd /tmp/hekaton

VLLM_HOST="${1:-localhost}"
DB_URL="postgresql://hekaton:hekaton_dev_2026@127.0.0.1:5470/hekaton"

# Sprint 11: 8K context across all personas
export HEKATON_MAX_TOKENS=4096
export HEKATON_SAPPER_CTX=8192
export HEKATON_ARCHITECT_CTX=8192
export HEKATON_AUDITOR_CTX=8192
export HEKATON_SCRIBE_CTX=8192
export HEKATON_TIMEOUT=300
export HEKATON_QUEUE_TIMEOUT=300
export HEKATON_DB_URL="$DB_URL"

# 5 diverse tasks to test memory retrieval across target types
TASKS=(
    "Build a Python Flask REST API with user authentication (JWT), CRUD endpoints for a 'notes' resource, input validation, and pytest tests. Include a Dockerfile."
    "Build a Node.js Express API with SQLite database, health endpoint, CRUD for 'tasks' resource, error handling middleware, and mocha tests."
    "Build a Python CLI tool that analyzes CSV files: reads CSV, computes statistics (mean, median, mode per column), outputs JSON summary. Include argparse and unit tests."
    "Build a static HTML/CSS/JS dashboard that displays mock metrics: response time chart (Chart.js), uptime percentage, error count table. Responsive layout."
    "Build a Python FastAPI microservice with WebSocket support for real-time notifications, REST endpoints for message CRUD, and integration tests."
)

NAMES=(flask-auth-api express-tasks-api csv-analyzer metrics-dashboard fastapi-websocket)

echo "=== HEKATON G7 MEMORY MISSIONS (5 tasks, WITH_MEMORY=1) ==="
echo "Host: $VLLM_HOST"
echo "DB: $DB_URL"
echo ""

# Query current memory state
python3 -c "
import psycopg2
conn = psycopg2.connect('$DB_URL')
cur = conn.cursor()
cur.execute('SELECT count(*) FROM memory_episodes')
episodes = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM memory_knowledge_facts')
facts = cur.fetchone()[0]
print(f'  Pre-mission memory: {episodes} episodes, {facts} facts')
conn.close()
" 2>/dev/null || echo "  (could not query pre-mission memory state)"

echo ""

PASS_COUNT=0
TOTAL=0

for i in 0 1 2 3 4; do
    TASK="${TASKS[$i]}"
    NAME="${NAMES[$i]}"
    TOTAL=$((TOTAL + 1))

    # Clean workspace
    rm -rf /workspace/WR-* 2>/dev/null
    mkdir -p /workspace

    echo "=========================================="
    echo "Mission $((i+1))/5: $NAME (WITH_MEMORY=1)"
    echo "=========================================="

    # Run with memory enabled
    RESULT=$(python3 scripts/war-room-mock/adversarial_loop_gh200.py \
        --task "$TASK" \
        --vllm-host "$VLLM_HOST" \
        --gate g2 \
        --max-rounds 5 \
        --language python \
        --db-url "$DB_URL" \
        2>&1)

    # Extract verdict
    VERDICT=$(echo "$RESULT" | grep -oP '(?<=Verdict:\s)(PASS|FAIL)' | tail -1)
    SCORE=$(echo "$RESULT" | grep -oP 'Score:\s*[\d.]+' | tail -1)
    ROUNDS=$(echo "$RESULT" | grep -oP 'Rounds:\s*\d+' | tail -1)
    MEMORY_LINE=$(echo "$RESULT" | grep "Memory:" | head -1)

    if [ "$VERDICT" = "PASS" ]; then
        PASS_COUNT=$((PASS_COUNT + 1))
    fi

    echo "  Verdict: ${VERDICT:-UNKNOWN}  $SCORE  $ROUNDS"
    echo "  $MEMORY_LINE"

    # Save full log
    echo "$RESULT" > "/tmp/hekaton-memory-${NAME}.log"

    # Collect output
    WR_DIR=$(find /workspace -maxdepth 1 -name "WR-*" -type d 2>/dev/null | head -1)
    if [ -n "$WR_DIR" ]; then
        FILE_COUNT=$(find "$WR_DIR" -type f | wc -l)
        echo "  Files: $FILE_COUNT"
    fi
    echo ""
done

echo "=== G7 MEMORY MISSIONS COMPLETE ==="
echo "Pass rate: $PASS_COUNT/$TOTAL ($(( PASS_COUNT * 100 / TOTAL ))%)"
echo ""

# Query post-mission memory state
python3 -c "
import psycopg2
conn = psycopg2.connect('$DB_URL')
cur = conn.cursor()
cur.execute('SELECT count(*) FROM memory_episodes')
episodes = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM memory_knowledge_facts')
facts = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM missions')
missions = cur.fetchone()[0]
print(f'  Post-mission memory: {episodes} episodes, {facts} facts, {missions} total missions')
conn.close()
" 2>/dev/null || echo "  (could not query post-mission memory state)"
