#!/usr/bin/env bash
# =============================================================================
# GH200 War Room Auto-Deploy — One-command setup from fresh Lambda instance
# =============================================================================
# Usage:
#   ./gh200-deploy.sh <GH200_IP>              # Full setup + launch
#   ./gh200-deploy.sh <GH200_IP> --copy-only  # Just sync files, don't launch models
#   ./gh200-deploy.sh <GH200_IP> --launch     # Just launch models (files already there)
#   ./gh200-deploy.sh <GH200_IP> --test       # Run G2 debate test
#   ./gh200-deploy.sh <GH200_IP> --test-g3    # Run G3 target processing test
#   ./gh200-deploy.sh <GH200_IP> --validate-g3 # Run G3 + symbol validation (post-debate)
#   ./gh200-deploy.sh <GH200_IP> --test-build  # Run project builder (code-execute-verify)
#   ./gh200-deploy.sh <GH200_IP> --test-g5    # Run G5 endurance (1hr, 5+ builds, ≥50% PASS)
#   ./gh200-deploy.sh <GH200_IP> --test-memory # Verify memory subsystem health
#   ./gh200-deploy.sh <GH200_IP> --status     # Check container/GPU status
#   ./gh200-deploy.sh <GH200_IP> --teardown   # Stop all containers
#
# Environment flags (set before calling):
#   WITH_MONITORING=1    Start DCGM + Prometheus + Grafana monitoring stack
#   WITH_MEMORY=1        Enable 6-tier memory system (pgvector + embedding warmup)
#
# Expects: SSH key "your-ssh-key" already added to Lambda instance
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEKATON_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# --- NUMA pinning (R25 mitigation) ---
# Sets ORCHESTRATOR_NUMA_CMD, EXECUTOR_CPUSET, MONITORING_CPUSET for use below.
# shellcheck source=scripts/gh200-numa-setup.sh
if [ -f "$SCRIPT_DIR/gh200-numa-setup.sh" ]; then
    source "$SCRIPT_DIR/gh200-numa-setup.sh"
else
    # Fallback: no NUMA pinning available; define no-op defaults
    ORCHESTRATOR_NUMA_CMD=""
    EXECUTOR_CPUSET=""
    MONITORING_CPUSET=""
fi

# --- Config (validated on 2026-03-18 G2 gate) ---
DOCKER_IMAGE="vllm/vllm-openai:latest"
MAX_MODEL_LEN=${HEKATON_CTX_LEN:-8192}
SSH_USER="ubuntu"
SSH_OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10"
REMOTE_BASE="/tmp/hekaton"

# --- Optimization flags (Sprint 5.5+ — toggle via env vars) ---
# Prefix caching: enabled by default — debate loop has high prefix hit rate
HEKATON_PREFIX_CACHE="${HEKATON_PREFIX_CACHE:-1}"    # --enable-prefix-caching (DEFAULT ON)
# FP8 KV: disabled — INCOMPATIBLE with AWQ-INT4 + dtype=float16 (G3 tested, crashes)
HEKATON_FP8_KV="${HEKATON_FP8_KV:-0}"                # --kv-cache-dtype fp8 (BLOCKED)
# Swap space: REMOVED in vLLM 0.18.0 — --swap-space flag no longer exists
# KV offload to LPDDR5X is handled via --kv-offloading-size if needed (not currently used)
# CPU offload: ENABLED — Sprint 11: push 20GB model weights to LPDDR5X via NVLink-C2C (450GB/s)
# Frees HBM3e for KV cache → enables 8K context across all personas
HEKATON_CPU_OFFLOAD="${HEKATON_CPU_OFFLOAD:-1}"       # --cpu-offload-gb per persona (Sprint 11)

# --- TurboQuant KV cache compression (Sprint 30b) ---
# Activated when formation YAML has turboquant_global.enabled=true, or --turboquant CLI flag.
# When enabled: ~7GB VRAM freed (8.93 GB → 1.68 GB KV at 3-bit, 5.33x compression).
# Backward-compatible: no turboquant section in formation YAML = no change.
# Override via env vars or --turboquant CLI flag.
HEKATON_TURBOQUANT_ENABLED="${HEKATON_TURBOQUANT_ENABLED:-0}"  # 0=off (default), 1=on
HEKATON_TQ_KEY_BITS="${HEKATON_TQ_KEY_BITS:-3}"               # bits for key compression (default 3)
HEKATON_TQ_VALUE_BITS="${HEKATON_TQ_VALUE_BITS:-3}"            # bits for value compression (default 3)

# Models: launch order = smallest first (prevents OOM during startup)
# Format: model|util|port|ctx|offload_gb|max_num_seqs (ctx=0 means use MAX_MODEL_LEN default)
# Formation selection via HEKATON_FORMATION env var (Sprint 23)
if [ "${HEKATON_FORMATION:-default}" = "precision-strike" ]; then
  # Formation A: Role-matched specialists (~33GB total, frees ~65GB for swarm)
  # Sprint 24 VALIDATED 2026-03-25: Phi-4@0.15, 7B@0.08, ctx=8192
  # G11 PASS: 4/5 missions (80%), 33% VRAM
  declare -A MODELS=(
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002|8192|0|64"
    [sapper]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8001|8192|0|64"
    [architect]="stelterlab/phi-4-AWQ|0.15|8000|8192|0|32"
  )
  LAUNCH_ORDER=(auditor sapper architect)
elif [ "${HEKATON_FORMATION:-default}" = "precision-strike-qwen3" ]; then
  # Formation A alt: Qwen3-8B Architect (Sprint 24 A/B test)
  declare -A MODELS=(
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002|8192|0|64"
    [sapper]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8001|8192|0|64"
    [architect]="Qwen/Qwen3-8B-AWQ|0.08|8000|8192|0|32"
  )
  LAUNCH_ORDER=(auditor sapper architect)
elif [ "${HEKATON_FORMATION:-default}" = "swarm-debate" ]; then
  # Formation B: Swarm Debate — 12 instances, ~82GB total (Sprint 24 VALIDATED 2026-03-25)
  # Architect(1) + Sapper(2) + Auditor(2) + Worker(4) + Reasoner(3)
  # Validated util: 0.04 small, 0.08 medium, 0.15 architect. Context: 4K small, 8K medium.
  declare -A MODELS=(
    [reasoner_3]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8032|4096|0|32"
    [reasoner_2]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8031|4096|0|32"
    [reasoner_1]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8030|4096|0|32"
    [worker_4]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8023|4096|0|32"
    [worker_3]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8022|4096|0|32"
    [worker_2]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8021|4096|0|32"
    [worker_1]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.04|8020|4096|0|32"
    [auditor_2]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8011|8192|0|64"
    [auditor_1]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002|8192|0|64"
    [sapper_2]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8010|8192|0|64"
    [sapper_1]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8001|8192|0|64"
    [architect]="stelterlab/phi-4-AWQ|0.15|8000|8192|0|32"
  )
  LAUNCH_ORDER=(reasoner_3 reasoner_2 reasoner_1 worker_4 worker_3 worker_2 worker_1 auditor_2 auditor_1 sapper_2 sapper_1 architect)
elif [ "${HEKATON_FORMATION:-default}" = "heavy-hitter" ]; then
  # Formation E: "Heavy Hitter" — 6 local + Gemini support, ~78GB (Sprint 30)
  # Key insight: drop 4x 3B models → Gemini Flash. Free 16GB for 32B Sapper.
  # 32B Sapper + 14B Sapper_2 + all 8K ctx = dramatically better quality.
  # Support roles (researcher, worker, reasoner, executor) served by Gemini Flash API.
  declare -A MODELS=(
    [command]="Qwen/Qwen2.5-7B-Instruct-AWQ|0.08|8050|8192|0|32"
    [auditor_2]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8011|8192|0|64"
    [sapper_2]="Qwen/Qwen2.5-Coder-14B-Instruct-AWQ|0.15|8010|8192|0|64"
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002|8192|0|64"
    [sapper]="Qwen/Qwen2.5-Coder-32B-Instruct-AWQ|0.25|8001|8192|0|64"
    [architect]="stelterlab/phi-4-AWQ|0.15|8000|8192|0|32"
  )
  LAUNCH_ORDER=(command auditor_2 sapper_2 auditor sapper architect)
