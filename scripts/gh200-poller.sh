#!/usr/bin/env bash
# GH200 Auto-Deploy Poller — Lambda Labs primary, Vultr/RunPod backup
# Usage: gh200-poller.sh [--lambda-only]
set -o pipefail

LOG="${HEKATON_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}/scripts/gh200-poller.log"
INTERVAL=${HEKATON_POLLER_INTERVAL:-5}
MAX_SECONDS=${HEKATON_POLLER_MAX:-900}   # default 15 min; override with env var
LAMBDA_ONLY=false
[[ "${1:-}" == "--lambda-only" ]] && LAMBDA_ONLY=true
START_EPOCH=$(date +%s)

log() { echo "[$(date +%H:%M:%S)] $*" >> "$LOG"; }

cp .env.example .env && source .env  # see .env.example
log "Started. lambda-only=$LAMBDA_ONLY interval=${INTERVAL}s max=${MAX_SECONDS}s"

CHECK=0
while true; do
    ELAPSED=$(( $(date +%s) - START_EPOCH ))
    if [ "$ELAPSED" -ge "$MAX_SECONDS" ]; then
        log "Timer expired after ${ELAPSED}s (${MAX_SECONDS}s max). Exiting."
        exit 2
    fi
    CHECK=$((CHECK + 1))
    V="-" R="-" L="?"

    # --- LAMBDA (always checked) ---
    if [ -n "${LAMBDA_API_KEY:-}" ]; then
        # Note: Python's sys.exit(0) closes stdin early, giving curl SIGPIPE (exit 141).
        # With set -o pipefail that would trigger || echo "err" even on success.
        # Fix: capture full JSON first, then pipe to Python (no broken-pipe race).
        LAMBDA_JSON=$(curl -s --max-time 8 -u "$LAMBDA_API_KEY:" \
          "https://cloud.lambdalabs.com/api/v1/instance-types" 2>/dev/null)
        L=$(echo "$LAMBDA_JSON" | python3 -c "import json,sys
try:
    found = False
    for k,v in json.load(sys.stdin).get('data',{}).items():
        if 'gh200' in k.lower() and v.get('regions_with_capacity_available'):
            found = True; break
    print('YES' if found else 'no')
except Exception: print('err')" 2>/dev/null)
        if [ "$L" = "YES" ]; then
            log "!!! LAMBDA GH200 FOUND — deploying"
            REGION=$(echo "$LAMBDA_JSON" | python3 -c "import json,sys
for k,v in json.load(sys.stdin).get('data',{}).items():
    if 'gh200' in k.lower():
        r=v.get('regions_with_capacity_available',[])
        if r: print(r[0]['name']); break" 2>/dev/null)
            RESULT=$(curl -s -u "$LAMBDA_API_KEY:" \
              -X POST "https://cloud.lambdalabs.com/api/v1/instance-operations/launch" \
              -H "Content-Type: application/json" \
              -d "{\"region_name\":\"$REGION\",\"instance_type_name\":\"gpu_1x_gh200\",\"ssh_key_names\":[\"${SSH_KEY_NAME:?Set SSH_KEY_NAME in .env}\"],\"name\":\"hekaton-gh200\"}")
            log "Lambda result: $RESULT"
            ID=$(echo "$RESULT" | python3 -c "import json,sys; ids=json.load(sys.stdin).get('data',{}).get('instance_ids',[]); print(ids[0] if ids else 'FAILED')" 2>/dev/null)
            if [ "$ID" != "FAILED" ] && [ -n "$ID" ]; then
                log "SUCCESS! Lambda GH200 deployed: $ID in $REGION"
                exit 0
            else
                log "Deploy failed. Retrying next cycle."
            fi
        fi
    fi

    if [ "$LAMBDA_ONLY" = "false" ]; then
        # --- VULTR (backup) ---
        if [ -n "${VULTR_API_KEY:-}" ]; then
            V=$(curl -s --max-time 8 "https://api.vultr.com/v2/regions/atl/availability" \
              -H "Authorization: Bearer $VULTR_API_KEY" 2>/dev/null \
              | python3 -c "import json,sys
try:
    p=json.load(sys.stdin).get('available_plans',[])
    print('YES' if any('gh200' in x.lower() for x in p) else 'no')
except Exception: print('err')" 2>/dev/null || echo "err")
            if [ "$V" = "YES" ]; then
                log "!!! VULTR GH200 FOUND (needs $50 deposit to deploy)"
            fi
        fi

        # --- RUNPOD (backup) ---
        if [ -n "${RUNPOD_API_KEY:-}" ]; then
            R=$(curl -s --max-time 8 "https://api.runpod.io/graphql?api_key=$RUNPOD_API_KEY" \
              -H "Content-Type: application/json" \
              -d '{"query":"{ gpuTypes { id displayName secureCloud communityCloud } }"}' 2>/dev/null \
              | python3 -c "import json,sys
try:
    found = False
    for g in json.load(sys.stdin).get('data',{}).get('gpuTypes',[]):
        if 'gh200' in (g.get('displayName','')+g.get('id','')).lower():
            if g.get('secureCloud') or g.get('communityCloud'):
                found = True; break
    print('YES' if found else 'no')
except Exception: print('err')" 2>/dev/null || echo "err")
            if [ "$R" = "YES" ]; then
                log "!!! RUNPOD GH200 FOUND"
            fi
        fi
    fi

    log "#$CHECK L=$L V=$V R=$R"
    sleep $INTERVAL
done
