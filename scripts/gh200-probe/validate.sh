#!/usr/bin/env bash
# validate.sh — GH200 hardware validation suite entry point
#
# Runs all probes sequentially, captures output to results/, and produces
# results/summary.json with pass/fail for each probe plus overall verdict.
#
# Usage:
#   ./validate.sh                    # Full run
#   ./validate.sh --skip-compile     # Skip compile step (binaries already built)
#   ./validate.sh --probe nvlink     # Run single probe by name
#
# Exit codes:
#   0 = all probes passed
#   1 = one or more probes failed (see results/summary.json for details)
#
# Total target runtime: <15 minutes on GH200
# Non-interactive: no prompts, no user input required

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RESULTS_DIR="${SCRIPT_DIR}/results"
TIMESTAMP=$(date -u +%Y%m%dT%H%M%SZ)
RUN_DIR="${RESULTS_DIR}/${TIMESTAMP}"

# ---- Parse flags ----------------------------------------------------------

SKIP_COMPILE=0
SINGLE_PROBE=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-compile)
            SKIP_COMPILE=1
            shift
            ;;
        --probe)
            SINGLE_PROBE="$2"
            shift 2
            ;;
        *)
            echo "Unknown argument: $1" >&2
            echo "Usage: $0 [--skip-compile] [--probe NAME]" >&2
            exit 1
            ;;
    esac
done

# ---- Setup ----------------------------------------------------------------

mkdir -p "${RUN_DIR}"
LOG_FILE="${RUN_DIR}/validate.log"

log() {
    local msg="[validate] $*"
    echo "${msg}" | tee -a "${LOG_FILE}" >&2
}

log "======================================================"
log "Hekaton GH200 Hardware Validation Suite"
log "Run: ${TIMESTAMP}"
log "Results dir: ${RUN_DIR}"
log "======================================================"

# Quick system info to log
{
    echo "=== System info ==="
    uname -a
    echo ""
    echo "=== CPU ==="
    lscpu 2>/dev/null | grep -E "Architecture|Model name|CPU\(s\)" || true
    echo ""
    echo "=== Memory ==="
    free -g 2>/dev/null || true
    echo ""
    echo "=== GPU (nvidia-smi) ==="
    nvidia-smi 2>/dev/null || echo "nvidia-smi not available"
    echo ""
} >> "${LOG_FILE}" 2>&1

# ---- Hardware type detection for summary ----------------------------------

IS_GH200=false
GPU_NAME="unknown"
if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null; then
    GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || echo "unknown")
    if echo "${GPU_NAME}" | grep -qi "GH200"; then
        IS_GH200=true
    fi
fi

log "GPU: ${GPU_NAME}"
log "Is GH200: ${IS_GH200}"

if [[ "${IS_GH200}" != "true" ]]; then
    log "WARNING: Not running on GH200. Probes will attempt what is possible,"
    log "         but bandwidth and placement numbers will NOT be meaningful."
fi

# ---- Step 1: Compile CUDA probes -----------------------------------------

COMPILE_PASS=false
COMPILE_DETAIL="skipped"

if [[ "${SKIP_COMPILE}" -eq 0 ]]; then
    log ""
    log "--- Step 1: Compiling CUDA probes ---"

    if command -v nvcc &>/dev/null; then
        COMPILE_LOG="${RUN_DIR}/compile.log"
        if bash "${SCRIPT_DIR}/compile.sh" >> "${COMPILE_LOG}" 2>&1; then
            COMPILE_PASS=true
            COMPILE_DETAIL="success"
            log "Compile: PASS"
        else
            COMPILE_DETAIL="failed (see compile.log)"
            log "Compile: FAIL — see ${COMPILE_LOG}"
            log "WARNING: CUDA probes will be skipped"
        fi
    else
        COMPILE_DETAIL="nvcc not found — CUDA probes skipped"
        log "WARNING: nvcc not found. CUDA probes will not run."
    fi
else
    COMPILE_PASS=true
    COMPILE_DETAIL="skipped (--skip-compile)"
    log "Step 1: Compile skipped (--skip-compile flag)"
fi

# ---- Probe runner helper --------------------------------------------------

# probe_results: associative array name -> {pass, json_file, exit_code}
declare -A PROBE_PASS
declare -A PROBE_FILE
declare -A PROBE_EXIT
declare -A PROBE_DURATION