elif [ "${HEKATON_FORMATION:-default}" = "heavy-hitter-tq" ]; then
  # Formation E-TQ: "Heavy Hitter + TurboQuant" — 6 local + 4 API, ~73GB (Sprint 31)
  # Key insight: TQ frees 20GB KV → 32K context everywhere + 32B Sapper.
  # Sprint 30 proved: context expansion > complex features at 14B scale.
  # TurboQuant: 3-bit KV compression (5.33x), 24.6GB FP16 → 4.6GB TQ.
  # Support roles (worker, reasoner, executor, researcher) → Gemini Flash API.
  # CUDA graphs enabled (no --enforce-eager). KV offload available.
  declare -A MODELS=(
    [command]="Qwen/Qwen2.5-7B-Instruct-AWQ|0.10|8050|16384|0|32"
    [auditor_2]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.12|8011|32768|0|32"
    [sapper_2]="Qwen/Qwen2.5-Coder-14B-Instruct-AWQ|0.17|8010|32768|0|32"
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.12|8002|32768|0|32"
    [sapper]="Qwen/Qwen2.5-Coder-32B-Instruct-AWQ|0.25|8001|32768|0|32"
    [architect]="stelterlab/phi-4-AWQ|0.17|8000|32768|0|32"
  )
  LAUNCH_ORDER=(command auditor_2 sapper_2 auditor sapper architect)
elif [ "${HEKATON_FORMATION:-default}" = "precision-swarm" ]; then
  # Formation D: "Precision Swarm" — 10 instances, ~87GB, research-augmented (Sprint 26)
  # Key insight: 14 weak 3B/7B < 10 capable models. Sapper upgraded 7B->14B.
  # Core(3) + Parallel(2) + Autonomy(5) = 10 models, ~87GB, ~9GB headroom
  # Research agent inserted between architect and sapper for Athenaeum pre-query
  # Sprint 29 fix: ALL models at 4096 minimum ctx. Support agents (worker/reasoner/
  # executor) were at 2048 which caused VLLMBackend RuntimeError on intel_swarm and
  # review_gate prompts exceeding 1792 tokens. Core debate actors stay at 8192.
  # VRAM impact: 3B models at 4096 ctx use ~0.5GB more KV cache each = ~1.5GB total.
  # Headroom reduced from 9GB to ~7.5GB — still safe.
  declare -A MODELS=(
    [worker]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.05|8020|4096|0|32"
    [reasoner]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.05|8030|4096|0|32"
    [executor]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.05|8040|4096|0|32"
    [researcher]="Qwen/Qwen2.5-3B-Instruct-AWQ|0.05|8060|4096|0|32"
    [command]="Qwen/Qwen2.5-7B-Instruct-AWQ|0.08|8050|4096|0|32"
    [auditor_2]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8011|4096|0|64"
    [sapper_2]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8010|8192|0|64"
    [auditor]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002|8192|0|64"
    [sapper]="Qwen/Qwen2.5-Coder-14B-Instruct-AWQ|0.15|8001|8192|0|64"
    [architect]="stelterlab/phi-4-AWQ|0.15|8000|8192|0|32"
  )
  LAUNCH_ORDER=(worker reasoner executor researcher command auditor_2 sapper_2 auditor sapper architect)
elif [ "${HEKATON_FORMATION:-default}" = "the-hive" ]; then
  # Formation C: "The Hive" — 14 instances, ~43GB, maximum autonomy (Sprint 23)
  # True black-box configuration: Command model replaces Claude as PM
  # Layered topology: Command dispatches to Build, Verify, Reason, Execute, Research layers
  declare -A MODELS=(
    [executor_2]="openlm-research/open_llama_3b_v2|0.04|8041|4096|0|32"
    [executor_1]="openlm-research/open_llama_3b_v2|0.04|8040|4096|0|32"
    [reasoner_4]="microsoft/Phi-4-mini-instruct|0.04|8033|4096|0|32"
    [reasoner_3]="microsoft/Phi-4-mini-instruct|0.04|8032|4096|0|32"
    [reasoner_2]="microsoft/Phi-4-mini-instruct|0.04|8031|4096|0|32"
    [reasoner_1]="microsoft/Phi-4-mini-instruct|0.04|8030|4096|0|32"
    [research]="cyankiwi/Qwen3.5-4B-AWQ-4bit|0.04|8060|8192|0|32"
    [verify_2]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8011|8192|0|64"
    [verify_1]="casperhansen/deepseek-r1-distill-qwen-7b-awq|0.08|8002|8192|0|64"
    [build_2]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8010|8192|0|64"
    [build_1]="Qwen/Qwen2.5-Coder-7B-Instruct-AWQ|0.08|8001|8192|0|64"
    [command]="Qwen/Qwen2.5-7B-Instruct-AWQ|0.08|8050|8192|0|32"
  )
  LAUNCH_ORDER=(executor_2 executor_1 reasoner_4 reasoner_3 reasoner_2 reasoner_1 research verify_2 verify_1 build_2 build_1 command)
else
  # Default: Track 2 War Room (Sprint 22 validated)
  # VALIDATED on GH200 (Sprint 22): ~96.2GB/97.9GB (98.3%), all 3 healthy at 8K ctx
  declare -A MODELS=(
    [auditor]="Qwen/Qwen2.5-Coder-14B-Instruct-AWQ|0.18|8002|8192|2|64"
    [sapper]="Qwen/Qwen2.5-Coder-32B-Instruct-AWQ|0.28|8001|8192|4|64"
    [architect]="ibnzterrell/Meta-Llama-3.3-70B-Instruct-AWQ-INT4|0.50|8000|4096|20|16"
  )
  LAUNCH_ORDER=(auditor sapper architect)
fi

# --- Optional YAML config loading ---
load_yaml_config() {
    local yaml_file="$HEKATON_ROOT/config/war-room.yaml"
    if [ ! -f "$yaml_file" ] || [ "${HEKATON_NO_YAML:-0}" = "1" ]; then
        return 1  # Fall back to hardcoded values
    fi

    # Extract persona configs from war-room.yaml via Python
    eval "$(python3 -c "
import yaml, sys
with open('$yaml_file') as f:
    cfg = yaml.safe_load(f)
personas = cfg.get('personas', {})
debate = cfg.get('debate', {})
for name, p in personas.items():
    port = p.get('port', 8000)
    util = p.get('gpu_memory_utilization', 0.10)
    # Load persona YAML for model ID
    import os
    persona_cfg = p.get('config', '')
    persona_path = os.path.join('$(dirname "$yaml_file")/..', persona_cfg)
    model = ''
    if os.path.exists(persona_path):
        with open(persona_path) as pf:
            pc = yaml.safe_load(pf)
            model = pc.get('model', {}).get('primary', '')
    if model:
        print(f'YAML_MODEL_{name.upper()}="{model}"')
        print(f'YAML_PORT_{name.upper()}={port}')
        print(f'YAML_UTIL_{name.upper()}={util}')
print(f'YAML_MAX_MODEL_LEN={debate.get("max_model_len", 4096)}')
print(f'YAML_ARCHITECT_CTX={debate.get("architect_max_model_len", 7168)}')
" 2>/dev/null)" && return 0 || return 1
}

# --- Helpers ---
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

log()  { echo -e "${CYAN}[$(date +%H:%M:%S)]${NC} $*"; }
ok()   { echo -e "${GREEN}[✓]${NC} $*"; }
warn() { echo -e "${YELLOW}[!]${NC} $*"; }
fail() { echo -e "${RED}[✗]${NC} $*"; exit 1; }

ssh_cmd() { ssh $SSH_OPTS "$SSH_USER@$GH200_IP" "$@"; }
scp_to()  { scp $SSH_OPTS -r "$1" "$SSH_USER@$GH200_IP:$2"; }

