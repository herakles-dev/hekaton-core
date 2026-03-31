# Sprint 31 Orchestrator Runbook

> Step-by-step guide for Claude to execute Sprint 31 on a fresh Lambda GH200.
> Every command, every check, every decision point.
> **Formation:** heavy-hitter-tq (6 local + 4 API, 32B Sapper, TQ 3-bit, 32K ctx)
> **Budget:** ~$12 (6 hrs @ $1.99/hr)
> **Spec:** docs/SPRINT31_GH200_SPEC.md

---

## Pre-Flight (before GPU, on Hetzner)

```bash
# 1. Ensure secrets are loaded
cp .env.example .env && source .env  # see .env.example

# 2. Run tests — must be 0 failures
cd $PROJECT_ROOT && python3 -m pytest tests/ --tb=no -q

# 3. Verify formation YAML exists
ls config/formations/heavy-hitter-tq.yaml

# 4. Verify deploy script has heavy-hitter-tq entry
grep "heavy-hitter-tq" scripts/gh200-deploy.sh | head -3

# 5. Verify GEMINI_API_KEY is set (needed for 4 API support roles)
echo "GEMINI_API_KEY: ${GEMINI_API_KEY:+SET}"
```

---

## Phase 0: Acquire + Deploy GH200

### Step 0a: Launch Instance

```bash
# Start the auto-launch poller (catches GH200 availability and spins it up)
cp .env.example .env && source .env  # see .env.example
# Use the Lambda API poller from Sprint 30 — it polls every 5s and auto-launches
# When it completes, IP is in /tmp/gh200-ip.txt
```

Or manually:
```bash
curl -s -X POST \
  -H "Authorization: Bearer $LAMBDA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"region_name":"us-east-3","instance_type_name":"gpu_1x_gh200","ssh_key_names":["your-ssh-key"],"name":"hekaton-sprint31"}' \
  "https://cloud.lambdalabs.com/api/v1/instance-operations/launch"
```

### Step 0b: Deploy

```bash
export GH200_IP="<IP_FROM_LAUNCH>"

# Full deploy: tune kernel, sync files, start PG, launch 6 models
cp .env.example .env && source .env  # see .env.example
HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh $GH200_IP
```

### Step 0c: Verify

```bash
ssh ubuntu@$GH200_IP "
  nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader
  for port in 8000 8001 8002 8010 8011 8050; do
    curl -sf http://localhost:\$port/health > /dev/null && echo \"OK :\$port\" || echo \"FAIL :\$port\"
  done
"
```

**Gate:** 6/6 healthy, VRAM < 78GB, all ports responding.

**If CUDA graphs crash a model:** Re-add `--enforce-eager` for that specific model only. Log which model and context size failed. This is data for Phase 3.

---

## Phase 1: TurboQuant Quality A/B

**Question:** Does TQ-3bit KV maintain debate quality?

```bash
# Set env vars on GH200
export PYTHONPATH=/tmp/hekaton/war-room-gh200:/tmp/hekaton/scripts/war-room-mock:/tmp/hekaton
export HEKATON_DB_PASSWORD="${HEKATON_DB_PASSWORD}"  # set in .env
export GEMINI_API_KEY="${GEMINI_API_KEY}"  # set in .env

# Run A: FP16 KV (TQ disabled — default)
mkdir -p results/s31_tq_baseline
HEKATON_SKIP_PLANNING_SWARM=1 HEKATON_SKIP_MEMORY=1 \
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "Build a REST API for a bookstore with inventory, orders, and search by title/author" \
  --vllm-host localhost --language python --output-dir results/s31_tq_baseline

# Run B: TQ-3bit (enable via env)
mkdir -p results/s31_tq_treatment
HEKATON_TURBOQUANT_ENABLED=1 HEKATON_SKIP_PLANNING_SWARM=1 HEKATON_SKIP_MEMORY=1 \
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "Build a REST API for a bookstore with inventory, orders, and search by title/author" \
  --vllm-host localhost --language python --output-dir results/s31_tq_treatment
```

**Analyze:** `python3 analyze-results.py 'results/s31_tq_*/debate_*.jsonl'`
**Gate:** PASS rate delta < 5%

---

## Phase 2: 32B Sapper on Pinball

**Question:** Can 32B Sapper handle what 14B couldn't (0/19 in Sprint 30)?

