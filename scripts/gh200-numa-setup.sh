#!/usr/bin/env bash
# =============================================================================
# GH200 NUMA Pinning — Hekaton War Room
# Ensures vLLM stays on HBM3e, orchestrator on LPDDR5X
# =============================================================================
#
# GH200 NUMA Topology (2 primary nodes — MIG disabled):
#
#   Node 0: Grace CPU (CPUs 0-71, 72 Neoverse V2 cores), ~490 GB LPDDR5X
#   Node 1: Hopper GPU (no CPU affinity), ~95 GB HBM3e
#
# Node 1 has no CPU cores. All CPU work (vLLM tokenization, scheduling)
# runs on Node 0. Memory binding is what matters:
#   - vLLM model weights + KV cache   → --membind=1 (HBM3e, 4 TB/s)
#   - Python referee, orchestrator    → --membind=0 (LPDDR5X, 546 GB/s)
#   - Debate context buffers, SITREP  → LPDDR5X (Node 0 default)
#
# Core allocation (all on Node 0, Grace CPU):
#   Cores 0-3:   Python asyncio referee + ZMQ debate loop
#   Cores 4-7:   Endurance runner / project orchestration
#   Cores 8-31:  Executor sandbox containers (Grace CPU, 24 cores)
#   Cores 32-63: vLLM tokenizer workers (uncontended, default sched)
#   Cores 64-65: DCGM-Exporter + Node Exporter monitoring
#   Cores 66-68: HBM3e monitor, Hekaton app metrics, SITREP scorer
#
# Risk mitigated: R25 — AutoNUMA steals HBM3e for Python process pages.
# Fix: disable numa_balancing + explicit --membind flags.
#
# Usage:
#   source scripts/gh200-numa-setup.sh       # Export env vars, apply sysctl
#   bash   scripts/gh200-numa-setup.sh       # Same — idempotent, safe to re-run
#   bash   scripts/gh200-numa-setup.sh verify # Verify and print summary only
#
# Outputs (env vars for gh200-deploy.sh to source):
#   VLLM_NUMA_CMD         — Docker run prefix for vLLM containers
#   ORCHESTRATOR_NUMA_CMD — numactl prefix for Python referee/orchestrator
#   EXECUTOR_CPUSET       — Docker --cpuset-cpus for executor sandbox
#   MONITORING_CPUSET     — Docker --cpuset-cpus for monitoring stack
# =============================================================================
set -euo pipefail

# --- Color output (safe for both interactive + sourced) ---
_RED='\033[0;31m'
_GREEN='\033[0;32m'
_YELLOW='\033[1;33m'
_CYAN='\033[0;36m'
_NC='\033[0m'

_log()  { echo -e "${_CYAN}[numa]${_NC} $*"; }
_ok()   { echo -e "${_GREEN}[numa][ok]${_NC} $*"; }
_warn() { echo -e "${_YELLOW}[numa][!]${_NC} $*"; }
_fail() { echo -e "${_RED}[numa][FAIL]${_NC} $*"; return 1; }

# =============================================================================
# 1. Export pinning commands
# =============================================================================
# These are consumed by gh200-deploy.sh and any caller that sources this script.

# vLLM: weights + KV cache in HBM3e (membind=1), CPU work on any Grace core
# Docker containers cannot use numactl --membind inside the container for GPU
# memory — GPU memory placement is controlled by the CUDA runtime.
# For the CPU-side memory (page tables, torch metadata), we bind to Node 1's
# "cpuset" which does not exist. Instead we bind CPU to Node 0 and let CUDA
# own HBM3e. The VLLM_NUMA_CMD is used for any vLLM helper processes run
# outside Docker (e.g. benchmark scripts, health checkers).
export VLLM_NUMA_CMD="numactl --cpunodebind=0 --membind=1"

# Python orchestrator, referee, ZMQ broker: all memory in LPDDR5X (Node 0)
export ORCHESTRATOR_NUMA_CMD="numactl --cpunodebind=0 --membind=0"

# Executor sandbox containers: 24 Grace CPU cores, isolated from referee
# Cores 8-31 leave 0-7 free for referee + orchestration
export EXECUTOR_CPUSET="8-31"

# Monitoring containers: high-numbered cores, minimal contention
# Cores 64-68 — far from referee (0-7) and executor (8-31)
export MONITORING_CPUSET="64-68"

# Individual monitoring core assignments (for granular Docker pinning)
export DCGM_CPUSET="65"
export NODE_EXPORTER_CPUSET="66"
export HBM3E_MONITOR_CPUSET="64"
export METRICS_CPUSET="67"
export SITREP_SCORER_CPUSET="67,68"

