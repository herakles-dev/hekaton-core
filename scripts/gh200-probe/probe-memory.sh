#!/usr/bin/env bash
# probe-memory.sh — Memory availability and CUDA placement verification (shell portion)
#
# Reports HBM3e and LPDDR5X totals from system interfaces, then invokes the
# compiled CUDA binary (probe-memory) for placement verification.
#
# Output: JSON to stdout
# Exit 0 = all checks pass, exit 1 = checks failed

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${SCRIPT_DIR}/bin"

# ---- Helpers ---------------------------------------------------------------

log() { echo "[probe-memory] $*" >&2; }

# ---- Check prerequisites ---------------------------------------------------

if ! command -v nvidia-smi &>/dev/null; then
    log "ERROR: nvidia-smi not found"
    printf '{"probe":"memory","status":"error","error":"nvidia-smi not found"}\n'
    exit 1
fi

# ---- HBM3e (GPU memory) ---------------------------------------------------

GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
HBM3E_TOTAL_MIB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
HBM3E_FREE_MIB=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
HBM3E_USED_MIB=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")

HBM3E_TOTAL_GB=$(echo "scale=2; ${HBM3E_TOTAL_MIB} / 1024" | bc 2>/dev/null || echo "0")
HBM3E_FREE_GB=$(echo "scale=2; ${HBM3E_FREE_MIB} / 1024" | bc 2>/dev/null || echo "0")

IS_GH200=false
HBM3E_EXPECTED_GB=96
if echo "${GPU_NAME}" | grep -qi "GH200"; then
    IS_GH200=true
fi

log "HBM3e: ${HBM3E_TOTAL_GB} GB total, ${HBM3E_FREE_GB} GB free"

# ---- LPDDR5X (CPU memory) -------------------------------------------------

LPDDR5X_TOTAL_GB=0
LPDDR5X_FREE_GB=0
LPDDR5X_TOTAL_KB=0
LPDDR5X_FREE_KB=0

if [[ -f /proc/meminfo ]]; then
    LPDDR5X_TOTAL_KB=$(grep MemTotal /proc/meminfo | awk '{print $2}')
    LPDDR5X_FREE_KB=$(grep MemAvailable /proc/meminfo | awk '{print $2}')
    LPDDR5X_TOTAL_GB=$(echo "scale=2; ${LPDDR5X_TOTAL_KB} / 1048576" | bc 2>/dev/null || echo "0")
    LPDDR5X_FREE_GB=$(echo "scale=2; ${LPDDR5X_FREE_KB} / 1048576" | bc 2>/dev/null || echo "0")
    log "LPDDR5X: ${LPDDR5X_TOTAL_GB} GB total, ${LPDDR5X_FREE_GB} GB free"
else
    log "WARNING: /proc/meminfo not available"
fi

# ---- Threshold checks (shell-side) ----------------------------------------

# HBM3e threshold: must have >= 90 GB total (some overhead expected)
HBM3E_PASS=false
HBM3E_THRESHOLD=90  # GB
if (( $(echo "${HBM3E_TOTAL_GB} >= ${HBM3E_THRESHOLD}" | bc -l 2>/dev/null || echo 0) )); then
    HBM3E_PASS=true
fi

# LPDDR5X threshold: must have >= 400 GB total on GH200
LPDDR5X_PASS=false
LPDDR5X_THRESHOLD=400  # GB
if [[ "${IS_GH200}" == "true" ]]; then
    if (( $(echo "${LPDDR5X_TOTAL_GB} >= ${LPDDR5X_THRESHOLD}" | bc -l 2>/dev/null || echo 0) )); then
        LPDDR5X_PASS=true
    fi
else
    log "Not GH200 — skipping LPDDR5X threshold check"
    LPDDR5X_PASS=true  # Non-GH200: pass trivially, bandwidth test not meaningful
fi

log "HBM3e pass (>= ${HBM3E_THRESHOLD} GB): ${HBM3E_PASS}"
log "LPDDR5X pass (>= ${LPDDR5X_THRESHOLD} GB): ${LPDDR5X_PASS}"

# ---- CUDA placement binary ------------------------------------------------

CUDA_PLACEMENT_JSON='{"skipped": true, "reason": "binary not compiled"}'
CUDA_PLACEMENT_EXIT=0
PLACEMENT_WORKS=false