# --- GH200 Kernel Tuning (research/31) ---
tune_gh200() {
    log "Applying GH200 kernel tuning (research/31)..."

    # 1. Disable AutoNUMA — prevents kernel from migrating Python pages to HBM3e (Node 1)
    ssh_cmd "sudo sysctl -w kernel.numa_balancing=0" 2>/dev/null && \
        ok "NUMA balancing disabled (prevents HBM3e page stealing)" || \
        warn "Could not disable NUMA balancing (may need sudo)"

    # 2. Allow overcommit — lets vLLM allocate large KV caches with swap backing
    ssh_cmd "sudo sysctl -w vm.overcommit_memory=1" 2>/dev/null && \
        ok "Memory overcommit enabled" || \
        warn "Could not enable overcommit"

    # 3. Reduce swap readahead — better granularity for KV cache swap
    ssh_cmd "sudo sh -c 'echo 0 > /proc/sys/vm/page-cluster'" 2>/dev/null && \
        ok "Page-cluster set to 0 (swap readahead disabled)" || \
        warn "Could not set page-cluster"

    # 4. CPU governor — max performance on Grace cores for executor + monitoring
    ssh_cmd "sudo cpupower frequency-set -g performance 2>/dev/null || true" && \
        ok "CPU governor set to performance" || \
        warn "cpupower not available"

    # 5. Docker socket — ensure ubuntu user can access Docker without sudo
    ssh_cmd "sudo usermod -aG docker \$(whoami) 2>/dev/null || true" && \
        ok "Docker socket accessible" || \
        warn "Docker permission fix failed — may need manual sudo"

    # 6. Workspace directory — executor sandbox writes project files here
    ssh_cmd "sudo mkdir -p /workspace && sudo chown \$USER:\$USER /workspace" && \
        ok "Workspace /workspace ready" || \
        warn "Could not create /workspace"

    # 7. Log NUMA topology for evidence
    log "NUMA topology:"
    ssh_cmd "numactl -H 2>/dev/null | head -8" || warn "numactl not installed"
}

wait_for_health() {
    local name="$1" port="$2" max_wait="${3:-180}"
    local elapsed=0
    log "Waiting for $name health on port $port (max ${max_wait}s)..."
    while [ $elapsed -lt $max_wait ]; do
        if ssh_cmd "curl -sf http://localhost:$port/health" &>/dev/null; then
            ok "$name healthy after ${elapsed}s"
            return 0
        fi
        sleep 5
        elapsed=$((elapsed + 5))
        if [ $((elapsed % 30)) -eq 0 ]; then
            log "  Still waiting... ${elapsed}s / ${max_wait}s"
        fi
    done
    fail "$name failed to become healthy after ${max_wait}s"
}

# --- Validate args ---
if [ $# -lt 1 ]; then
    cat <<EOF
Usage: $0 <GH200_IP> [MODE]

Modes:
  (default)           Full setup + launch (tune, copy, launch models)
  --copy-only         Sync files only; do not launch models
  --launch            Launch models only (files already synced)
  --test              Run G2 debate test
  --test-g3           Run G3 target processing test
  --validate-g3       Run G3 + symbol validation (post-debate)
  --test-build        Run project builder (code-execute-verify)
  --test-g5           Run G5 endurance (1hr, 5+ builds, >=50% PASS)
  --test-memory       Verify memory subsystem health (pgvector, tables, embedding, retrieval)
  --test-g8           Run G8 hybrid router validation (20 missions, router active)
  --status            Check container/GPU status
  --teardown          Stop all War Room containers

Environment flags (set before calling):
  WITH_MONITORING=1   Start DCGM + Prometheus + Grafana monitoring stack
  WITH_MEMORY=1       Enable 6-tier memory system (pgvector + embedding warmup)
  HEKATON_TURBOQUANT_ENABLED=1  Enable TurboQuant KV compression (Sprint 30b)
  HEKATON_TQ_KEY_BITS=3         TQ key compression bits (default: 3)
  HEKATON_TQ_VALUE_BITS=3       TQ value compression bits (default: 3)

Examples:
  $0 1.2.3.4
  WITH_MONITORING=1 WITH_MEMORY=1 $0 1.2.3.4
  $0 1.2.3.4 --status
  $0 1.2.3.4 --turboquant                   # Enable TQ 3-bit KV compression
  HEKATON_TQ_KEY_BITS=4 $0 1.2.3.4 --turboquant  # TQ 4-bit keys
  HEKATON_FORMATION=precision-swarm-tq $0 1.2.3.4  # Full TQ formation
EOF
    exit 1
fi

GH200_IP="$1"
MODE="${2:-full}"

# --- Parse additional flags (beyond positional GH200_IP + MODE) ---
# Scans all args for --turboquant to allow: ./gh200-deploy.sh 1.2.3.4 --turboquant
#                                      and: ./gh200-deploy.sh 1.2.3.4 --launch --turboquant
for _arg in "$@"; do
    case "$_arg" in
        --turboquant)
            HEKATON_TURBOQUANT_ENABLED=1
            ;;
        --tq-key-bits=*)
            HEKATON_TQ_KEY_BITS="${_arg#*=}"
            ;;
        --tq-value-bits=*)
            HEKATON_TQ_VALUE_BITS="${_arg#*=}"
            ;;
    esac
done