run_probe() {
    local name="$1"
    local script="$2"
    shift 2
    local extra_args=("$@")

    # Skip if single probe mode and this isn't the target
    if [[ -n "${SINGLE_PROBE}" ]] && [[ "${SINGLE_PROBE}" != "${name}" ]]; then
        PROBE_PASS["${name}"]="skipped"
        PROBE_FILE["${name}"]=""
        PROBE_EXIT["${name}"]=0
        PROBE_DURATION["${name}"]=0
        return
    fi

    log ""
    log "--- Probe: ${name} ---"

    local out_file="${RUN_DIR}/${name}.json"
    local probe_log="${RUN_DIR}/${name}.log"
    local t_start
    t_start=$(date +%s%N)

    local exit_code=0
    # Run probe, capture JSON to file and stderr to log
    if bash "${script}" "${extra_args[@]}" > "${out_file}" 2> "${probe_log}"; then
        exit_code=0
    else
        exit_code=$?
    fi

    local t_end
    t_end=$(date +%s%N)
    local duration_ms=$(( (t_end - t_start) / 1000000 ))

    PROBE_FILE["${name}"]="${out_file}"
    PROBE_EXIT["${name}"]="${exit_code}"
    PROBE_DURATION["${name}"]="${duration_ms}"

    # Validate JSON output
    if [[ -f "${out_file}" ]] && [[ -s "${out_file}" ]]; then
        if python3 -c "import sys,json; json.load(sys.stdin)" < "${out_file}" &>/dev/null; then
            if [[ ${exit_code} -eq 0 ]]; then
                PROBE_PASS["${name}"]="true"
                log "Probe ${name}: PASS (${duration_ms}ms)"
            else
                PROBE_PASS["${name}"]="false"
                log "Probe ${name}: FAIL (exit ${exit_code}, ${duration_ms}ms) — see ${probe_log}"
            fi
        else
            PROBE_PASS["${name}"]="false"
            log "Probe ${name}: FAIL — invalid JSON output"
        fi
    else
        PROBE_PASS["${name}"]="false"
        log "Probe ${name}: FAIL — no output produced"
    fi

    # Print last few lines of probe stderr to main log for visibility
    if [[ -f "${probe_log}" ]]; then
        tail -5 "${probe_log}" >> "${LOG_FILE}" 2>/dev/null || true
    fi
}

run_binary_probe() {
    local name="$1"
    local binary="$2"

    if [[ -n "${SINGLE_PROBE}" ]] && [[ "${SINGLE_PROBE}" != "${name}" ]]; then
        PROBE_PASS["${name}"]="skipped"
        PROBE_FILE["${name}"]=""
        PROBE_EXIT["${name}"]=0
        PROBE_DURATION["${name}"]=0
        return
    fi

    log ""
    log "--- Probe: ${name} (CUDA binary) ---"

    local out_file="${RUN_DIR}/${name}.json"
    local probe_log="${RUN_DIR}/${name}.log"
    local t_start
    t_start=$(date +%s%N)

    local exit_code=0
    local bin_path="${SCRIPT_DIR}/bin/${binary}"

    if [[ ! -x "${bin_path}" ]]; then
        PROBE_PASS["${name}"]="false"
        PROBE_FILE["${name}"]="${out_file}"
        PROBE_EXIT["${name}"]=127
        PROBE_DURATION["${name}"]=0
        echo "{\"probe\": \"${name}\", \"status\": \"error\", \"error\": \"binary not found: ${bin_path}\"}" > "${out_file}"
        log "Probe ${name}: FAIL — binary not compiled"
        return
    fi

    if "${bin_path}" > "${out_file}" 2> "${probe_log}"; then
        exit_code=0
    else
        exit_code=$?
    fi

    local t_end
    t_end=$(date +%s%N)
    local duration_ms=$(( (t_end - t_start) / 1000000 ))

    PROBE_FILE["${name}"]="${out_file}"
    PROBE_EXIT["${name}"]="${exit_code}"
    PROBE_DURATION["${name}"]="${duration_ms}"

    if python3 -c "import sys,json; json.load(sys.stdin)" < "${out_file}" &>/dev/null; then
        if [[ ${exit_code} -eq 0 ]]; then
            PROBE_PASS["${name}"]="true"
            log "Probe ${name}: PASS (${duration_ms}ms)"
        else
            PROBE_PASS["${name}"]="false"
            log "Probe ${name}: FAIL (exit ${exit_code}, ${duration_ms}ms)"
        fi
    else
        PROBE_PASS["${name}"]="false"
        log "Probe ${name}: FAIL — invalid JSON output"
    fi

    if [[ -f "${probe_log}" ]]; then
        tail -5 "${probe_log}" >> "${LOG_FILE}" 2>/dev/null || true
    fi
}

# ---- Step 2: Run all probes -----------------------------------------------

log ""
log "======================================================"
log "Running probes..."
log "======================================================"

run_probe "cuda-info"  "${SCRIPT_DIR}/probe-cuda-info.sh"
run_probe "nvlink"     "${SCRIPT_DIR}/probe-nvlink.sh"
run_probe "memory"     "${SCRIPT_DIR}/probe-memory.sh"
run_binary_probe "bandwidth" "probe-bandwidth"