```bash
mkdir -p results/s31_pinball_32b
HEKATON_SKIP_MEMORY=1 \
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "Build a pinball game with HTML5 Canvas: ball physics with gravity and bouncing, 3 flippers controlled by keyboard, 5 bumpers with scoring, a lives system (3 lives), a high score display, and basic sound effects using Web Audio API" \
  --vllm-host localhost --language node --output-dir results/s31_pinball_32b
```

**Gate:** >= 3/8 tasks PASS (vs 0/19 at 14B)

---

## Phase 3: CUDA Graph Benchmark

**Question:** How much does removing --enforce-eager improve decode latency?

```bash
# Test with a standardized prompt on each model
for port in 8000 8001 8002 8010 8011 8050; do
  MODEL=$(curl -s http://localhost:$port/v1/models | python3 -c "import json,sys; print(json.load(sys.stdin)['data'][0]['id'])")
  echo "Testing $MODEL on :$port"

  # Measure tokens/sec
  START=$(date +%s%N)
  curl -s http://localhost:$port/v1/completions \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"$MODEL\",\"prompt\":\"Write a Python function that implements binary search on a sorted array. Include docstring and type hints. Then write 5 test cases.\",\"max_tokens\":500,\"temperature\":0.7}" \
    | python3 -c "import json,sys; d=json.load(sys.stdin); u=d.get('usage',{}); print(f'  tokens={u.get(\"completion_tokens\",0)} prompt={u.get(\"prompt_tokens\",0)}')"
  END=$(date +%s%N)
  ELAPSED=$(( (END - START) / 1000000 ))
  echo "  time=${ELAPSED}ms"
  echo ""
done
```

**Gate:** >= 10% throughput improvement vs Sprint 30's --enforce-eager numbers.

**If a model crashes with CUDA graphs:** Add `--enforce-eager` for that model only, document which model/context combo is incompatible.

---

## Phase 4: Memory A/B

```bash
# Run A: Memory OFF
mkdir -p results/s31_memory_baseline
HEKATON_SKIP_MEMORY=1 \
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "Build a chat application with WebSocket server, message history with SQLite, user presence tracking, typing indicators, and tests" \
  --vllm-host localhost --language python --output-dir results/s31_memory_baseline

# Run B: Memory ON
mkdir -p results/s31_memory_treatment
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "Build a chat application with WebSocket server, message history with SQLite, user presence tracking, typing indicators, and tests" \
  --vllm-host localhost --language python --output-dir results/s31_memory_treatment
```

**Gate:** Memory improves PASS on tasks 5-8 by >= 1.

---

## Phase 5: Model Swap Matrix

All swaps use the SAME mission for fair comparison:

```bash
MISSION="Build a CLI task tracker with add, remove, list, filter by status, and JSON file persistence"

# Swap A: Current (baseline) — Qwen-Coder-32B=Sapper, R1-7B=Auditor
mkdir -p results/s31_swap_baseline
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "$MISSION" --vllm-host localhost --language python --output-dir results/s31_swap_baseline

# Swap B: R1-7B as Sapper (port swap: point sapper role to auditor's port)
# This requires modifying the formation config or routing at runtime
# Implementation: change persona→port mapping in project_runner CLI or formation YAML

# Swap C: Qwen3-8B Architect (need to load Qwen3-8B on port 8000 instead of Phi-4)
# Implementation: stop architect container, launch Qwen3-8B on same port

# Swap D: Phi-4 as Auditor (swap Phi-4 to auditor role)
# Implementation: stop auditor, launch Phi-4 on auditor port
```

**Decision point:** If swapping models requires container restart (~2 min each), plan the swap sequence to minimize downtime. Run Swap A first, then restart containers for B/C/D.

**Gate:** Any swap improves PASS >= 20%.

---

## Phase 6-10: See SPRINT31_GH200_SPEC.md

Follow the same pattern: mkdir results, run experiment, analyze with analyze-results.py, check gate criteria.

---

## Phase 11: Full Orchestra Pinball Redux