# --- Auto-detect TurboQuant from formation YAML (if precision-swarm-tq selected) ---
# If the formation YAML has turboquant_global.enabled=true, activate TQ automatically.
_FORMATION_YAML="$HEKATON_ROOT/config/formations/${HEKATON_FORMATION:-precision-swarm}.yaml"
if [ "$HEKATON_TURBOQUANT_ENABLED" = "0" ] && [ -f "$_FORMATION_YAML" ]; then
    _TQ_YAML=$(python3 -c "
import yaml, sys
try:
    with open('$_FORMATION_YAML') as f:
        cfg = yaml.safe_load(f)
    tq = cfg.get('turboquant_global', {})
    if tq.get('enabled', False):
        print('1')
        k = tq.get('key_bits', 3)
        v = tq.get('value_bits', 3)
        print(k)
        print(v)
    else:
        print('0')
except Exception:
    print('0')
" 2>/dev/null)
    _TQ_LINES=($_TQ_YAML)
    if [ "${_TQ_LINES[0]:-0}" = "1" ]; then
        HEKATON_TURBOQUANT_ENABLED=1
        HEKATON_TQ_KEY_BITS="${_TQ_LINES[1]:-3}"
        HEKATON_TQ_VALUE_BITS="${_TQ_LINES[2]:-3}"
        warn "TurboQuant auto-enabled from formation YAML (${HEKATON_FORMATION}) — key_bits=${HEKATON_TQ_KEY_BITS}, value_bits=${HEKATON_TQ_VALUE_BITS}"
    fi
fi

# Log TurboQuant status
if [ "${HEKATON_TURBOQUANT_ENABLED}" = "1" ]; then
    ok "TurboQuant KV compression ENABLED — key_bits=${HEKATON_TQ_KEY_BITS}, value_bits=${HEKATON_TQ_VALUE_BITS}"
    ok "VRAM estimate: ~80GB (was ~87GB, TQ saves ~7GB KV cache)"
fi

# Remove stale host key (new GH200 instance gets new key each time)
ssh-keygen -f "$HOME/.ssh/known_hosts" -R "$GH200_IP" 2>/dev/null || true

# --- Mode: Status ---
if [ "$MODE" = "--status" ]; then
    log "Checking GH200 status at $GH200_IP..."
    echo ""
    echo "=== Docker Containers ==="
    ssh_cmd "docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'" 2>/dev/null || warn "No containers or docker not available"
    echo ""
    echo "=== GPU Memory ==="
    ssh_cmd "nvidia-smi --query-gpu=memory.used,memory.total,memory.free --format=csv,noheader,nounits" 2>/dev/null | \
        awk -F', ' '{printf "Used: %s MB / %s MB (Free: %s MB, %.1f%% used)\n", $1, $2, $3, $1/$2*100}'
    echo ""
    echo "=== Model Health ==="
    for persona in "${LAUNCH_ORDER[@]}"; do
        IFS='|' read -r model util port _ctx _offload _seqs <<< "${MODELS[$persona]}"
        if ssh_cmd "curl -sf http://localhost:$port/health" &>/dev/null; then
            ok "$persona (:$port) — healthy"
        else
            warn "$persona (:$port) — down"
        fi
    done
    exit 0
fi

# --- Mode: Teardown ---
if [ "$MODE" = "--teardown" ]; then
    log "Stopping all War Room containers..."
    for persona in "${LAUNCH_ORDER[@]}"; do
        ssh_cmd "docker rm -f vllm-$persona" 2>/dev/null && ok "Stopped $persona" || warn "$persona not running"
    done
    exit 0
fi

# --- Mode: Copy files ---
copy_files() {
    log "Syncing Hekaton files to GH200..."

    ssh_cmd "mkdir -p $REMOTE_BASE/war-room-gh200/{agents,executor,workspace,zmq_broker,memory,command,formations,monitoring,self_improve,prompt_engine,router} \
                      $REMOTE_BASE/scripts/war-room-mock \
                      $REMOTE_BASE/config/formations"

    # War Room agents (persona prompts + configs)
    scp_to "$HEKATON_ROOT/war-room-gh200/agents/" "$REMOTE_BASE/war-room-gh200/"
    ok "Persona prompts synced"

    # Executor sandbox (Docker-based code execution on Grace CPU)
    scp_to "$HEKATON_ROOT/war-room-gh200/executor/" "$REMOTE_BASE/war-room-gh200/"
    ok "Executor sandbox synced"

    # Workspace manager (project files + git tracking on LPDDR5X)
    scp_to "$HEKATON_ROOT/war-room-gh200/workspace/" "$REMOTE_BASE/war-room-gh200/"
    ok "Workspace manager synced"

    # Memory subsystem (6-tier + project store)
    scp_to "$HEKATON_ROOT/war-room-gh200/memory/" "$REMOTE_BASE/war-room-gh200/"
    ok "Memory subsystem synced"

    # Command layer (Phase 6: spec_parser, phase_orchestrator, directive_receiver)
    scp_to "$HEKATON_ROOT/war-room-gh200/command/" "$REMOTE_BASE/war-room-gh200/"
    ok "Command layer synced"

    # Formations (topology parser, runner, actor, bridge)
    scp_to "$HEKATON_ROOT/war-room-gh200/formations/" "$REMOTE_BASE/war-room-gh200/"
    ok "Formations module synced"

    # Monitoring (meta_eval, audit_log, structured_log, health, cost_tracker)
    scp_to "$HEKATON_ROOT/war-room-gh200/monitoring/" "$REMOTE_BASE/war-room-gh200/"
    ok "Monitoring module synced"

    # Self-improve (trajectory, store, prompt_gen, staging, degenerate, rollback, controller)
    scp_to "$HEKATON_ROOT/war-room-gh200/self_improve/" "$REMOTE_BASE/war-room-gh200/"
    ok "Self-improve scaffold synced"

    # Prompt engine (loader, registry, budget, differ, engine)
    scp_to "$HEKATON_ROOT/war-room-gh200/prompt_engine/" "$REMOTE_BASE/war-room-gh200/"
    ok "Prompt engine synced"

    # ZMQ broker modules (project_runner, mission_queue, etc.)
    for f in "$HEKATON_ROOT/war-room-gh200/zmq_broker/"*.py; do
        [ -f "$f" ] && scp_to "$f" "$REMOTE_BASE/war-room-gh200/zmq_broker/"
    done
    ok "ZMQ broker modules synced"

    # Router module (G8 hybrid routing)
    ssh_cmd "mkdir -p $REMOTE_BASE/war-room-gh200/router"
    for f in "$HEKATON_ROOT/war-room-gh200/router/"*.py; do
        [ -f "$f" ] && scp_to "$f" "$REMOTE_BASE/war-room-gh200/router/"
    done
    # Router config
    scp_to "$HEKATON_ROOT/config/router.yaml" "$REMOTE_BASE/config/" 2>/dev/null
    ok "Router module synced"

    # Debate scripts
    scp_to "$HEKATON_ROOT/scripts/war-room-mock/adversarial_loop_gh200.py" "$REMOTE_BASE/scripts/war-room-mock/"
    scp_to "$HEKATON_ROOT/scripts/war-room-mock/adversarial_loop.py" "$REMOTE_BASE/scripts/war-room-mock/"
    scp_to "$HEKATON_ROOT/scripts/war-room-mock/parse_verdict.py" "$REMOTE_BASE/scripts/war-room-mock/"
    ok "Debate scripts synced"

    # G8 validation script
    if [ -f "$HEKATON_ROOT/scripts/g8_gh200_validation.py" ]; then
        scp_to "$HEKATON_ROOT/scripts/g8_gh200_validation.py" "$REMOTE_BASE/scripts/"
        ok "G8 validation script synced"
    fi

    # Seed memory script (populates episodic tier with G4/G5 evidence)
    if [ -f "$HEKATON_ROOT/scripts/seed_memory.py" ]; then
        scp_to "$HEKATON_ROOT/scripts/seed_memory.py" "$REMOTE_BASE/scripts/"
        ok "Seed memory script synced"
    fi

    # G3 target payloads
    if [ -d "$HEKATON_ROOT/results/g3" ]; then
        ssh_cmd "mkdir -p $REMOTE_BASE/results/g3"
        scp_to "$HEKATON_ROOT/results/g3/curl_payload.txt" "$REMOTE_BASE/results/g3/" 2>/dev/null
        ok "G3 target payload synced"
    fi

    # Config files (YAML + SQL schema)
    if [ -d "$HEKATON_ROOT/config" ]; then
        ssh_cmd "mkdir -p $REMOTE_BASE/config/personas"
        scp_to "$HEKATON_ROOT/config/war-room.yaml" "$REMOTE_BASE/config/" 2>/dev/null
        scp_to "$HEKATON_ROOT/config/personas/" "$REMOTE_BASE/config/" 2>/dev/null
        scp_to "$HEKATON_ROOT/config/formations/" "$REMOTE_BASE/config/" 2>/dev/null
        scp_to "$HEKATON_ROOT/config/init.sql" "$REMOTE_BASE/config/" 2>/dev/null
        scp_to "$HEKATON_ROOT/config/memory_schema.sql" "$REMOTE_BASE/config/" 2>/dev/null
        ok "Config (YAML + SQL + formations) synced"
    fi

    # Docker compose for PostgreSQL
    scp_to "$HEKATON_ROOT/docker-compose.yml" "$REMOTE_BASE/"
    ok "docker-compose.yml synced"

    # Benchmark suite
    scp_to "$HEKATON_ROOT/config/benchmarks/" "$REMOTE_BASE/config/"
    ok "Benchmark configs synced"

    # Benchmark runner
    scp_to "$HEKATON_ROOT/scripts/run_benchmark.py" "$REMOTE_BASE/scripts/"
    ok "Benchmark runner synced"

    # Root-level conftest (needed for pytest imports)
    if [ -f "$HEKATON_ROOT/conftest.py" ]; then
        scp_to "$HEKATON_ROOT/conftest.py" "$REMOTE_BASE/"
        ok "conftest.py synced"
    fi

    # contracts.py (imported by project_runner)
    if [ -f "$HEKATON_ROOT/war-room-gh200/contracts.py" ]; then
        scp_to "$HEKATON_ROOT/war-room-gh200/contracts.py" "$REMOTE_BASE/war-room-gh200/"
        ok "contracts.py synced"
    fi

    # TurboQuant KV compression module (Sprint 30b — needed for heavy-hitter-tq formation)
    if [ -d "$HEKATON_ROOT/research/turboquant" ]; then
        ssh_cmd "mkdir -p $REMOTE_BASE/research/turboquant"
        scp_to "$HEKATON_ROOT/research/turboquant/__init__.py" "$REMOTE_BASE/research/turboquant/"
        scp_to "$HEKATON_ROOT/research/turboquant/core.py" "$REMOTE_BASE/research/turboquant/"
        scp_to "$HEKATON_ROOT/research/turboquant/lloyd_max.py" "$REMOTE_BASE/research/turboquant/"
        scp_to "$HEKATON_ROOT/research/turboquant/vllm_hook.py" "$REMOTE_BASE/research/turboquant/"
        scp_to "$HEKATON_ROOT/research/turboquant/memory_accounting.py" "$REMOTE_BASE/research/turboquant/"
        scp_to "$HEKATON_ROOT/research/turboquant/benchmark.py" "$REMOTE_BASE/research/turboquant/"
        ok "TurboQuant module synced"
    fi

    # Sprint 31 A/B test + analysis scripts
    if [ -f "$HEKATON_ROOT/scripts/turboquant-bench.sh" ]; then
        scp_to "$HEKATON_ROOT/scripts/turboquant-bench.sh" "$REMOTE_BASE/scripts/"
        ok "TurboQuant bench script synced"
    fi

    # Install Python dependencies for debate script + executor
    log "Installing Python dependencies..."
    ssh_cmd "pip install -q pyzmq aiohttp pyyaml litellm 2>/dev/null || pip3 install -q pyzmq aiohttp pyyaml litellm 2>/dev/null" && ok "Python deps installed (incl. litellm for G8)" || warn "Pip install may need manual attention"

    # Memory subsystem deps (WITH_MEMORY=1 only — avoids bloating minimal deploys)
    if [ "${WITH_MEMORY:-0}" = "1" ]; then
        log "Installing memory subsystem dependencies..."
        ssh_cmd "pip install -q numpy psycopg2-binary onnxruntime tokenizers huggingface_hub 2>/dev/null || \
                 pip3 install -q numpy psycopg2-binary onnxruntime tokenizers huggingface_hub 2>/dev/null" && \
            ok "Memory deps installed" || warn "Memory pip install may need manual attention"
    fi

    # Pre-pull executor sandbox images (Grace CPU runs these)
    log "Pre-pulling executor Docker images..."
    ssh_cmd "docker pull python:3.12-slim &>/dev/null &
             docker pull node:22-slim &>/dev/null &
             wait" && ok "Executor images pre-pulled" || warn "Image pre-pull may still be running"

    # Build hekaton executor images (sandbox.py expects these by default)
    log "Building executor images..."
    if [ -f "$HEKATON_ROOT/war-room-gh200/executor/Dockerfile.python" ]; then
        ssh_cmd "cd $REMOTE_BASE && docker build -t hekaton-python:latest -f war-room-gh200/executor/Dockerfile.python war-room-gh200/executor/" &>/dev/null && \
            ok "hekaton-python image built" || warn "Python image build failed — using base image"
    else
        ssh_cmd "docker tag python:3.12-slim hekaton-python:latest" && \
            ok "hekaton-python tagged from python:3.12-slim"
    fi
    if [ -f "$HEKATON_ROOT/war-room-gh200/executor/Dockerfile.node" ]; then
        ssh_cmd "cd $REMOTE_BASE && docker build -t hekaton-node:latest -f war-room-gh200/executor/Dockerfile.node war-room-gh200/executor/" &>/dev/null && \
            ok "hekaton-node image built" || warn "Node image build failed — using base image"
    else
        ssh_cmd "docker tag node:22-slim hekaton-node:latest" && \
            ok "hekaton-node tagged from node:22-slim"
    fi

    # Create convenience symlinks (matches what G2 session used)
    ssh_cmd "ln -sfn $REMOTE_BASE/war-room-gh200/agents /tmp/war-room-agents 2>/dev/null; \
             ln -sfn $REMOTE_BASE/scripts/war-room-mock /tmp/scripts/war-room-mock 2>/dev/null; \
             mkdir -p /tmp/scripts && ln -sfn $REMOTE_BASE/scripts/war-room-mock /tmp/scripts/war-room-mock 2>/dev/null; \
             mkdir -p /tmp/war-room-gh200 && ln -sfn $REMOTE_BASE/war-room-gh200/agents /tmp/war-room-gh200/agents 2>/dev/null"
    ok "Symlinks created"
}

if [ "$MODE" = "--copy-only" ]; then
    copy_files
    ok "Files synced. Run with --launch to start models."
    exit 0
fi

# --- Mode: Launch models ---
launch_models() {
    log "Pulling vLLM Docker image..."
    ssh_cmd "docker pull $DOCKER_IMAGE" && ok "Image ready" || fail "Docker pull failed"

    # Clean any existing containers
    log "Cleaning old containers..."
    for persona in "${LAUNCH_ORDER[@]}"; do
        ssh_cmd "docker rm -f vllm-$persona" 2>/dev/null || true
    done

    # Launch sequentially, smallest first
    log "Launching War Room models (sequential, smallest first)..."
    echo ""
    for persona in "${LAUNCH_ORDER[@]}"; do
        IFS='|' read -r model util port persona_ctx offload_gb max_seqs <<< "${MODELS[$persona]}"

        # Use per-persona ctx from MODELS array; fall back to global MAX_MODEL_LEN
        PERSONA_CTX="${persona_ctx:-$MAX_MODEL_LEN}"
        [ "$PERSONA_CTX" = "0" ] && PERSONA_CTX="$MAX_MODEL_LEN"
        offload_gb="${offload_gb:-0}"
        max_seqs="${max_seqs:-256}"

        log "Launching $persona — $model (util=$util, port=$port, ctx=$PERSONA_CTX, offload=${offload_gb}GB, seqs=$max_seqs)"

        # Build optimization flags
        OPT_FLAGS=""
        [ "$HEKATON_PREFIX_CACHE" = "1" ] && OPT_FLAGS="$OPT_FLAGS --enable-prefix-caching"
        [ "$HEKATON_FP8_KV" = "1" ] && OPT_FLAGS="$OPT_FLAGS --kv-cache-dtype fp8"
        # Sprint 11: per-persona cpu-offload — push model weights to LPDDR5X via NVLink-C2C
        if [ "$HEKATON_CPU_OFFLOAD" = "1" ] && [ "$offload_gb" -gt 0 ] 2>/dev/null; then
            OPT_FLAGS="$OPT_FLAGS --cpu-offload-gb $offload_gb"
        fi
        # Per-persona max_num_seqs — reduces warmup OOM risk on small-util models
        OPT_FLAGS="$OPT_FLAGS --max-num-seqs $max_seqs"

        # Docker memory flags: --memory=0 unlocks full LPDDR5X access for weight offload + KV
        # --shm-size=64g gives PyTorch adequate shared memory for tensor ops
        DOCKER_MEM_FLAGS="--memory=0 --shm-size=64g"

        # Determine quantization: AWQ models use awq_marlin, FP16 models use auto
        QUANT_FLAG="--quantization awq_marlin"
        case "$model" in
            *AWQ*|*awq*) QUANT_FLAG="--quantization awq_marlin" ;;
            *Phi-4-mini*|*phi-4-mini*|*Llama-3.2*|*SmolLM*) QUANT_FLAG="" ;;  # FP16 models — no quantization
            *) QUANT_FLAG="--quantization auto" ;;  # Let vLLM auto-detect
        esac

        # Strip instance suffix for served-model-name (sapper_1 → sapper)
        SERVED_NAME="${persona%%_[0-9]*}"

        # --- TurboQuant env vars for this persona (Sprint 30b) ---
        # Global TQ flag: propagate to vLLM container so vllm_hook.py can read it.
        # Per-persona override: check formation YAML turboquant section if available.
        TQ_ENV_FLAGS=""
        if [ "${HEKATON_TURBOQUANT_ENABLED}" = "1" ]; then
            # Default: use global bits
            _TQ_KEY_BITS="$HEKATON_TQ_KEY_BITS"
            _TQ_VALUE_BITS="$HEKATON_TQ_VALUE_BITS"
            # Per-persona override from formation YAML (if persona section has turboquant.key_bits)
            if [ -f "$_FORMATION_YAML" ]; then
                _PERSONA_TQ=$(python3 -c "
import yaml, sys
try:
    with open('$_FORMATION_YAML') as f:
        cfg = yaml.safe_load(f)
    persona = cfg.get('personas', {}).get('$persona', {})
    tq = persona.get('turboquant', {})
    if not tq.get('enabled', True):
        print('disabled')
    else:
        print(tq.get('key_bits', $HEKATON_TQ_KEY_BITS))
        print(tq.get('value_bits', $HEKATON_TQ_VALUE_BITS))
except Exception:
    print($HEKATON_TQ_KEY_BITS)
    print($HEKATON_TQ_VALUE_BITS)
" 2>/dev/null)
                _FIRST=$(echo "$_PERSONA_TQ" | head -1)
                if [ "$_FIRST" = "disabled" ]; then
                    # This persona has TQ explicitly disabled
                    TQ_ENV_FLAGS="-e HEKATON_TURBOQUANT_ENABLED=0"
                else
                    _TQ_KEY_BITS=$(echo "$_PERSONA_TQ" | sed -n '1p')
                    _TQ_VALUE_BITS=$(echo "$_PERSONA_TQ" | sed -n '2p')
                    TQ_ENV_FLAGS="-e HEKATON_TURBOQUANT_ENABLED=1 -e HEKATON_TQ_KEY_BITS=${_TQ_KEY_BITS} -e HEKATON_TQ_VALUE_BITS=${_TQ_VALUE_BITS}"
                fi
            else
                TQ_ENV_FLAGS="-e HEKATON_TURBOQUANT_ENABLED=1 -e HEKATON_TQ_KEY_BITS=${_TQ_KEY_BITS} -e HEKATON_TQ_VALUE_BITS=${_TQ_VALUE_BITS}"
            fi
        fi

        # --- VRAM accounting: adjust gpu-memory-utilization if TQ enabled ---
        # TQ frees ~7GB KV cache across all models. For VRAM accounting, the formation
        # YAML kv_compressed_gb field is the ground truth. Here we note the reduction
        # but do NOT automatically lower util — vLLM gpu_memory_utilization controls
        # weight+activation VRAM reservation, not KV size directly. TQ operates at the
        # KV cache write/read level via vllm_hook.py. No util change needed.
        # (vllm_hook.py uses the env vars above to enable TQ within the container.)

        # CUDA graphs: enabled for heavy-hitter-tq (Sprint 31), disabled for others.
        # --enforce-eager disables CUDA graphs (10-30% decode latency penalty).
        # TQ formations with 32K context benefit most from CUDA graph acceleration.
        EAGER_FLAG="--enforce-eager"
        if [ "${HEKATON_FORMATION:-default}" = "heavy-hitter-tq" ]; then
            EAGER_FLAG=""  # Let CUDA graphs run — Sprint 31 hardware optimization
        fi

        # KV offloading: NVLink-C2C to LPDDR5X (GH200 exclusive, 450 GB/s)
        # Set HEKATON_KV_OFFLOAD_GB=50 to enable KV cache overflow to CPU memory.
        KV_OFFLOAD_FLAG=""
        if [ "${HEKATON_KV_OFFLOAD_GB:-0}" -gt 0 ] 2>/dev/null; then
            KV_OFFLOAD_FLAG="--kv-offloading-size ${HEKATON_KV_OFFLOAD_GB}"
        fi

        ssh_cmd "docker run -d \
            --name vllm-$persona \
            --gpus all \
            -p $port:8000 \
            --ipc=host \
            $DOCKER_MEM_FLAGS \
            -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
            $TQ_ENV_FLAGS \
            $DOCKER_IMAGE \
            $model \
            --served-model-name $SERVED_NAME \
            $QUANT_FLAG \
            --gpu-memory-utilization $util \
            --max-model-len $PERSONA_CTX \
            $EAGER_FLAG \
            --trust-remote-code \
            --dtype float16 \
            --port 8000 $KV_OFFLOAD_FLAG $OPT_FLAGS" || fail "Failed to launch $persona"

        # Large models (14B+) get more startup time; small models are fast
        if echo "$model" | grep -qE '70B|32B|14B'; then
            wait_for_health "$persona" "$port" 420
        else
            wait_for_health "$persona" "$port" 180
        fi
        echo ""
    done

    ok "All ${#LAUNCH_ORDER[@]} War Room models are live!"
    echo ""

    # GPU summary
    echo "=== GPU Memory ==="
    ssh_cmd "nvidia-smi --query-gpu=memory.used,memory.total,memory.free --format=csv,noheader,nounits" | \
        awk -F', ' '{printf "Used: %s MB / %s MB (Free: %s MB, %.1f%% used)\n", $1, $2, $3, $1/$2*100}'
}

