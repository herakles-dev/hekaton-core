#!/usr/bin/env bash
# compile.sh — Compile all CUDA probes for GH200
# Architecture: sm_90 (Hopper, GH200)
# Output: binaries in ./bin/

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${SCRIPT_DIR}/bin"

mkdir -p "${BIN_DIR}"

# ---- Hardware detection ---------------------------------------------------

IS_GH200=0
ARCH_FLAGS="-arch=sm_90"

if command -v nvcc &>/dev/null; then
    NVCC="nvcc"
    CUDA_VERSION=$(nvcc --version 2>/dev/null | grep -oP 'release \K[0-9]+\.[0-9]+' || echo "unknown")
    echo "[compile] Found nvcc, CUDA ${CUDA_VERSION}"
else
    echo "[compile] ERROR: nvcc not found. Install CUDA toolkit first."
    exit 1
fi

if nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | grep -qi "GH200"; then
    IS_GH200=1
    echo "[compile] Detected GH200 — using sm_90 + NVLink-C2C flags"
else
    echo "[compile] WARNING: GH200 not detected. Compiling with sm_90 target anyway."
    echo "[compile]          Binary may not run or will produce non-representative numbers."
fi

# Common flags
CFLAGS=(
    -O3
    "${ARCH_FLAGS}"
    -std=c++17
    -Xcompiler -march=native
    --extended-lambda
)

# ---- Compile probes -------------------------------------------------------

compile_one() {
    local src="$1"
    local out="$2"
    echo "[compile] ${src} -> ${out}"
    "${NVCC}" "${CFLAGS[@]}" "${SCRIPT_DIR}/${src}" -o "${BIN_DIR}/${out}"
    echo "[compile] OK: ${out}"
}

echo ""
echo "=== Compiling GH200 probe binaries ==="
echo ""

compile_one probe-bandwidth.cu probe-bandwidth
compile_one probe-memory.cu    probe-memory

echo ""
echo "=== Compilation complete ==="
echo "Binaries in: ${BIN_DIR}/"
ls -lh "${BIN_DIR}/"