PROBE_BIN="${BIN_DIR}/probe-memory"
if [[ -x "${PROBE_BIN}" ]]; then
    log "Running CUDA placement probe..."
    CUDA_OUTPUT=$("${PROBE_BIN}" 2>&1) || CUDA_PLACEMENT_EXIT=$?
    if [[ ${CUDA_PLACEMENT_EXIT} -eq 0 ]]; then
        CUDA_PLACEMENT_JSON="${CUDA_OUTPUT}"
        # Extract placement_works from the binary's JSON output
        PLACEMENT_WORKS=$(echo "${CUDA_OUTPUT}" | python3 -c "import sys,json; d=json.load(sys.stdin); print(str(d.get('placement_works',False)).lower())" 2>/dev/null || echo "false")
        log "CUDA placement probe: placement_works=${PLACEMENT_WORKS}"
    else
        CUDA_PLACEMENT_JSON="{\"skipped\": false, \"error\": \"binary exited ${CUDA_PLACEMENT_EXIT}\", \"raw\": $(python3 -c "import sys,json; print(json.dumps(sys.stdin.read()))" <<< "${CUDA_OUTPUT}" 2>/dev/null || echo '""')}"
        log "CUDA placement probe failed (exit ${CUDA_PLACEMENT_EXIT})"
    fi
else
    log "CUDA binary not found at ${PROBE_BIN} — run compile.sh first"
    if [[ "${IS_GH200}" == "true" ]]; then
        log "ERROR: On GH200, CUDA placement test is required"
        CUDA_PLACEMENT_EXIT=1
    fi
fi

# ---- Huge page check -------------------------------------------------------

HUGEPAGES_2MB=0
HUGEPAGES_FREE=0
if [[ -f /proc/meminfo ]]; then
    HUGEPAGES_2MB=$(grep HugePages_Total /proc/meminfo | awk '{print $2}' || echo "0")
    HUGEPAGES_FREE=$(grep HugePages_Free /proc/meminfo | awk '{print $2}' || echo "0")
fi
HUGEPAGE_SIZE_KB=$(grep Hugepagesize /proc/meminfo 2>/dev/null | awk '{print $2}' || echo "2048")

log "Huge pages: ${HUGEPAGES_2MB} total (${HUGEPAGE_SIZE_KB} KB each), ${HUGEPAGES_FREE} free"

# ---- Overall pass/fail ----------------------------------------------------

OVERALL_PASS=false
if [[ "${HBM3E_PASS}" == "true" ]] && [[ "${LPDDR5X_PASS}" == "true" ]]; then
    if [[ "${IS_GH200}" == "true" ]]; then
        if [[ "${PLACEMENT_WORKS}" == "true" ]]; then
            OVERALL_PASS=true
        fi
    else
        OVERALL_PASS=true
    fi
fi

log "Overall pass: ${OVERALL_PASS}"

# ---- Emit JSON -------------------------------------------------------------

cat <<EOF
{
  "probe": "memory",
  "status": "$(if [[ "${OVERALL_PASS}" == "true" ]]; then echo ok; else echo fail; fi)",
  "pass": ${OVERALL_PASS},
  "timestamp": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "is_gh200": ${IS_GH200},
  "hbm3e": {
    "total_mib": ${HBM3E_TOTAL_MIB},
    "total_gb": ${HBM3E_TOTAL_GB},
    "free_gb": ${HBM3E_FREE_GB},
    "used_mib": ${HBM3E_USED_MIB},
    "threshold_gb": ${HBM3E_THRESHOLD},
    "pass": ${HBM3E_PASS}
  },
  "lpddr5x": {
    "total_gb": ${LPDDR5X_TOTAL_GB},
    "free_gb": ${LPDDR5X_FREE_GB},
    "threshold_gb": ${LPDDR5X_THRESHOLD},
    "pass": ${LPDDR5X_PASS}
  },
  "huge_pages": {
    "total": ${HUGEPAGES_2MB},
    "free": ${HUGEPAGES_FREE},
    "size_kb": ${HUGEPAGE_SIZE_KB}
  },
  "cuda_placement": ${CUDA_PLACEMENT_JSON},
  "placement_works": ${PLACEMENT_WORKS}
}
EOF

if [[ "${OVERALL_PASS}" != "true" ]]; then
    exit 1
fi