if [ "$MODE" = "--launch" ]; then
    launch_models
    exit 0
fi

# --- Mode: Test ---
if [ "$MODE" = "--test" ]; then
    log "Running G2 debate test on GH200..."
    ssh_cmd "cd $REMOTE_BASE && python3 scripts/war-room-mock/adversarial_loop_gh200.py \
        --task 'Write a Python function that reverses a linked list in place.' \
        --vllm-host localhost \
        --agents-dir $REMOTE_BASE/war-room-gh200/agents"
    exit $?
fi

# --- Mode: Test G3 (target processing) ---
if [ "$MODE" = "--test-g3" ]; then
    log "Running G3 target processing test on GH200..."
    # Ensure payload is on GH200
    if ! ssh_cmd "test -f $REMOTE_BASE/results/g3/curl_payload.txt"; then
        log "Syncing G3 payload..."
        ssh_cmd "mkdir -p $REMOTE_BASE/results/g3"
        scp_to "$HEKATON_ROOT/results/g3/curl_payload.txt" "$REMOTE_BASE/results/g3/"
    fi
    ssh_cmd "cd $REMOTE_BASE && python3 scripts/war-room-mock/adversarial_loop_gh200.py \
        --gate g3 \
        --task 'Analyze this binary target and produce a security-focused SITREP.' \
        --target-payload $REMOTE_BASE/results/g3/curl_payload.txt \
        --save-sitrep $REMOTE_BASE/results/g3/sitrep_gh200.json \
        --vllm-host localhost \
        --agents-dir $REMOTE_BASE/war-room-gh200/agents"
    EXIT=$?
    # Pull results back
    log "Pulling SITREP back to Hetzner..."
    mkdir -p "$HEKATON_ROOT/results/g3"
    scp $SSH_OPTS "$SSH_USER@$GH200_IP:$REMOTE_BASE/results/g3/sitrep_gh200.json" \
        "$HEKATON_ROOT/results/g3/" 2>/dev/null || warn "Could not pull sitrep JSON"
    # Also pull evidence file (most recent)
    EVIDENCE_REMOTE=$(ssh_cmd "ls -t $REMOTE_BASE/results/g3/evidence_*.json 2>/dev/null | head -1")
    if [ -n "$EVIDENCE_REMOTE" ]; then
        scp $SSH_OPTS "$SSH_USER@$GH200_IP:$EVIDENCE_REMOTE" \
            "$HEKATON_ROOT/results/g3/" 2>/dev/null || warn "Could not pull evidence JSON"
    fi
    exit $EXIT