```bash
mkdir -p results/s31_full_orchestra

# Everything proven ON, everything CUT OFF
# Planning Swarm: ON (proven Sprint 30)
# Memory: ON if Phase 4 passed, OFF if failed
# CUDA graphs: ON if Phase 3 passed
# TQ: ON if Phase 1 passed
# Router: best strategy from Phase 6
HEKATON_SKIP_SPECULATIVE=1 \
HEKATON_SKIP_INTEL_SWARM=1 \
HEKATON_SKIP_REVIEW_GATE=1 \
python3 war-room-gh200/zmq_broker/project_runner.py \
  --goal "Build a pinball game with HTML5 Canvas: ball physics with gravity and bouncing, 3 flippers controlled by keyboard, 5 bumpers with scoring, a lives system (3 lives), a high score display, and basic sound effects using Web Audio API" \
  --vllm-host localhost --language node --output-dir results/s31_full_orchestra
```

**Target:** >= 6/8 PASS

---

## Phase 12: Teardown

```bash
# 1. Download results
rsync -avz -e "ssh -o StrictHostKeyChecking=no" \
  ubuntu@$GH200_IP:/tmp/hekaton/results/ \
  $PROJECT_ROOT/results/sprint31/

# 2. Final VRAM snapshot
ssh ubuntu@$GH200_IP "nvidia-smi"

# 3. Terminate instance
INSTANCE_ID=$(cat /tmp/gh200-instance-id.txt)
curl -s -X POST \
  -H "Authorization: Bearer $LAMBDA_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"instance_ids\": [\"$INSTANCE_ID\"]}" \
  "https://cloud.lambdalabs.com/api/v1/instance-operations/terminate"

# 4. Commit results
cd $PROJECT_ROOT
git add results/sprint31/ && git commit -m "Sprint 31: [RESULTS SUMMARY]"

# 5. Update memory
# Save key findings to ~/.claude/projects/-home-hercules-hekaton/memory/
```

---

## Decision Framework

### If a model fails to launch:
1. Check `docker logs hekaton-$NAME` for error
2. If OOM: reduce --max-model-len by 4K, try again
3. If CUDA graph error: add --enforce-eager for that model only
4. If AWQ error: check --quantization flag matches model type

### If PASS rate is 0% across all tasks:
1. Check context: is max_model_len actually being used? (`curl /v1/models` shows config)
2. Check if Auditor is too strict: look at score distribution (scores > 0.5 but < 0.75 = threshold issue)
3. Lower HEKATON_PASS_THRESH from 0.75 to 0.65 temporarily
4. Check code execution: is the executor sandbox working? (`docker ps | grep hekaton-python`)

### If time is running short:
Priority order: Phase 1 (TQ quality) > Phase 2 (32B Sapper) > Phase 11 (Full Orchestra) > Phase 4 (Memory) > Phase 5 (Model Swaps) > Phase 3 (CUDA) > rest.

### If GPU memory is tight:
1. Check `nvidia-smi` — which model is using most VRAM?
2. Can reduce command model from 16K to 8K (saves ~2GB)
3. Can reduce auditor_2 from 32K to 16K (saves ~1GB)
4. TurboQuant should help — if enabled, KV cache is 5x smaller

---

## Key Files on GH200

```
/tmp/hekaton/                           # Project root
/tmp/hekaton/war-room-gh200/zmq_broker/project_runner.py  # Mission entry point
/tmp/hekaton/results/                   # All experiment outputs
/tmp/hekaton/analyze-results.py         # Result analyzer (upload from local)
/workspace/                             # Executor sandbox workspace
```

## Key Environment Variables

```bash
export GH200_IP="<from lambda>"
export PYTHONPATH=/tmp/hekaton/war-room-gh200:/tmp/hekaton/scripts/war-room-mock:/tmp/hekaton
export HEKATON_DB_PASSWORD="${HEKATON_DB_PASSWORD}"  # set in .env
export GEMINI_API_KEY="${GEMINI_API_KEY}"  # set in .env

# A/B toggles (1 = skip/disable)
export HEKATON_SKIP_PLANNING_SWARM=  # empty = ON (proven)
export HEKATON_SKIP_INTEL_SWARM=1    # CUT
export HEKATON_SKIP_REVIEW_GATE=1    # CUT
export HEKATON_SKIP_SPECULATIVE=1    # CUT
export HEKATON_SKIP_MEMORY=           # empty = ON (testing in Phase 4)

# TurboQuant
export HEKATON_TURBOQUANT_ENABLED=1
export HEKATON_TQ_KEY_BITS=3
export HEKATON_TQ_VALUE_BITS=3

# Hardware
export HEKATON_KV_OFFLOAD_GB=50      # NVLink-C2C KV overflow (Phase 10)
```