_log "NUMA pinning commands exported."
_log "  VLLM_NUMA_CMD         = $VLLM_NUMA_CMD"
_log "  ORCHESTRATOR_NUMA_CMD = $ORCHESTRATOR_NUMA_CMD"
_log "  EXECUTOR_CPUSET       = $EXECUTOR_CPUSET"
_log "  MONITORING_CPUSET     = $MONITORING_CPUSET"

# =============================================================================
# 2. Verify environment (numactl available + topology matches expectations)
# =============================================================================
_verify_topology() {
    _log "Verifying NUMA topology..."

    if ! command -v numactl &>/dev/null; then
        _warn "numactl not installed. Install with: apt-get install -y numactl"
        _warn "Pinning commands exported but cannot be applied."
        return 1
    fi

    local node_count
    node_count=$(numactl -H 2>/dev/null | grep -c "^node [0-9]* cpus:" || true)

    if [ "$node_count" -lt 2 ]; then
        _warn "Expected 2 NUMA nodes (Grace + Hopper), found: $node_count"
        _warn "This may not be a GH200 instance. Pinning commands exported but may be incorrect."
        return 1
    fi

    # Check that Node 0 has CPUs (Grace CPU)
    local node0_cpus
    node0_cpus=$(numactl -H 2>/dev/null | grep "^node 0 cpus:" | awk -F': ' '{print $2}' | wc -w || echo "0")
    if [ "$node0_cpus" -lt 1 ]; then
        _warn "Node 0 has no CPUs — unexpected topology. Check numactl -H output."
        return 1
    fi

    # Check that Node 1 has memory (HBM3e)
    local node1_mem_mb
    node1_mem_mb=$(numactl -H 2>/dev/null | grep "^node 1 size:" | awk '{print $4}' || echo "0")
    if [ "${node1_mem_mb:-0}" -lt 80000 ]; then
        _warn "Node 1 memory is ${node1_mem_mb} MB — expected ~95000 MB (HBM3e)."
        _warn "May not be a full GH200. Pinning commands still exported."
    fi

    _ok "Topology verified: Node 0 ($node0_cpus CPUs + LPDDR5X) | Node 1 (HBM3e: ${node1_mem_mb} MB)"
    return 0
}

# =============================================================================
# 3. Disable NUMA balancing (prevents page migration from LPDDR5X → HBM3e)
# =============================================================================
_disable_numa_balancing() {
    local current
    current=$(cat /proc/sys/kernel/numa_balancing 2>/dev/null || echo "unknown")

    if [ "$current" = "0" ]; then
        _ok "NUMA balancing already disabled (kernel.numa_balancing=0) — no change needed."
        return 0
    fi

    if sysctl -w kernel.numa_balancing=0 &>/dev/null; then
        _ok "NUMA balancing disabled (was: $current → now: 0)"
    elif sudo sysctl -w kernel.numa_balancing=0 &>/dev/null; then
        _ok "NUMA balancing disabled via sudo"
    else
        _warn "Could not disable NUMA balancing (try: sudo sysctl -w kernel.numa_balancing=0)"
        _warn "Risk R25 active: kernel may migrate Python pages to HBM3e under LPDDR5X pressure."
    fi
}

# =============================================================================
# 4. Apply supporting kernel parameters
# =============================================================================
_apply_kernel_params() {
    _log "Applying GH200 kernel parameters (research/31)..."

    # a. Memory overcommit — lets vLLM pre-allocate KV cache pages
    local current_overcommit
    current_overcommit=$(cat /proc/sys/vm/overcommit_memory 2>/dev/null || echo "unknown")
    if [ "$current_overcommit" != "1" ]; then
        if sysctl -w vm.overcommit_memory=1 &>/dev/null || \
           sudo sysctl -w vm.overcommit_memory=1 &>/dev/null; then
            _ok "Memory overcommit enabled (vm.overcommit_memory=1)"
        else
            _warn "Could not set vm.overcommit_memory=1"
        fi
    else
        _ok "Memory overcommit already enabled — no change needed."
    fi

    # b. Swap readahead — reduce to 0 for finer-grained KV cache swap
    local current_page_cluster
    current_page_cluster=$(cat /proc/sys/vm/page-cluster 2>/dev/null || echo "unknown")
    if [ "$current_page_cluster" != "0" ]; then
        if sh -c 'echo 0 > /proc/sys/vm/page-cluster' &>/dev/null || \
           sudo sh -c 'echo 0 > /proc/sys/vm/page-cluster' &>/dev/null; then
            _ok "Swap readahead disabled (vm.page-cluster=0)"
        else
            _warn "Could not set page-cluster=0 (non-fatal; affects swap prefetch only)"
        fi
    else
        _ok "Swap readahead already 0 — no change needed."
    fi

    # c. CPU governor — performance mode on Grace cores for low-latency tokenization
    if command -v cpupower &>/dev/null; then
        if cpupower frequency-set -g performance &>/dev/null || \
           sudo cpupower frequency-set -g performance &>/dev/null; then
            _ok "CPU governor set to performance"
        else
            _warn "cpupower frequency-set failed (non-fatal)"
        fi
    else
        _warn "cpupower not installed — skipping governor tuning (non-fatal)"
    fi
}