fi

# --- Mode: Validate G3 (test-g3 + post-debate symbol validation) ---
if [ "$MODE" = "--validate-g3" ]; then
    log "Running G3 target processing + symbol validation..."

    # Step 1: Run the debate on GH200 (same as --test-g3)
    if ! ssh_cmd "test -f $REMOTE_BASE/results/g3/curl_payload.txt"; then
        log "Syncing G3 payload..."
        ssh_cmd "mkdir -p $REMOTE_BASE/results/g3"
        scp_to "$HEKATON_ROOT/results/g3/curl_payload.txt" "$REMOTE_BASE/results/g3/"
    fi
    ssh_cmd "cd $REMOTE_BASE && python3 scripts/war-room-mock/adversarial_loop_gh200.py \
        --gate g3 \
        --task 'Analyze this binary target and produce a security-focused SITREP.' \
        --target-payload $REMOTE_BASE/results/g3/curl_payload.txt \
        --save-sitrep $REMOTE_BASE/results/g3/sitrep_gh200.json \
        --vllm-host localhost \
        --agents-dir $REMOTE_BASE/war-room-gh200/agents"
    DEBATE_EXIT=$?

    # Step 2: Pull results back to Hetzner
    log "Pulling results back to Hetzner..."
    mkdir -p "$HEKATON_ROOT/results/g3"
    scp $SSH_OPTS "$SSH_USER@$GH200_IP:$REMOTE_BASE/results/g3/sitrep_gh200.json" \
        "$HEKATON_ROOT/results/g3/" 2>/dev/null || warn "Could not pull sitrep JSON"
    EVIDENCE_REMOTE=$(ssh_cmd "ls -t $REMOTE_BASE/results/g3/evidence_*.json 2>/dev/null | head -1")
    if [ -n "$EVIDENCE_REMOTE" ]; then
        EVIDENCE_FILE=$(basename "$EVIDENCE_REMOTE")
        scp $SSH_OPTS "$SSH_USER@$GH200_IP:$EVIDENCE_REMOTE" \
            "$HEKATON_ROOT/results/g3/" 2>/dev/null || warn "Could not pull evidence JSON"
    fi

    # Step 3: Run symbol validation locally on Hetzner
    # NOTE: This requires /usr/bin/curl (or target binary) to be present on THIS machine.
    # nm -D runs locally against the Hetzner copy of the binary, which is the same x86-64
    # binary used to generate curl_payload.txt. If the GH200 is aarch64, the binary on
    # Hetzner is still the correct ground truth since the payload was generated here.
    log "Running post-debate symbol validation..."
    EVIDENCE_LOCAL=""
    if [ -n "${EVIDENCE_FILE:-}" ] && [ -f "$HEKATON_ROOT/results/g3/$EVIDENCE_FILE" ]; then
        EVIDENCE_LOCAL="$HEKATON_ROOT/results/g3/$EVIDENCE_FILE"
    elif [ -f "$HEKATON_ROOT/results/g3/sitrep_gh200.json" ]; then
        EVIDENCE_LOCAL="$HEKATON_ROOT/results/g3/sitrep_gh200.json"
    fi

    if [ -z "$EVIDENCE_LOCAL" ]; then
        warn "No evidence JSON found — cannot run symbol validation"
        exit $DEBATE_EXIT
    fi

    python3 "$HEKATON_ROOT/scripts/post_debate_validate.py" "$EVIDENCE_LOCAL"
    VALIDATE_EXIT=$?

    if [ $VALIDATE_EXIT -eq 0 ]; then
        ok "G3 Symbol Validation: ALL CRITERIA PASS"
    else
        warn "G3 Symbol Validation: CRITERIA FAILED (exit $VALIDATE_EXIT)"
    fi

    # Exit with worst of debate + validation
    [ $DEBATE_EXIT -ne 0 ] && exit $DEBATE_EXIT
    exit $VALIDATE_EXIT