# ---- Step 3: Build summary.json ------------------------------------------

log ""
log "--- Building summary.json ---"

SUMMARY_FILE="${RUN_DIR}/summary.json"

# Count pass/fail
TOTAL_PROBES=4
PASSED_PROBES=0
FAILED_PROBES=0
SKIPPED_PROBES=0

for name in cuda-info nvlink memory bandwidth; do
    case "${PROBE_PASS[${name}]:-skipped}" in
        true)    (( PASSED_PROBES++ ))  ;;
        false)   (( FAILED_PROBES++ ))  ;;
        skipped) (( SKIPPED_PROBES++ )) ;;
    esac
done

OVERALL_PASS=false
if [[ "${FAILED_PROBES}" -eq 0 ]] && [[ "${SKIPPED_PROBES}" -eq 0 ]]; then
    OVERALL_PASS=true
fi

# Key measurements extracted from probe JSON
extract_json() {
    local file="$1"
    local jq_path="$2"
    local default="$3"
    if [[ -f "${file}" ]] && [[ -s "${file}" ]]; then
        python3 -c "
import sys, json
try:
    d = json.load(open('${file}'))
    parts = '${jq_path}'.split('.')
    v = d
    for p in parts:
        if p: v = v[p]
    print(json.dumps(v))
except:
    print('${default}')
" 2>/dev/null || echo "${default}"
    else
        echo "${default}"
    fi
}

# Extract key metrics
NVLINK_ACTIVE=$(extract_json "${PROBE_FILE[nvlink]:-/dev/null}" "nvlink_active" "false")
HBM3E_TOTAL=$(extract_json "${PROBE_FILE[memory]:-/dev/null}" "hbm3e.total_gb" "0")
LPDDR5X_TOTAL=$(extract_json "${PROBE_FILE[memory]:-/dev/null}" "lpddr5x.total_gb" "0")
PLACEMENT_WORKS=$(extract_json "${PROBE_FILE[memory]:-/dev/null}" "placement_works" "false")
BW_L2H=$(extract_json "${PROBE_FILE[bandwidth]:-/dev/null}" "steady_state.lpddr5x_to_hbm3e_gbps" "0")
BW_H2L=$(extract_json "${PROBE_FILE[bandwidth]:-/dev/null}" "steady_state.hbm3e_to_lpddr5x_gbps" "0")
GPU_NAME_J=$(extract_json "${PROBE_FILE[cuda-info]:-/dev/null}" "gpu.name" '"unknown"')
COMPUTE_CAP=$(extract_json "${PROBE_FILE[cuda-info]:-/dev/null}" "cuda.compute_capability" '"unknown"')
CUDA_VERSION=$(extract_json "${PROBE_FILE[cuda-info]:-/dev/null}" "cuda.nvcc_cuda_version" '"unknown"')

# Gate 0 verdict: NVLink active + placement works + bandwidth > threshold
GATE0_VERDICT="fail"
GATE0_DETAIL=""
if [[ "${NVLINK_ACTIVE}" == "true" ]] && \
   [[ "${PLACEMENT_WORKS}" == "true" ]] && \
   [[ "${PROBE_PASS[bandwidth]:-false}" == "true" ]]; then
    GATE0_VERDICT="pass"
    GATE0_DETAIL="NVLink-C2C active, placement verified, bandwidth thresholds met"
elif [[ "${IS_GH200}" != "true" ]]; then
    GATE0_VERDICT="pending"
    GATE0_DETAIL="Not running on GH200 — probe values not representative"
else
    GATE0_DETAIL="One or more Gate 0 requirements failed — see probe results"
fi

# Build probe entries for JSON
probe_entry() {
    local name="$1"
    local pass="${PROBE_PASS[${name}]:-skipped}"
    local file="${PROBE_FILE[${name}]:-}"
    local exit_code="${PROBE_EXIT[${name}]:-0}"
    local duration="${PROBE_DURATION[${name}]:-0}"
    local relfile=""
    if [[ -n "${file}" ]]; then
        relfile=$(basename "${file}")
    fi
    printf '{"name": "%s", "pass": %s, "exit_code": %d, "duration_ms": %d, "output_file": "%s"}' \
        "${name}" "${pass}" "${exit_code}" "${duration}" "${relfile}"
}

# Write summary JSON
python3 - <<PYEOF > "${SUMMARY_FILE}"
import json, sys
from datetime import datetime