# =============================================================================
# 5. Pin PostgreSQL to Node 0 cores 0-1 (if running)
# =============================================================================
_pin_postgres() {
    local pg_pids
    pg_pids=$(pgrep -x postgres 2>/dev/null || true)

    if [ -z "$pg_pids" ]; then
        _warn "PostgreSQL not running — skipping taskset pin (run this after pg starts)"
        return 0
    fi

    _log "Pinning PostgreSQL processes to cores 0-1 (Node 0)..."
    local pinned=0
    while IFS= read -r pid; do
        if taskset -p -c 0-1 "$pid" &>/dev/null 2>&1; then
            pinned=$((pinned + 1))
        fi
    done <<< "$pg_pids"

    if [ "$pinned" -gt 0 ]; then
        _ok "PostgreSQL: $pinned process(es) pinned to cores 0-1"
    else
        _warn "Could not pin PostgreSQL processes (may need sudo or taskset not available)"
    fi
}

# =============================================================================
# 6. Verify and print summary
# =============================================================================
_print_summary() {
    _log "------------------------------------------------------------"
    _log "NUMA Configuration Summary"
    _log "------------------------------------------------------------"
    echo ""

    # numactl --show gives current process view
    if command -v numactl &>/dev/null; then
        echo "--- numactl --show (current process) ---"
        numactl --show 2>/dev/null || _warn "numactl --show failed"
        echo ""

        echo "--- numactl -H (system topology) ---"
        numactl -H 2>/dev/null || _warn "numactl -H failed"
        echo ""
    fi

    # numastat for memory allocation across nodes
    if command -v numastat &>/dev/null; then
        echo "--- numastat (memory allocation by node) ---"
        numastat 2>/dev/null | head -20 || _warn "numastat failed"
        echo ""
    else
        _warn "numastat not installed (install: apt-get install -y numactl)"
    fi

    # Exported env vars summary
    echo "--- Exported Pinning Commands ---"
    echo "  VLLM_NUMA_CMD         = ${VLLM_NUMA_CMD}"
    echo "  ORCHESTRATOR_NUMA_CMD = ${ORCHESTRATOR_NUMA_CMD}"
    echo "  EXECUTOR_CPUSET       = ${EXECUTOR_CPUSET}"
    echo "  MONITORING_CPUSET     = ${MONITORING_CPUSET}"
    echo "  DCGM_CPUSET           = ${DCGM_CPUSET}"
    echo "  NODE_EXPORTER_CPUSET  = ${NODE_EXPORTER_CPUSET}"
    echo "  SITREP_SCORER_CPUSET  = ${SITREP_SCORER_CPUSET}"
    echo ""

    # Current NUMA balancing state
    local nb_state
    nb_state=$(cat /proc/sys/kernel/numa_balancing 2>/dev/null || echo "unknown")
    if [ "$nb_state" = "0" ]; then
        _ok "kernel.numa_balancing = $nb_state (disabled — HBM3e protected)"
    else
        _warn "kernel.numa_balancing = $nb_state (STILL ENABLED — Risk R25 active)"
    fi

    echo ""
    _log "Usage in gh200-deploy.sh:"
    echo "  source scripts/gh200-numa-setup.sh"
    echo "  docker run ... --cpuset-cpus=\$EXECUTOR_CPUSET ..."
    echo "  \$ORCHESTRATOR_NUMA_CMD python3 zmq-broker/project_runner.py ..."
    echo ""
}

# =============================================================================
# Entry point — verify-only mode or full apply
# =============================================================================
if [ "${1:-apply}" = "verify" ]; then
    # Verify-only: print topology and current state, no sysctl changes
    _log "Verify mode — no sysctl changes will be made."
    _verify_topology || true
    _print_summary
else
    # Full apply (default) — idempotent: each step checks current state first
    _verify_topology || true
    _disable_numa_balancing
    _apply_kernel_params
    _pin_postgres
    _print_summary
    _ok "NUMA setup complete. Source this script in gh200-deploy.sh to use exported vars."
fi