fi

# --- Mode: Test G5 Endurance (project-build rotation) ---
if [ "$MODE" = "--test-g5" ]; then
    log "Running G5 endurance test on GH200 (1hr, 5+ builds, ≥50% PASS rate)..."
    ssh_cmd "cd $REMOTE_BASE && python3 scripts/war-room-mock/g5_endurance.py \
        --host localhost \
        --duration 1 \
        --missions 5 \
        --pass-rate 0.50 \
        --config $REMOTE_BASE/config/war-room.yaml \
        --output-dir $REMOTE_BASE/results/g5 \
        --agents-dir $REMOTE_BASE/war-room-gh200/agents"
    exit $?
fi

# --- Mode: Test Build (project builder with code-execute-verify) ---
if [ "$MODE" = "--test-build" ]; then
    log "Running project builder test on GH200 (code-execute-verify loop)..."
    ssh_cmd "cd $REMOTE_BASE && python3 war-room-gh200/zmq_broker/project_runner.py \
        --goal 'Build a Flask REST API with /health and /users endpoints, including pytest tests' \
        --vllm-host localhost \
        --language python \
        --agents-dir $REMOTE_BASE/war-room-gh200/agents"
    exit $?
fi

# --- Mode: Test Memory (verify memory subsystem on GH200) ---
if [ "$MODE" = "--test-memory" ]; then
    log "Testing memory subsystem on GH200..."

    # 1. Check pgvector
    ssh_cmd "PGPASSWORD=${HEKATON_DB_PASSWORD:-hekaton} psql -h localhost -p 5470 -U hekaton \
        -c 'SELECT extversion FROM pg_extension WHERE extname = $$vector$$;'" && \
        ok "pgvector extension active" || fail "pgvector not installed"

    # 2. Check memory tables
    ssh_cmd "PGPASSWORD=${HEKATON_DB_PASSWORD:-hekaton} psql -h localhost -p 5470 -U hekaton \
        -c 'SELECT COUNT(*) AS episodes FROM memory_episodes;
            SELECT COUNT(*) AS patterns FROM memory_semantic_patterns;
            SELECT COUNT(*) AS facts FROM memory_knowledge_facts;'" && \
        ok "Memory tables accessible" || fail "Memory tables not found — run with WITH_MEMORY=1 first"

    # 3. Check embedding engine
    ssh_cmd "cd $REMOTE_BASE && python3 -c \"
import sys; sys.path.insert(0, 'war-room-gh200')
from memory.embedding import EmbeddingEngine
e = EmbeddingEngine()
vec = e.embed_text('test query')
print(f'Embedding: {len(vec)} dims, norm={sum(v*v for v in vec):.4f}')
\"" && ok "Embedding engine OK" || fail "Embedding engine failed"

    # 4. Test retrieval
    ssh_cmd "cd $REMOTE_BASE && python3 -c \"
import sys; sys.path.insert(0, 'war-room-gh200')
from memory.store import MemoryStore
from memory.embedding import EmbeddingEngine
from memory.retrieval import MemoryRetriever
store = MemoryStore('postgresql://hekaton:${HEKATON_DB_PASSWORD:-hekaton}@localhost:5470/hekaton')
engine = EmbeddingEngine()
retriever = MemoryRetriever(store, engine)
ctx = retriever.retrieve_context('Build a Flask REST API', 'python-app')
print(f'Retrieved: {len(ctx)} chars')
if ctx: print(ctx[:200])
store.close()
\"" && ok "Memory retrieval works" || warn "Memory retrieval failed"

    exit 0
fi

# --- Mode: Test G8 (hybrid router validation — 20 missions) ---
if [ "$MODE" = "--test-g8" ]; then
    G8_MISSIONS=${HEKATON_G8_MISSIONS:-5}
    log "Running G8 hybrid router validation on GH200 ($G8_MISSIONS missions, router active)..."

    # Ensure GEMINI_API_KEY is available on GH200
    if [ -z "${GEMINI_API_KEY:-}" ]; then
        source .env 2>/dev/null || { cp .env.example .env; source .env; }
    fi
    if [ -z "${GEMINI_API_KEY:-}" ]; then
        fail "GEMINI_API_KEY not set — source .env 2>/dev/null || { cp .env.example .env; source .env; }
    fi

    # Transfer GEMINI_API_KEY to GH200 as file-based secret (not exposed as CLI arg)
    ssh_cmd "mkdir -p /tmp/hekaton && echo '$GEMINI_API_KEY' > /tmp/hekaton/.gemini_key && chmod 600 /tmp/hekaton/.gemini_key"

    # Run the G8 validation script
    ssh_cmd "cd $REMOTE_BASE && \
        GEMINI_API_KEY=\$(cat /tmp/hekaton/.gemini_key) \
        python3 scripts/g8_gh200_validation.py \
            --host localhost \
            --missions $G8_MISSIONS \
            --output-dir $REMOTE_BASE/results/g8 \
            --agents-dir $REMOTE_BASE/war-room-gh200/agents \
            --config $REMOTE_BASE/config/router.yaml"

    # Pull results back to Hetzner
    log "Pulling G8 results..."
    mkdir -p "$HEKATON_ROOT/results/g8"
    scp -r $SSH_OPTS "$SSH_USER@$GH200_IP:$REMOTE_BASE/results/g8/" "$HEKATON_ROOT/results/" 2>/dev/null && \
        ok "G8 results pulled to results/g8/" || warn "Could not pull results"

    exit $?
fi

# --- Mode: Full (default) ---
log "=== Full GH200 War Room Deployment ==="
echo ""

# Ensure HEKATON_MASTER_KEY is set (required for SITREP encryption)
if [ -z "${HEKATON_MASTER_KEY:-}" ]; then
    HEKATON_MASTER_KEY=$(openssl rand -hex 32)
    warn "Generated ephemeral HEKATON_MASTER_KEY (SITREPs encrypted for this session only)"
fi

# Step 1: Verify SSH connectivity
log "Verifying SSH to $GH200_IP..."
ssh_cmd "hostname && nvidia-smi --query-gpu=name,memory.total --format=csv,noheader" || fail "SSH failed"
ok "SSH connected"
echo ""

# Step 2: GH200 kernel tuning (BEFORE model launch)
tune_gh200
echo ""

# Step 2b: Create /workspace directory (ProjectWorkspace writes here)
log "Creating /workspace directory..."
ssh_cmd "sudo mkdir -p /workspace && sudo chmod 777 /workspace" && \
    ok "/workspace ready" || warn "/workspace creation failed — ProjectWorkspace may error"
echo ""

# Step 3: Copy files
copy_files
echo ""

# Step 3b: Start PostgreSQL (must be running before missions)
log "Starting PostgreSQL..."
ssh_cmd "cd $REMOTE_BASE && HEKATON_DB_PASSWORD=${HEKATON_DB_PASSWORD:-hekaton} docker compose up -d postgres" 2>/dev/null && \
    ok "PostgreSQL starting" || warn "PostgreSQL launch failed — missions won't track"
# Wait for healthcheck
ssh_cmd "for i in \$(seq 1 15); do docker exec hekaton-postgres pg_isready -U hekaton >/dev/null 2>&1 && break || sleep 2; done" && \
    ok "PostgreSQL healthy" || warn "PostgreSQL healthcheck timed out"

# Step 3c: pgvector extension check (idempotent — CREATE IF NOT EXISTS)
# Runs on GH200 via docker exec — NOT locally on Hetzner
echo "[hekaton] Checking pgvector extension..."
ssh_cmd "docker exec hekaton-postgres psql -U hekaton -c 'CREATE EXTENSION IF NOT EXISTS vector;'" 2>/dev/null \
    && ok "pgvector extension ready" \
    || echo "[hekaton] pgvector: WARN (may need manual install — run: docker exec -it hekaton-postgres psql -U hekaton -c 'CREATE EXTENSION IF NOT EXISTS vector;')"