data = {
    "schema_version": "1.0",
    "run_timestamp": "${TIMESTAMP}",
    "run_dir": "${RUN_DIR}",
    "overall": {
        "pass": ${OVERALL_PASS},
        "probes_total": ${TOTAL_PROBES},
        "probes_passed": ${PASSED_PROBES},
        "probes_failed": ${FAILED_PROBES},
        "probes_skipped": ${SKIPPED_PROBES}
    },
    "hardware": {
        "gpu_name": ${GPU_NAME_J},
        "is_gh200": ${IS_GH200},
        "compute_capability": ${COMPUTE_CAP},
        "cuda_version": ${CUDA_VERSION},
        "hbm3e_total_gb": ${HBM3E_TOTAL},
        "lpddr5x_total_gb": ${LPDDR5X_TOTAL}
    },
    "gate0": {
        "verdict": "${GATE0_VERDICT}",
        "detail": "${GATE0_DETAIL}",
        "nvlink_active": ${NVLINK_ACTIVE},
        "placement_works": ${PLACEMENT_WORKS},
        "bandwidth_lpddr5x_to_hbm3e_gbps": ${BW_L2H},
        "bandwidth_hbm3e_to_lpddr5x_gbps": ${BW_H2L},
        "bandwidth_threshold_gbps": 100.0
    },
    "probes": {
        "cuda_info": {
            "pass": "${PROBE_PASS[cuda-info]:-skipped}",
            "exit_code": ${PROBE_EXIT[cuda-info]:-0},
            "duration_ms": ${PROBE_DURATION[cuda-info]:-0},
            "output_file": "cuda-info.json"
        },
        "nvlink": {
            "pass": "${PROBE_PASS[nvlink]:-skipped}",
            "exit_code": ${PROBE_EXIT[nvlink]:-0},
            "duration_ms": ${PROBE_DURATION[nvlink]:-0},
            "output_file": "nvlink.json"
        },
        "memory": {
            "pass": "${PROBE_PASS[memory]:-skipped}",
            "exit_code": ${PROBE_EXIT[memory]:-0},
            "duration_ms": ${PROBE_DURATION[memory]:-0},
            "output_file": "memory.json"
        },
        "bandwidth": {
            "pass": "${PROBE_PASS[bandwidth]:-skipped}",
            "exit_code": ${PROBE_EXIT[bandwidth]:-0},
            "duration_ms": ${PROBE_DURATION[bandwidth]:-0},
            "output_file": "bandwidth.json"
        }
    }
}

print(json.dumps(data, indent=2))
PYEOF

log "Summary written to: ${SUMMARY_FILE}"

# ---- Step 4: Print human-readable summary to stdout ----------------------

echo ""
echo "======================================================"
echo "  GH200 Validation Suite — Results"
echo "  Run: ${TIMESTAMP}"
echo "======================================================"
echo ""
echo "  Hardware"
echo "  --------"
echo "  GPU: ${GPU_NAME}"
echo "  Is GH200: ${IS_GH200}"
echo "  HBM3e total: ${HBM3E_TOTAL} GB"
echo "  LPDDR5X total: ${LPDDR5X_TOTAL} GB"
echo ""
echo "  Probes"
echo "  ------"

pass_icon() { if [[ "$1" == "true" ]]; then echo "PASS"; else echo "FAIL"; fi; }

printf "  %-20s  %s\n" "cuda-info"   "$(pass_icon "${PROBE_PASS[cuda-info]:-false}")"
printf "  %-20s  %s\n" "nvlink"      "$(pass_icon "${PROBE_PASS[nvlink]:-false}")"
printf "  %-20s  %s\n" "memory"      "$(pass_icon "${PROBE_PASS[memory]:-false}")"
printf "  %-20s  %s\n" "bandwidth"   "$(pass_icon "${PROBE_PASS[bandwidth]:-false}")"
echo ""
echo "  Key Measurements"
echo "  ----------------"
echo "  NVLink-C2C active:           ${NVLINK_ACTIVE}"
echo "  Memory placement works:      ${PLACEMENT_WORKS}"
echo "  LPDDR5X -> HBM3e bandwidth:  ${BW_L2H} GB/s"
echo "  HBM3e -> LPDDR5X bandwidth:  ${BW_H2L} GB/s"
echo "  Bandwidth threshold:         100 GB/s"
echo ""
echo "  Gate 0 Verdict: ${GATE0_VERDICT^^}"
echo "  Detail: ${GATE0_DETAIL}"
echo ""
echo "  Overall: $(if [[ "${OVERALL_PASS}" == "true" ]]; then echo PASS; else echo FAIL; fi)"
echo ""
echo "  Full results: ${RUN_DIR}/"
echo "  Summary:      ${SUMMARY_FILE}"
echo "======================================================"
echo ""

# Also symlink results/latest -> this run
ln -sfn "${TIMESTAMP}" "${RESULTS_DIR}/latest" 2>/dev/null || true

# ---- Exit code ------------------------------------------------------------

if [[ "${OVERALL_PASS}" == "true" ]]; then
    log "All probes passed."
    exit 0
else
    log "One or more probes failed. See ${SUMMARY_FILE}."
    exit 1
fi
