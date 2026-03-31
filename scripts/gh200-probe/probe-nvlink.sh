#!/usr/bin/env bash
# probe-nvlink.sh — NVLink-C2C status probe
#
# On GH200, the CPU-GPU interconnect is NVLink-C2C (not discrete NVLink).
# It appears in nvidia-smi topo as "SYS" (system fabric), not as NVLink lanes.
# This probe checks both the nvlink --status output and the topology matrix.
#
# Output: JSON to stdout
# Exit 0 = nvlink active, exit 1 = error/inactive

set -euo pipefail

# ---- Helpers ---------------------------------------------------------------

log() { echo "[probe-nvlink] $*" >&2; }

# ---- Check prerequisites ---------------------------------------------------

if ! command -v nvidia-smi &>/dev/null; then
    log "ERROR: nvidia-smi not found"
    printf '{"probe":"nvlink","status":"error","error":"nvidia-smi not found","nvlink_active":false}\n'
    exit 1
fi

if ! nvidia-smi &>/dev/null; then
    log "ERROR: nvidia-smi failed"
    printf '{"probe":"nvlink","status":"error","error":"nvidia-smi failed","nvlink_active":false}\n'
    exit 1
fi

# ---- GPU identity ----------------------------------------------------------

GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
IS_GH200=false
if echo "${GPU_NAME}" | grep -qi "GH200"; then
    IS_GH200=true
fi

log "GPU: ${GPU_NAME}"

# ---- NVLink --status query -------------------------------------------------

NVLINK_STATUS_RAW=""
NVLINK_STATUS_EXIT=0
NVLINK_LANES_ACTIVE=0
NVLINK_LANE_COUNT=0

if nvidia-smi nvlink --status &>/dev/null; then
    NVLINK_STATUS_RAW=$(nvidia-smi nvlink --status 2>&1 || true)
    # Count active lanes
    NVLINK_LANES_ACTIVE=$(echo "${NVLINK_STATUS_RAW}" | grep -ic "Active" || true)
    NVLINK_LANE_COUNT=$(echo "${NVLINK_STATUS_RAW}" | grep -c "Link" || true)
    log "nvlink --status: ${NVLINK_LANES_ACTIVE} active of ${NVLINK_LANE_COUNT} lanes"
else
    NVLINK_STATUS_RAW="nvlink --status not supported (expected for GH200 NVLink-C2C)"
    log "nvlink --status not available (normal for GH200)"
fi

# ---- Topology matrix -------------------------------------------------------

TOPO_RAW=""
TOPO_EXIT=0
C2C_FOUND=false
C2C_INDICATOR=""

if nvidia-smi topo -m &>/dev/null; then
    TOPO_RAW=$(nvidia-smi topo -m 2>&1 || true)
    # On GH200 the NVLink-C2C shows as "SYS" in the topology matrix header
    # Real NVLink shows as "NV#" entries
    if echo "${TOPO_RAW}" | grep -q "SYS"; then
        C2C_FOUND=true
        C2C_INDICATOR="SYS_unified"
        log "Topology: SYS (NVLink-C2C unified memory) detected"
    elif echo "${TOPO_RAW}" | grep -qP "NV[0-9]"; then
        C2C_FOUND=true
        C2C_INDICATOR="NVLink_discrete"
        log "Topology: discrete NVLink detected"
    else
        log "Topology: no C2C or NVLink indicator found"
    fi
fi

# ---- Unified memory check --------------------------------------------------

UNIFIED_MEM=false
MANAGED_MEM=false

# deviceQuery is the gold standard but may not be present
if command -v deviceQuery &>/dev/null; then
    DQ_OUT=$(deviceQuery 2>/dev/null || true)
    if echo "${DQ_OUT}" | grep -qi "Unified Addressing.*Yes"; then
        UNIFIED_MEM=true
    fi
    if echo "${DQ_OUT}" | grep -qi "Managed Memory.*Yes"; then
        MANAGED_MEM=true
    fi
else
    # Infer from GH200 identity
    if [[ "${IS_GH200}" == "true" ]]; then
        UNIFIED_MEM=true
        MANAGED_MEM=true
        log "Inferring unified/managed memory from GH200 identity"
    fi
fi

# ---- Max memory across C2C -------------------------------------------------

# Report managed memory limit (GPU + CPU via NVLink-C2C)
GPU_MEM_TOTAL=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
GPU_MEM_TOTAL_GB=$(echo "scale=1; ${GPU_MEM_TOTAL} / 1024" | bc 2>/dev/null || echo "0")

CPU_MEM_GB="unknown"
if [[ -f /proc/meminfo ]]; then
    CPU_KB=$(grep MemTotal /proc/meminfo | awk '{print $2}')
    CPU_MEM_GB=$(echo "scale=0; ${CPU_KB} / 1048576" | bc 2>/dev/null || echo "unknown")
fi

# ---- Determine overall pass/fail -------------------------------------------

# On GH200: NVLink-C2C is always present; "active" is detected via topo SYS
# On discrete GPU: standard NVLink lanes
NVLINK_ACTIVE=false
if [[ "${IS_GH200}" == "true" ]] && [[ "${C2C_FOUND}" == "true" ]]; then
    NVLINK_ACTIVE=true
elif [[ "${NVLINK_LANES_ACTIVE}" -gt 0 ]]; then
    NVLINK_ACTIVE=true
fi

# Threshold: at least 1 C2C or NVLink channel active
PASS=false
if [[ "${NVLINK_ACTIVE}" == "true" ]]; then
    PASS=true
fi

log "NVLink active: ${NVLINK_ACTIVE}, pass: ${PASS}"

# ---- Safe JSON encoding of raw output -------------------------------------

# Escape raw output for JSON embedding
escape_json() {
    python3 -c "
import sys, json
s = sys.stdin.read()
print(json.dumps(s))
" <<< "$1" 2>/dev/null || echo '"<encoding error>"'
}

NVLINK_STATUS_JSON=$(escape_json "${NVLINK_STATUS_RAW}")
TOPO_JSON=$(escape_json "${TOPO_RAW}")

# ---- Emit JSON -------------------------------------------------------------

cat <<EOF
{
  "probe": "nvlink",
  "status": "$(if [[ "${PASS}" == "true" ]]; then echo ok; else echo warning; fi)",
  "pass": ${PASS},
  "timestamp": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "gpu_name": "${GPU_NAME}",
  "is_gh200": ${IS_GH200},
  "nvlink_active": ${NVLINK_ACTIVE},
  "c2c": {
    "detected": ${C2C_FOUND},
    "indicator": "${C2C_INDICATOR}",
    "type": "$(if [[ "${IS_GH200}" == "true" ]]; then echo NVLink-C2C; else echo NVLink-discrete; fi)"
  },
  "discrete_nvlink": {
    "lanes_active": ${NVLINK_LANES_ACTIVE},
    "lane_count": ${NVLINK_LANE_COUNT}
  },
  "unified_memory": {
    "unified_addressing": ${UNIFIED_MEM},
    "managed_memory": ${MANAGED_MEM},
    "hbm3e_total_gb": ${GPU_MEM_TOTAL_GB},
    "lpddr5x_total_gb": ${CPU_MEM_GB}
  },
  "raw": {
    "nvlink_status": ${NVLINK_STATUS_JSON},
    "topo_matrix": ${TOPO_JSON}
  }
}
EOF

if [[ "${PASS}" != "true" ]]; then
    exit 1
fi