echo ""

# Step 3d: Verify GEMINI_API_KEY for API-support formations (heavy-hitter, heavy-hitter-tq)
case "${HEKATON_FORMATION:-default}" in
    heavy-hitter|heavy-hitter-tq)
        if [ -z "${GEMINI_API_KEY:-}" ]; then
            warn "GEMINI_API_KEY not set — API support roles (researcher, worker, reasoner, executor) will not work"
            warn "Set GEMINI_API_KEY or export from your .env file"
        else
            ok "GEMINI_API_KEY available for API support roles"
        fi
        ;;
esac

# Step 3e: Ensure symlinks exist (needed even if --copy-only was run separately)
ssh_cmd "mkdir -p /tmp/scripts /tmp/war-room-gh200 && \
         ln -sfn $REMOTE_BASE/war-room-gh200/agents /tmp/war-room-agents 2>/dev/null; \
         ln -sfn $REMOTE_BASE/scripts/war-room-mock /tmp/scripts/war-room-mock 2>/dev/null; \
         ln -sfn $REMOTE_BASE/war-room-gh200/agents /tmp/war-room-gh200/agents 2>/dev/null" && \
    ok "Symlinks verified" || warn "Symlink creation failed"

# Step 3f: Apply memory schema SQL (idempotent — IF NOT EXISTS)
if [ "${WITH_MEMORY:-1}" = "1" ]; then
    ssh_cmd "docker exec hekaton-postgres psql -U hekaton -d hekaton -f $REMOTE_BASE/config/memory_schema.sql" 2>/dev/null && \
        ok "Memory schema initialized" || warn "Memory schema may need manual run"
fi
echo ""

# Step 4: Launch models
launch_models
echo ""

# Step 4a: Build executor images + fix Docker socket (Sprint 12 — offline sandbox)
log "Building executor Docker images on GH200..."
ssh_cmd "cd $REMOTE_BASE && docker build -f war-room-gh200/executor/Dockerfile.node -t hekaton-node:latest . 2>&1 | tail -3" && \
    ok "hekaton-node:latest built" || warn "Node executor image build failed"
ssh_cmd "cd $REMOTE_BASE && docker build -f war-room-gh200/executor/Dockerfile.python -t hekaton-python:latest . 2>&1 | tail -3" && \
    ok "hekaton-python:latest built" || fail "Python executor image build failed"
# Fix Docker socket permissions (needed for sandbox execution by non-root user)
ssh_cmd "sudo usermod -aG docker \$(whoami) 2>/dev/null || true" && \
    ok "Docker socket permissions fixed" || warn "Docker socket group add failed (may need manual fix)"
echo ""

# Step 4b: Memory tier activation (WITH_MEMORY=1 only)
if [ "${WITH_MEMORY:-0}" = "1" ]; then
    # 4b-i: Load memory schema into PostgreSQL
    log "Loading memory schema..."
    ssh_cmd "PGPASSWORD=${HEKATON_DB_PASSWORD:-hekaton} psql -h localhost -p 5470 -U hekaton \
        -f $REMOTE_BASE/config/init.sql 2>/dev/null" && \
        ok "Memory schema loaded (4 tiers)" || \
        warn "Memory schema load failed — tables may already exist or DB not running"

    # 4b-ii: Warm embedding model (downloads ONNX model on first run)
    log "Warming embedding model..."
    ssh_cmd "cd $REMOTE_BASE && python3 -c \"
import sys; sys.path.insert(0, 'war-room-gh200')
from memory.embedding import EmbeddingEngine
e = EmbeddingEngine()
print(f'Embedding OK: {len(e.embed_text(\"test\"))} dims')
\"" && ok "Embedding engine warm" || \
        warn "Embedding warmup failed — model may need manual download"

    # 4b-iii: Seed episodic memory (idempotent — skips existing mission_ids)
    log "Seeding memory with G4/G5 episodes..."
    ssh_cmd "cd $REMOTE_BASE && python3 scripts/seed_memory.py \
        --database-url postgresql://hekaton:${HEKATON_DB_PASSWORD:-hekaton}@localhost:5470/hekaton \
        2>/dev/null" && \
        ok "Memory seeded (25 episodes + 5 knowledge facts)" || \
        warn "Memory seed failed — may need manual run"

    echo ""
fi

# Step 5: Launch monitoring containers (Grace CPU)
if [ "${WITH_MONITORING:-0}" = "1" ]; then
    echo "[hekaton] Starting monitoring stack..."
    docker compose -f "$HEKATON_ROOT/war-room-gh200/monitoring/docker-compose.monitoring.yml" up -d
    echo "[hekaton] Waiting for monitoring health..."
    sleep 5
    curl -sf http://localhost:9090/-/healthy > /dev/null && echo "[hekaton] Prometheus: OK" || echo "[hekaton] Prometheus: WARN"
    curl -sf http://localhost:3000/api/health > /dev/null && echo "[hekaton] Grafana: OK" || echo "[hekaton] Grafana: WARN"
    echo ""
fi

# Step 6: Launch always-on Grace CPU telemetry containers (DCGM + Node Exporter)
log "Launching Grace CPU telemetry containers..."

# DCGM Exporter — GPU telemetry on :9400
ssh_cmd "docker rm -f dcgm-exporter 2>/dev/null; \
    docker run -d --name dcgm-exporter --gpus all \
    --restart unless-stopped \
    --cpuset-cpus=65 \
    -p 9400:9400 \
    nvcr.io/nvidia/k8s/dcgm-exporter:4.5.2-4.8.1-distroless" && \
    ok "DCGM Exporter running on :9400" || warn "DCGM Exporter launch failed (non-fatal)"

# Node Exporter — Grace CPU metrics on :9100
ssh_cmd "docker rm -f node-exporter 2>/dev/null; \
    docker run -d --name node-exporter \
    --restart unless-stopped \
    --cpuset-cpus=66 \
    -p 9100:9100 \
    prom/node-exporter:latest" && \
    ok "Node Exporter running on :9100" || warn "Node Exporter launch failed (non-fatal)"
echo ""

# Step 7: Launch observability (app metrics :9401, health :9402, structured logging)
log "Starting Hekaton observability layer..."
ssh_cmd "cd $REMOTE_BASE && python3 -c \"
from war_room_gh200.monitoring.structured_log import configure_logging
from war_room_gh200.monitoring.app_metrics import HekatonMetrics
from war_room_gh200.monitoring.health import start_health_server
from war_room_gh200.monitoring.audit_log import AuditLog, DEPLOY_COMPLETE

# Structured JSON logging
configure_logging()

# App metrics on :9401
metrics = HekatonMetrics()
metrics.start()

# Health endpoint on :9402
start_health_server(port=9402)

# Audit log
try:
    audit = AuditLog()
    audit.ensure_schema()
    audit.log(DEPLOY_COMPLETE, details={'ip': '$GH200_IP', 'models': 3})
except Exception as e:
    print(f'Audit log init skipped (no PG): {e}')

print('Observability layer initialized')
\" 2>/dev/null" && ok "Observability: metrics :9401, health :9402" || \
    warn "Observability startup deferred (will init with referee)"

# Step 8: Summary
echo "============================================="
ok "GH200 War Room deployed at $GH200_IP"
echo "============================================="
echo ""
echo "Persona ports:"
for persona in "${LAUNCH_ORDER[@]}"; do
    IFS='|' read -r model util port _ctx <<< "${MODELS[$persona]}"
    echo "  $persona → :$port ($model)"
done
echo ""
echo "Run debate test:"
echo "  $0 $GH200_IP --test"
echo ""
echo "Deploy with monitoring + memory:"
echo "  WITH_MONITORING=1 WITH_MEMORY=1 $0 $GH200_IP"
echo ""
echo "SSH tunnel (vLLM ports) from Hetzner:"
echo "  ssh -L 8000:localhost:8000 -L 8001:localhost:8001 -L 8002:localhost:8002 $SSH_USER@$GH200_IP"
echo ""
echo "Dashboard tunnel (PostgreSQL on GH200 → Hetzner dashboard):"
echo "  ssh -fNL 5470:localhost:5432 $SSH_USER@$GH200_IP"
echo "  # Then hekaton.your-domain.example.com connects to localhost:5470 for live debate data"
echo ""
echo "Teardown:"
echo "  $0 $GH200_IP --teardown"
