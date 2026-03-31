#!/usr/bin/env bash
# probe-cuda-info.sh — CUDA device properties probe
#
# Output: JSON to stdout
# Exit 0 = success, exit 1 = cuda unavailable

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ---- Helpers ---------------------------------------------------------------

log() { echo "[probe-cuda-info] $*" >&2; }

json_str()  { printf '"%s"' "$1"; }
json_num()  { printf '%s' "$1"; }
json_bool() { printf '%s' "$1"; }  # pass true/false literal

# ---- Check prerequisites ---------------------------------------------------

if ! command -v nvidia-smi &>/dev/null; then
    log "ERROR: nvidia-smi not found"
    printf '{"probe":"cuda-info","status":"error","error":"nvidia-smi not found"}\n'
    exit 1
fi

if ! nvidia-smi &>/dev/null; then
    log "ERROR: nvidia-smi failed (no GPU or driver not loaded)"
    printf '{"probe":"cuda-info","status":"error","error":"nvidia-smi failed"}\n'
    exit 1
fi

# ---- Collect data ----------------------------------------------------------

log "Querying GPU device properties..."

# CUDA / driver versions from nvidia-smi header
CUDA_VERSION=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d '[:space:]' || echo "unknown")
DRIVER_VERSION=$(nvidia-smi 2>/dev/null | grep -oP 'Driver Version: \K[0-9.]+' | head -1 || echo "unknown")
NVCC_CUDA_VERSION="unknown"
if command -v nvcc &>/dev/null; then
    NVCC_CUDA_VERSION=$(nvcc --version 2>/dev/null | grep -oP 'release \K[0-9.]+' | head -1 || echo "unknown")
fi

# GPU properties from nvidia-smi query
GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || echo "unknown")
GPU_UUID=$(nvidia-smi --query-gpu=uuid --format=csv,noheader 2>/dev/null | head -1 | tr -d '[:space:]' || echo "unknown")
SM_COUNT=$(nvidia-smi --query-gpu=pci.bus_id --format=csv,noheader 2>/dev/null | wc -l || echo "0")

# Memory
GPU_MEM_TOTAL=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
GPU_MEM_FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
GPU_MEM_USED=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")

# Clock speeds (MHz)
CLOCK_SM=$(nvidia-smi --query-gpu=clocks.max.sm --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
CLOCK_MEM=$(nvidia-smi --query-gpu=clocks.max.memory --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")
CLOCK_GR=$(nvidia-smi --query-gpu=clocks.max.graphics --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")

# Power
TDP_W=$(nvidia-smi --query-gpu=power.limit --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' | grep -oP '^[0-9]+' || echo "0")
POWER_DRAW=$(nvidia-smi --query-gpu=power.draw --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' | grep -oP '^[0-9]+' || echo "0")

# Temperature
TEMP=$(nvidia-smi --query-gpu=temperature.gpu --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d '[:space:]' || echo "0")

# Compute capability — try deviceQuery, fall back to smcap detection
COMPUTE_CAP="unknown"
if command -v deviceQuery &>/dev/null; then
    COMPUTE_CAP=$(deviceQuery 2>/dev/null | grep -oP 'CUDA Capability Major/Minor version number:\s+\K[0-9.]+' | head -1 || echo "unknown")
fi
# Infer from GPU name as fallback
if [[ "${COMPUTE_CAP}" == "unknown" ]]; then
    if echo "${GPU_NAME}" | grep -qi "GH200\|H100\|H800"; then
        COMPUTE_CAP="9.0"
    elif echo "${GPU_NAME}" | grep -qi "A100\|A800"; then
        COMPUTE_CAP="8.0"
    elif echo "${GPU_NAME}" | grep -qi "RTX 30\|A30\|A40"; then
        COMPUTE_CAP="8.6"
    fi
fi

# Unified memory
UNIFIED_MEM="unknown"
if nvidia-smi topo -m &>/dev/null; then
    UNIFIED_MEM=$(nvidia-smi topo -m 2>/dev/null | grep -c "SYS" || echo "0")
fi

# CPU system memory
CPU_MEM_TOTAL_GB="unknown"
if [[ -f /proc/meminfo ]]; then
    CPU_KB=$(grep MemTotal /proc/meminfo | awk '{print $2}')
    CPU_MEM_TOTAL_GB=$(echo "scale=1; ${CPU_KB} / 1048576" | bc 2>/dev/null || echo "unknown")
fi

# Platform / arch
ARCH=$(uname -m)
KERNEL=$(uname -r)

# Is GH200
IS_GH200=false
if echo "${GPU_NAME}" | grep -qi "GH200"; then
    IS_GH200=true
fi

log "GPU: ${GPU_NAME}"
log "CUDA driver: ${DRIVER_VERSION}, nvcc: ${NVCC_CUDA_VERSION}"
log "HBM3e: ${GPU_MEM_TOTAL} MiB total, ${GPU_MEM_FREE} MiB free"
log "Compute: ${COMPUTE_CAP}, SM clock: ${CLOCK_SM} MHz"

# ---- Emit JSON -------------------------------------------------------------

GPU_MEM_TOTAL_GB=$(echo "scale=2; ${GPU_MEM_TOTAL} / 1024" | bc 2>/dev/null || echo "0")

cat <<EOF
{
  "probe": "cuda-info",
  "status": "ok",
  "timestamp": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "platform": {
    "arch": $(json_str "${ARCH}"),
    "kernel": $(json_str "${KERNEL}"),
    "is_gh200": ${IS_GH200}
  },
  "cuda": {
    "driver_version": $(json_str "${DRIVER_VERSION}"),
    "nvcc_cuda_version": $(json_str "${NVCC_CUDA_VERSION}"),
    "compute_capability": $(json_str "${COMPUTE_CAP}")
  },
  "gpu": {
    "name": $(json_str "${GPU_NAME}"),
    "uuid": $(json_str "${GPU_UUID}"),
    "gpu_count": $(json_num "${SM_COUNT}"),
    "sm_clock_mhz": $(json_num "${CLOCK_SM}"),
    "mem_clock_mhz": $(json_num "${CLOCK_MEM}"),
    "graphics_clock_mhz": $(json_num "${CLOCK_GR}"),
    "tdp_w": $(json_num "${TDP_W}"),
    "power_draw_w": $(json_num "${POWER_DRAW}"),
    "temp_c": $(json_num "${TEMP}")
  },
  "memory": {
    "hbm3e_total_mib": $(json_num "${GPU_MEM_TOTAL}"),
    "hbm3e_total_gb": $(json_num "${GPU_MEM_TOTAL_GB}"),
    "hbm3e_free_mib": $(json_num "${GPU_MEM_FREE}"),
    "hbm3e_used_mib": $(json_num "${GPU_MEM_USED}"),
    "lpddr5x_total_gb": $(json_num "${CPU_MEM_TOTAL_GB}"),
    "unified_mem_support": $(json_bool "${IS_GH200}")
  }
}
EOF
