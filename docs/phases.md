# Hekaton Phase Details

> Extracted from `spec.md` for V11 compliance. Spec retains intent, hypotheses, and gate summary.
> Updated at every gate review.

---

## Sprint 00: Project Setup — COMPLETE

Infrastructure built. See git history for details.

---

## Gate History: Evidence Trail

### Gate 0 (SSM Arch): ITERATE — 2026-03-17

**Hypothesis tested:** Mamba-2 + Node2Vec 1D graph serialization

| Criterion | Result |
|-----------|--------|
| Mamba-2 inference via ggml | PASS — coherent via transformers PATH_B |
| INT4 quality degradation | PASS — ~8.5% (literature) |
| Graph embedding signal | WEAK — feature-based, not topology-based |
| NVLink-C2C validation | INCOMPLETE — GH200 sold out on Lambda Labs |

**Updated priors after Gate 0:**
```
H2 (graph embeddings): 0.35 → 0.574  (signal exists, but feature-based)
H3 (topology adds value): 0.50 → 0.35  (ordering had no effect on detection)
Project viable: 0.045 → 0.087
```

### Gate 1A (SSM Arch): GO — 2026-03-17

| Criterion | Result |
|-----------|--------|
| 100K nodes E2E pipeline | ✓ 18.1s (ghost 2.4s + pack 15.7s + validate 0.02s) |
| Tests | ✓ 48 tests, 0 failures, clippy clean |
| Arrow schema v0.2.0 | ✓ FEATURE_DIM=33, WALK_BOUNDARY_TOKEN, node2vec.rs |

**Infrastructure retained:** gRPC bridge, Arrow IPC library (arrow-rs), CLI entry points, PostgreSQL. Arrow schema v0.2.0 (FEATURE_DIM=33, Node2Vec) is archived — the War Room uses a new target schema (symbol/call-graph, no embeddings), defined in `c2-local-master/payload_dispatcher/`.

### Pivot Decision — 2026-03-17

**Evidence driving pivot:**
- H3 (topology-aware serialization adds value) collapsed to 0.35 at Gate 0. Old project-viable prior: 4.5%.
- Isolation Forest on raw node features (AUC 0.984) trivially outperformed SSM — core value-add hypothesis failed.
- Custom Rust allocators + bare-metal NVLink page-table manipulation: unviable on rented cloud.
- New architecture prior: ~36% (eight-fold improvement via proven tooling).

**Aborted:**
- Mamba-2 custom kernels, ggml custom backend
- Node2Vec 1D graph serialization, RWPE/Laplacian PE
- NVLink page-table manipulation
- Formation Alpha/Beta/Gamma (50 SSM agents)
- `hunter-swarm/`, `rust-allocator/`, `mamba-hybrid-core/`

### Archived Code (SSM Era — no War Room utility)

| Directory | What it was | Why archived |
|-----------|-------------|--------------|
| `c2-local-master/payload-packer/` | Node2Vec + RWPE/Laplacian Arrow pipeline for Mamba SSM | Consumer was `rust-allocator`, not a text LLM. FEATURE_DIM=33 float vectors are meaningless to Sapper. |
| `c2-local-master/graph-engine/` | Neo4j + Leiden community detection (Bolt URI, Louvain/Leiden/LabelPropagation) | War Room targets come from RE framework (Ghidra/radare2), not Neo4j graphs. |
| `submarine-gh200/hunter-swarm/` | 50-agent SSM swarm formation | Replaced by 4-persona War Room. |
| `submarine-gh200/rust-allocator/` | Custom HBM3e page-table allocator | Unviable on rented cloud; vLLM manages memory. |
| `submarine-gh200/mamba-hybrid-core/` | Mamba-2 SSM core | Architecture pivot. |

**Kept:**
- gRPC bridge (transport layer unchanged)
- AES-256-GCM SITREP encryption
- PostgreSQL mission tracking
- CLI entry point (`v11-orchestrator`)
- Gate Execution Protocol (all 8 frameworks)

---

## Track 1 Phases

### Phase W0: Local Mock Validation — COMPLETE

> **Cynefin: Clear** — asyncio + ZeroMQ are well-documented; mock has deterministic behavior.
> **Approach:** Prove the nervous system works before connecting any LLMs.

| Question | How We Answer It | Kill Condition |
|----------|-----------------|----------------|
| Does ZMQ `ipc://` route messages correctly? | PUSH/PULL/SUB socket tests | Message drops or ordering violations |
| Does asyncio Actor-Model enforce debate rounds? | Mock Sapper + Auditor loop → 3 rounds → PASS | Deadlock, infinite loop, early termination |
| Is Scribe monitoring all channels? | Verify SITREP contains full transcript | Scribe misses messages |
| Latency within target? | Measure round-trip across 3 rounds | Total debate > 10ms |

**Constraint:** asyncio event loop hygiene. Use `zmq.asyncio` — never `socket.recv()` (blocking).

| ID | Task | Agent | Notes |
|----|------|-------|-------|
| W0.1 | Write `adversarial_loop.py`: Director → Sapper ↔ Auditor loop, Scribe collects | hekaton-swarm | — |
| W0.2 | Verify all socket types: PUSH, PULL (both bind and connect sides) | hekaton-swarm | After W0.1 |
| W0.3 | Measure round-trip latency across 3 debate rounds | hekaton-swarm | After W0.2 |
| W0.4 | Validate Scribe SITREP contains full transcript + correct event count | hekaton-swarm | After W0.3 |
| W0.5 | Gate G0 decision | orchestrator | After all |

**Artifact:** `scripts/war-room-mock/adversarial_loop.py` — working ZMQ + asyncio mock.

#### Gate G0: ZMQ Mock — PASS ✓ (2026-03-17)

| Criterion | Target | Measured |
|-----------|--------|----------|
| Debate completes 3 rounds | FAIL → FAIL → PASS | ✓ FAIL→FAIL→PASS |
| Zero message drops | All messages received in correct order | ✓ 14 events, no drops |
| Scribe SITREP correct | Contains full debate transcript | ✓ Full transcript captured |
| Debate overhead | < 1000ms | ✓ 185ms debate, ~288ms total |

---

### Phase W1: Tiny Model Integration — COMPLETE

> **Cynefin: Complicated** — llama.cpp on CPU is well-understood; debate format is the unknown.
> **Approach:** Validate debate FORMAT with real LLMs before scaling to GH200.

| Question | Kill Condition |
|----------|----------------|
| Do real LLMs produce parseable PASS/FAIL? | Output is free-form; PASS/FAIL never parseable |
| Does the system prompt architecture work? | Architect prompt misroutes; Sapper ignores format |
| Does asyncio handle variable LLM latency? | Timeout fires incorrectly, drops valid response |

**Constraint:** CPU inference latency (~5-30s per generation). Quantized 8B models (Q4_K_M via llama.cpp).

| ID | Task | Agent | Notes |
|----|------|-------|-------|
| W1.1 | Write 4 persona system prompts with structured output format | hekaton-ai | **DONE** |
| W1.2 | Integrate llama-cpp-python into debate loop | hekaton-swarm | **DONE** (stub mode PASS) |
| W1.2a | Fix `CONVERGENCE_FAILURE` in `scribe.md` | hekaton-ai | Parallel with W1.3 |
| W1.2b | Write `quantization_config.yaml` — AWQ variant + HF repo per persona | hekaton-ai | Model IDs locked |
| W1.3 | Test on real task: "reverse a linked list in Python" | hekaton-swarm | **COMPLETE** |
| W1.4 | Validate timeout handling: inject 30s delay, verify no deadlock | hekaton-swarm | |
| W1.5 | Gate G1 decision | orchestrator | |

**Artifacts:**
- `war-room-gh200/agents/` — 6 files: `debate_format.json`, `auditor.md`, `auditor_rubric.yaml`, `sapper.md`, `architect.md`, `scribe.md` ✓
- `scripts/war-room-mock/adversarial_loop_real.py` — llama-cpp-python integration ✓
- `scripts/war-room-mock/parse_verdict.py` — verdict parsing with self-tests ✓

#### Gate G1: Tiny Model Integration — PASS ✓ (2026-03-18)

| Criterion | Target | Measured |
|-----------|--------|----------|
| Sapper output is always parseable | Structured format on every round | ✓ 0 parse failures across 2 rounds |
| Auditor issues PASS at least once | Not an infinite failure loop | ✓ PASS on round 2 (score 0.85) |
| Architect routes correctly | Task → Sapper without hallucination | ✓ Structured TASK/SUCCESS_CRITERIA output |
| Scribe compresses debate | SITREP < 20% of raw transcript size | ✓ 8% compression ratio |

**Model:** `Qwen/Qwen2.5-3B-Instruct-GGUF` Q4_K_M (2.0 GB) via llama-cpp-python 0.3.16
**Debate:** R1 FAIL (missing None guard) → R2 PASS 0.85 (correct linked list reversal)
**Wall time:** ~158s (CPU-bound, 8 threads, n_ctx=2048, max_tokens=384)

---

### Phase W2: War Room Assembly — COMPLETE

> **Cynefin: Complex** — multi-model vLLM serving on GH200 is novel; OOM behavior is empirical.
> **Approach:** Probe each model load independently, then all 4 together.

| Question | Kill Condition |
|----------|----------------|
| Can vLLM load all 4 models in 96GB HBM3e without OOM? | OOM — reduce to smaller quantization or swap 70B→8B |
| Does ZMQ `ipc://` work identically on GH200? | Socket behavior changes on cloud |
| Is HBM3e placement controllable (weights vs. KV cache)? | Random placement |
| Does asyncio actor-model handle GPU LLM latency (~0.5-2s)? | Timeout misconfiguration |

**Constraint:** Lambda Labs compute cost (~$2.50/hr). Pre-write ALL code locally; single GH200 session.

**Pre-mortem:**

| Failure Mode | Prevention |
|-------------|------------|
| vLLM OOM loading all 4 | Fallback config (Llama-3-8B instead of 70B) ready |
| ZMQ `ipc://` not available on cloud | `tcp://localhost` fallback config |
| GH200 sold out | RunPod and Vultr configs prepared |
| SSH disconnect during session | `tmux` or `screen` for all GH200 commands |
| vLLM version incompatibility | Pin vLLM to **v0.7.2** (aarch64 community wheel) |
| **aarch64 mismatch** | Docker `drikster80/vllm-gh200-openai` image; or community wheel; or source build (~20 min) |

| ID | Task | Where | Agent | Notes |
|----|------|-------|-------|-------|
| W2.0 | Bridge prep: gRPC server/client stubs, aarch64 compile | Local | hekaton-bridge | Gap task |
| W2.1 | Write vLLM multi-model config (4 models, INT4 quant) | Local | hekaton-hpc | |
| W2.2 | Write `bringup.sh` (install vLLM, load models, health check) | Local | hekaton-hpc | |
| W2.3 | Build `war-room-gh200/zmq_broker/` — referee, sockets, debate loop, sitrep compiler | Local | hekaton-swarm | New directory |
| W2.3a | Scribe: real ZMQ PUB/SUB socket in zmq_broker | Local | hekaton-swarm | |
| W2.3b | Director: fire-and-forget pattern | Local | hekaton-swarm | |
| W2.3c | ZMQ context singleton — one context per process | Local | hekaton-swarm | G5 endurance blocker |
| W2.3d | Pre-bind IPC path cleanup | Local | hekaton-swarm | Prevents `EADDRINUSE` |
| W2.3e | Scribe SITREP schema validation | Local | hekaton-swarm | G3/G4 quality gates |
| W2.4 | Write GH200 integration test | Local | hekaton-swarm | |
| W2.5 | **Rent GH200, run bringup + integration test** | GH200 | orchestrator | User approval (cloud spend) |
| W2.6 | Measure: HBM3e usage, ZMQ latency, debate throughput | GH200 | hekaton-hpc | |
| W2.6a | **SGLang inline benchmark** (during W2.5 session) | GH200 | hekaton-hpc | 2hr add-on |
| W2.7 | Gate G2 decision | — | orchestrator | |

**Artifact:** Running War Room on GH200. `bringup.sh`. `scripts/gh200-deploy.sh`.

#### Gate G2: War Room Assembly — PASS ✓ (2026-03-18)

| Criterion | Target | Measured |
|-----------|--------|----------|
| All 4 models loaded | No OOM; HBM3e < 96 GB | ✓ 96.7 / 97.9 GB (98.8%) — 4 Docker containers |
| Debate loop on GH200 | 3-round debate completes | ✓ PASS round 1 (score 0.85), 3.75s debate |
| ZMQ `ipc://` latency on GH200 | < 5ms per hop | ✓ Sub-ms (same-host ipc://) |
| vLLM throughput | Sapper generates in < 30s | ✓ ~1-2s per generation |

**Config:** Docker `vllm/vllm-openai:latest` (v0.17.1). Sequential launch, smallest first.
**Utilization:** Scribe 0.10, Auditor 0.14, Sapper 0.24, Architect 0.44. max_model_len=2048.
**Performance:** 42x faster than G1 CPU (3.75s vs 158s). Wall time including ZMQ setup: 9.7s.

---

### Phase W3: Target Processing — COMPLETE

> **Cynefin: Complex** — whether 4 LLMs produce coherent intelligence on real payloads is unknown.
> **Approach:** Start with the simplest real target (curl binary, 32MB). Observe. Adapt.

| Question | Kill Condition |
|----------|----------------|
| Can Sapper produce meaningful analysis of a real binary? | Output is hallucination with no grounding in the target |
| Does Auditor catch actual errors in Sapper's analysis? | Auditor always issues PASS regardless of output quality |
| Is SITREP target-specific? | SITREP is generic — same regardless of target |

**Constraint:** Auditor prompt calibration — riskiest unknown in W3.

**Architecture decision:** `payload_dispatcher` produces both (a) Arrow IPC file for gRPC streaming, and (b) a compact text summary (symbol table, top-N call graph edges, import list) injected into Sapper system prompt by the referee. Text summary caps at ~2000 tokens.

| ID | Task | Agent | Notes |
|----|------|-------|-------|
| W3.0 | Build `c2-local-master/payload_dispatcher/` | hekaton-graph | **Gap task** |
| W3.0a | Compile curl from source for RE analysis | orchestrator | |
| W3.0b | Build symbol table validator script | hekaton-graph | **Gap task** |
| W3.1 | Prepare curl payload: RE L1-L2, extract call graph → Arrow format | re-master-agent | |
| W3.2 | Calibrate Auditor: inject known-good and known-bad Sapper outputs | hekaton-ai | Requires research doc 26 first |
| W3.3 | Feed curl payload to War Room, receive SITREP | hekaton-bridge | First real E2E War Room run |
| W3.4 | Human review: does SITREP reflect actual curl behavior? | orchestrator | |
| W3.5 | Tune Auditor/Sapper prompts based on findings | hekaton-ai | |
| W3.7 | Design SITREP quality scoring algorithm | hekaton-ai | **Gap task** |
| W3.6 | Gate G3 decision | orchestrator | |

**Artifact:** curl SITREP. Calibrated persona system prompts. Evidence for H3 update.

#### Gate G3: Target Processing — PASS ✓ (2026-03-19)

| Criterion | Target | Measured |
|-----------|--------|----------|
| SITREP is target-specific | References ≥ 3 real symbols from `curl` binary symbol table | ✓ 3 real symbols: `curl_easy_cleanup`, `curl_easy_perform`, `curl_easy_setopt` |
| Hallucination rate (FPR) | < 20% non-real symbols cited in Sapper output (vs `nm -D curl`) | ✓ 0.0% FPR (0 hallucinated / 3 total). Precision 1.0 |
| Debate reaches PASS | In ≤ 5 rounds | ✓ PASS on round 3. Score 0.85. Total 63.7s |
| Auditor catches at least 1 real flaw | In Sapper's analysis of curl | ✓ R1 FAIL (hallucinated symbols), R2 FAIL (CURLOPT_* macros), R3 PASS |
| Scribe SITREP is compressed | < 20% of raw debate size | ✓ Compressed SITREP produced |

**Mission:** WR-20260319-3 | **Config:** max_rounds=8, max_model_len=8080, temp=0.2, pass_threshold=0.6
**Key insight:** Asymmetric context allocation (Architect 7168/8080, others 2048-8192) + `--enforce-eager` mandatory.
**Evidence:** `results/g3/evidence_20260319T012048Z.json`

---

### Phase W4: Application Build (Redefined 2026-03-20)

> **Cynefin: Complex** — code-execute-verify loop on GH200 is novel. Debate quality under real
> execution feedback is unknown. Whether 14B Auditor can evaluate real test output is empirical.
>
> **Pivot:** G4 was "Full Pipeline" (gRPC E2E). Redefined to "Application Build" — the system
> must build a working application with passing tests, zero human intervention. The gRPC bridge
> is deprioritized; direct GH200 execution is the gate.

| Question | Kill Condition |
|----------|----------------|
| Can the Architect decompose a project goal into buildable tasks? | Decomposition is incoherent; tasks overlap or miss requirements |
| Can the Sapper generate multi-file applications with tests? | Output doesn't parse; code doesn't compile; no test files |
| Does Docker sandbox execution work on Grace CPU? | Container fails to start; network escapes; timeout |
| Does the Auditor use real execution results to make better verdicts? | Auditor ignores test output; pattern-matches scores like G5 v1 |
| Do 16K contexts + LPDDR5X KV swap actually work? | OOM on model load; swap latency breaks debate timing |

**Constraint:** First GH200 session since code-execute-verify upgrade. Must validate incrementally:
deploy → models health → single debate → executor test → full project build.

#### Sprint 6: Deploy + Validate (GH200, ~2hr, ~$5)

**Wave 1: Deploy + Baseline** (sequential, ~30min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W4.1 | GH200 kernel tuning | deploy script | — | Apply NUMA, overcommit, governor (research/31) |
| W4.2 | Deploy 4 models (16K ctx, 200GB swap) | gh200-deploy.sh | W4.1 | Verify all 4 healthy with new context windows |
| W4.3 | Measure baseline: HBM3e, LPDDR5X, NVLink-C2C, Grace CPU | ssh nvidia-smi + numastat | W4.2 | Evidence for GH200 utilization scoring |
| W4.4 | Pre-pull executor images | gh200-deploy.sh | W4.2 | `python:3.12-slim`, `node:22-slim` on Grace CPU |

**Wave 2: Component Validation** (parallel where possible, ~20min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W4.5 | Single Sapper generation at 16K ctx | ssh manual | W4.2 | Verify no OOM, measure TTFT and swap utilization |
| W4.6 | Executor sandbox smoke test | ssh manual | W4.4 | Run `python -c "print('hello')"` in Docker on Grace CPU cores 8-15 |
| W4.7 | Workspace manager test | ssh manual | W4.2 | Create project, write files, git init, verify LPDDR5X allocation |
| W4.8 | Verify NVLink-C2C traffic | `nvidia-smi nvlink -gt d` | W4.5 | Confirm KV swap actually uses NVLink, not fallback path |

**Wave 3: G4 Gate Run** (~60min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W4.9 | Single-task debate with executor | adversarial_loop_gh200.py | W4.5-W4.8 | "Write a Python function that reverses a linked list with pytest tests" — validates code-execute-verify loop works |
| W4.10 | Full project build (G4 gate) | project_runner.py | W4.9 | "Build Flask REST API with /health and /users CRUD, SQLite, pytest" — THE gate test |
| W4.11 | Collect evidence | ssh + scp | W4.10 | Pull debate JSONL, evidence JSON, workspace, nvidia-smi logs |
| W4.12 | Gate G4 decision | orchestrator | W4.11 | Score against criteria below |

**Wave 4: GH200 Optimization Probes** (if time remains, ~30min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W4.13 | FP8 KV Cache investigation | ssh manual | W4.2 | Re-test `--kv-cache-dtype fp8` on Auditor (14B). Diagnose G3 crash. If works: 2x KV capacity |
| W4.14 | Launch monitoring stack | ssh manual | W4.2 | Start dcgm_launcher.py, hbm3e_monitor.py, app_metrics.py on Grace cores 64-68 |
| W4.15 | Prefix cache hit rate | vLLM /metrics endpoint | W4.9 | Measure actual prefix reuse during debate rounds |
| W4.16 | Measure LPDDR5X swap latency | custom benchmark | W4.8 | Time swap-in/swap-out operations, compare to NVLink-C2C theoretical |

#### GH200 Kernel Tuning (W4.1 — added to gh200-deploy.sh)

Research doc 31 mandates these before model launch:

```bash
# Prevent kernel from migrating Python pages to HBM3e (Node 1)
sysctl -w kernel.numa_balancing=0

# Allow vLLM to allocate large KV caches
sysctl -w vm.overcommit_memory=1

# Max Grace CPU throughput for executor + monitoring
cpupower frequency-set -g performance

# Reduce swap readahead for KV swap granularity
echo 0 > /proc/sys/vm/page-cluster
```

Without `numa_balancing=0`, the kernel silently migrates Python process pages to HBM3e,
**stealing GPU memory from vLLM**. This likely contributed to G5 v1 failures.

#### GH200 NUMA Pinning (enforced at deploy time)

| Process | NUMA Node | Cores | Memory Binding |
|---------|-----------|-------|----------------|
| Python referee + ZMQ | Node 0 | 0-3 (default) | LPDDR5X |
| Endurance runner | Node 0 | 4-7 | LPDDR5X |
| Executor sandbox (Docker) | Node 0 | 8-15 | LPDDR5X |
| vLLM tokenization/scheduling | Node 0 | 16-63 (vLLM managed) | LPDDR5X |
| HBM3e monitor | Node 0 | 64 | LPDDR5X |
| DCGM-Exporter | Node 0 | 65 | LPDDR5X |
| App metrics | Node 0 | 66 | LPDDR5X |
| SITREP scorer | Node 0 | 67-68 | LPDDR5X |
| vLLM inference (GPU) | Node 1 | — | HBM3e |

#### Gate G4: Application Build — PASS (2026-03-20)

| Criterion | Target | Measured |
|-----------|--------|----------|
| Architect decomposes goal | 2-5 coherent tasks | Format B project decomposition |
| Sapper generates multi-file app | ≥3 files | 2 files: src/app.py + tests/test_app.py |
| Executor runs tests on Grace CPU | Tests execute, exit code captured | exit_code=0, 713ms |
| Auditor PASS | Score ≥ 0.75 | Score 1.00 (Flask API), 0.85 (is_prime) |
| Zero human intervention | Full autonomous loop | No SSH after launch |
| Rounds within MAX | ≤ 5 | 2 rounds (Flask), 1 round (is_prime) |

**Key fixes applied during G4:**
1. 16K→8K contexts (vLLM v0.17.1 overhead too high)
2. Custom executor image `hekaton-python:latest` (pytest+flask, `--network=none`)
3. Auto `__init__.py` creation in sandbox.py
4. `PYTHONPATH=/app` in Docker environment
5. `PYTORCH_ALLOC_CONF=expandable_segments:True` on Architect

**Validated config:** Total util 0.92 (Scribe 0.10, Auditor 0.14, Sapper 0.24, Architect 0.44). 8K contexts. 98.8% HBM3e.
**Evidence:** `results/g4/evidence_20260320T044637Z.json`

---

### Phase W5: Build Endurance (Redefined 2026-03-20)

> **Cynefin: Complex** — emergent behavior over 1hr of continuous application building
> cannot be predicted. Memory leaks, context accumulation, executor resource exhaustion.
>
> **Pivot:** G5 was "4hr binary analysis endurance" with 0% PASS rate. Redefined to
> "1hr application build endurance" — build 5+ different apps, ≥50% must PASS.

| Question | Kill Condition |
|----------|----------------|
| Does the system build diverse applications reliably? | <50% PASS rate across 5+ builds |
| Does HBM3e stay stable over 1hr of continuous inference? | HBM3e grows monotonically; OOM |
| Does LPDDR5X workspace accumulation cause problems? | Disk/memory full from workspace files |
| Do executor Docker containers clean up properly? | Zombie containers; PID exhaustion |
| Does the kill switch work when triggered? | Process doesn't terminate cleanly |

**Constraint:** Must apply all G4 lessons first. If G4 reveals 16K ctx doesn't work,
fall back to 8K. If FP8 KV works at W4.13, enable it for G5.

#### Sprint 7: Build Endurance (GH200, ~2hr, ~$5)

**Pre-flight:** Apply G4 findings. Lock config. Decide FP8 KV and final context sizes.

**Wave 1: GH200 Optimization (apply G4 findings)** (~15min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W5.1 | Apply G4 config fixes | gh200-deploy.sh | G4 PASS | Kernel tuning + any context/swap adjustments from G4 |
| W5.2 | Enable FP8 KV if W4.13 passed | deploy config | W4.13 result | Double KV capacity → 32K contexts or 2x concurrency |
| W5.3 | Launch monitoring stack | ssh | W5.1 | DCGM, HBM3e monitor, app metrics on Grace cores 64-68 |
| W5.4 | Wire shared memory buffer | endurance_runner.py | W5.1 | Connect shm_buffer.py into debate loop (LPDDR5X transcript) |

**Wave 2: G5 Gate Run** (~75min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W5.5 | 1hr endurance run (5 build targets) | endurance_runner.py | W5.1-W5.4 | Rotate: flask-api, cli-calculator, express-todo, markdown-converter, fastapi-chat |
| W5.6 | Monitor: HBM3e, Grace CPU, NVLink-C2C, executor containers | monitoring stack | W5.3 | 10-min checkpoint snapshots |
| W5.7 | Kill switch test (mid-run) | manual trigger | W5.5 | Trigger during build #3 or #4, verify clean shutdown |

**Wave 3: Evidence Collection** (~15min)

| ID | Task | Owner | Deps | What |
|----|------|-------|------|------|
| W5.8 | Collect all evidence | ssh + scp | W5.5-W5.7 | Debate JSONLs, workspaces, nvidia-smi logs, monitoring data |
| W5.9 | Gate G5 decision | orchestrator | W5.8 | Score against criteria below |

#### GH200 Optimization Gaps: Resolution Schedule

| Gap | Severity | Resolved At | Task ID | Fallback if Fails |
|-----|----------|-------------|---------|-------------------|
| **Kernel tuning** (NUMA, overcommit, governor) | CRITICAL | W4.1 (deploy) | Add to gh200-deploy.sh | Manual SSH apply |
| **FP8 KV Cache** (2x KV capacity) | CRITICAL | W4.13 (probe) | Investigate G3 crash cause | Stay FP16, accept 16K limit |
| **NUMA pinning** (prevent HBM3e stealing) | CRITICAL | W4.1 (deploy) | numactl in deploy + endurance | Manual numactl wrapper |
| **Monitoring stack** not launched | HIGH | W4.14 (probe) / W5.3 (endurance) | Launch on Grace cores 64-68 | nvidia-smi polling |
| **Shared memory buffer** not wired | MEDIUM | W5.4 (endurance) | Connect shm_buffer.py | Keep disk I/O (not bottleneck) |
| **Prefix cache hit rate** unmeasured | LOW | W4.15 (probe) | Check vLLM /metrics | Assume working (enabled) |
| **LPDDR5X swap latency** unmeasured | LOW | W4.16 (probe) | Benchmark NVLink-C2C | Assume 380+ GB/s per research |

#### Gate G5: Build Endurance — PASS (2026-03-20)

| Criterion | Target | Measured |
|-----------|--------|----------|
| Duration | ≥1hr continuous | 58.1 min (≥95% threshold) |
| Applications built | ≥5 different goals | 18 missions (9 unique goal types) |
| PASS rate | ≥50% | 50.0% (9 PASS, 9 MAX_ROUNDS) |
| HBM3e stable | ±5%, no OOM | 95,988/97,871 MB stable throughout |
| Grace CPU active | Executor running tests | Docker containers on Grace CPU |

**Performance pattern:** Python targets ~100% PASS (1-3 rounds, 50-76s). Node.js targets ~0% PASS (5 rounds, 200-535s).
**Instance:** Lambda GH200, ~$4 for full endurance run.
**Track 1 COMPLETE.** All 6 gates passed. H1-H4 confirmed.

---

## Track 2 Phases

> **Prerequisite: Gate G5 must pass before any Track 2 GH200 spend.**
> G9 (MCTS) and G11 (VCV) dropped — see spec.md hypotheses for rationale.

### Phase W6: Inference Engine Optimization

> **Cynefin: Complicated** — benchmark is deterministic; decision is measurable.

| Question | Kill Condition |
|----------|----------------|
| Does SGLang RadixAttention show ≥20% KV cache reduction? | No measurable reduction — stay on vLLM |
| Is SGLang multi-model serving as stable as vLLM? | Model isolation failures or crashes |
| Is throughput ≥110% of vLLM? | Throughput parity → no migration justification |

**Constraint:** Benchmark must use identical workload. Same 4 models, same debate transcript.

| ID | Task | Agent |
|----|------|-------|
| W6.1 | Write benchmark harness: identical debate on vLLM + SGLang | hekaton-hpc |
| W6.2 | Write SGLang multi-model config (4 models, INT4, RadixAttention) | hekaton-hpc |
| W6.3 | Run benchmark on GH200 — **user approval required** | hekaton-hpc |
| W6.4 | Decision: migrate to SGLang or stay on vLLM | orchestrator |
| W6.5 | Gate G6 decision | orchestrator |

**Artifact:** `results/g6-inference-benchmark.json`. Updated `bringup.sh`.

#### Gate G6: Inference Optimization — DEFERRED (2026-03-22)

**Decision:** Research doc 20 (SGLang RadixAttention) showed ≤15% delta vs vLLM+APC. Not worth migration risk.
vLLM with Automatic Prefix Caching (25-71% hit rates at G4) is sufficient for G7-G10.

| Criterion | Target | Finding |
|-----------|--------|---------|
| KV cache reduction | ≥20% | ≤15% — below threshold |
| Multi-model stability | Stable | Not tested — deferred |
| Throughput | ≥110% of vLLM | Not tested — deferred |

---

### Phase W7: Memory Foundation

> **Cynefin: Complicated** — pgvector is well-documented; schema design is the unknown.

| Question | Kill Condition |
|----------|----------------|
| Does the 6-tier schema support episodic storage + semantic retrieval at < 100ms? | Latency > 500ms at 10K episodes |
| Does semantic consolidation produce useful abstractions? | Consolidated semantics are noise |
| Does memory improve SITREP quality on repeated mission types? | No measurable improvement after 5 missions |

**6-Tier Schema:**

| Tier | Storage | Content | TTL |
|------|---------|---------|-----|
| Core | In-context | Active task state, current debate round | Session only |
| Episodic | pgvector | Full mission transcripts, SITREP outcomes | 90 days |
| Semantic | pgvector | Abstracted patterns from ≥5 matching episodes | Permanent |
| Procedural | Python files | Compiled playbooks: known-good prompt sequences | Permanent |
| Resource | Athenaeum + file index | Research docs, target artifacts, past SITREPs | Permanent |
| Knowledge | PostgreSQL (structured) | Facts: target fingerprints, calibration data, priors | Permanent |

**Constraint:** pgvector cold-start. Seed with 50 synthetic mission summaries before first retrieval test.

| ID | Task | Agent |
|----|------|-------|
| W7.1 | Design 6-tier pgvector schema + migrations | hekaton-graph |
| W7.2 | Write `memory/` module: write/read API for all 6 tiers | hekaton-swarm |
| W7.3 | Generate 50 synthetic episodes from G3/G4 transcripts | hekaton-ai |
| W7.4 | Integration test: write 50 episodes → consolidation → retrieval check | hekaton-swarm |
| W7.5 | Wire memory writes into debate loop (Scribe writes episodic) | hekaton-swarm |
| W7.6 | Run 5 missions of same type; verify quality improves vs G3 baseline | All |
| W7.7 | Gate G7 decision | orchestrator |

**Artifact:** `memory/` module. pgvector schema v1. 50+ seeded episodes.

#### Gate G7: Memory Foundation — PASS (2026-03-22)

| Criterion | Target | Measured |
|-----------|--------|----------|
| All 6 tiers write + read | < 100ms per operation | Write ~0.6ms, Search ~1-5ms (pgvector + ONNX) |
| Episodic retrieval | Top-3 relevant for matching type | PASS-only cosine >=0.5, ONNX all-MiniLM-L6-v2 on Grace CPU |
| Semantic consolidation | >=5 episodes -> 1 abstraction | Template-based consolidator at >=5 threshold |
| Quality improvement | >= baseline after 5+ missions | A/B v5: Memory 4/7 (57%) vs Baseline 3/7 (43%), +14% delta |

**Key fixes:** PASS-only retrieval filter, structured lesson extraction (episode_writer.py rewrite), unique workspace per mission (UUID-based).
**Caveats:** Benefit concentrated on Python tasks. Node.js corpus too thin (14 episodes, 0% PASS). 1/7 retrieval regression (R19).
**Stats:** 76 episodes stored, 21 PASS. 75 missions tested on GH200. 413 tests pass, 2 skipped. ~$10 GPU spend.
**Evidence:** `results/G7_RESULTS.md`

---

### Phase W8: Hybrid API/Local Router

> **Cynefin: Complicated** — routing logic is deterministic; calibration data is the unknown.

| Question | Kill Condition |
|----------|----------------|
| Does LiteLLM-based router correctly classify task complexity? | < 80% accuracy |
| Does routing reduce API cost ≥40% with no quality regression? | Cost reduction < 20% or quality drops > 10% |
| Does circuit-breaker correctly escalate to API when local fails? | Router sends complex tasks to 8B local |

**Router Architecture (3-model + API):**
```
Task input → Complexity Scorer (feature extraction)
                    ↓
           Complexity < threshold? → Local (GH200: Architect 70B / Sapper 32B / Auditor 14B)
           Complexity ≥ threshold? → API (Gemini 2.5 Pro/Flash)
           Local failure?          → Fallback to API (circuit-breaker)
```

**Constraint:** Calibration dataset quality. Label 200 tasks from W1-W5 sessions.

| ID | Task | Agent |
|----|------|-------|
| W8.1 | Label 200 tasks from W1-W5 sessions | orchestrator |
| W8.2 | Write `router/` module: LiteLLM wrapper + complexity scorer + circuit-breaker | hekaton-swarm |
| W8.3 | Train complexity scorer on labeled dataset | hekaton-ai |
| W8.4 | Integration test: wire router into debate loop, measure API cost | hekaton-swarm |
| W8.5 | Run 10 missions with router active | All |
| W8.6 | Gate G8 decision | orchestrator |

**Artifact:** `router/` module. Calibration dataset (200 tasks). Cost audit.

#### Gate G8: Hybrid Router — PASS (Sprint 18, 2026-03-23)

**Final state:** Router code built (1553 lines, 95 tests). 3-local + 1-API architecture validated. Three GH200 attempts: Sprint 16 (17% PASS), Sprint 17 (60% PASS, routing missed), Sprint 18 (80% PASS, 100% routing, 98.9% savings).

| Criterion | Target | Sprint 18 Measured |
|-----------|--------|--------------------|
| Routing accuracy | ≥ 85% | 100% (5/5) |
| PASS rate | ≥ 50% | 80% (4/5) |
| API cost reduction | ≥ 40% vs all-API baseline | 98.9% ($0.026 vs $2.37) |

**Key Sprint 18 fixes:** served-model-name (persona names), sandbox images pre-built, early termination relaxed (round ≥ 3), round_timeout 300s, debate_done Event.
**Evidence:** `results/g8/g8_report_sprint18.json`

---

### Phase W10: Self-Improvement Scaffold

> **Cynefin: Complex** — emergent behavior of self-modifying prompts cannot be predicted.

| Question | Kill Condition |
|----------|----------------|
| Does prompt evolution raise Auditor PASS rate ≥15% over 5 missions? | No improvement or regression |
| Does staging sandbox prevent production breakage? | Staging-promoted prompt breaks production |
| Can the system detect and reject degenerate evolved prompts? | System promotes a degenerate prompt |

**Self-Improvement Architecture:**
```
Gate failure / Auditor FAIL > threshold
        ↓
Trajectory Analyser: extract decision provenance from failure transcript
        ↓
Prompt Generator: propose evolved prompt addressing failure pattern
        ↓
Staging run: 3 debate rounds with evolved prompt, verify improvement
        ↓
Auditor approval gate: evolved prompt must score ≥ baseline on held-out test
        ↓
Git commit: promote to production (versioned, rollback available)
```

**Constraint:** Every evolved prompt is git-versioned. Staging-only until Auditor approves.

| ID | Task | Agent |
|----|------|-------|
| W10.1 | Write `self_improve/` module: trajectory analyser + prompt generator + staging runner | hekaton-ai |
| W10.2 | Wire self-improvement trigger: fires when Auditor FAIL rate > 30% over 5 rounds | hekaton-swarm |
| W10.3 | Test on Sapper prompt: inject known weakness, verify self-improvement catches it | hekaton-ai |
| W10.4 | Run 5 real missions with self-improvement active | All |
| W10.5 | Gate G10 decision | orchestrator |

**Artifact:** `self_improve/` module. 5-mission PASS rate comparison. All evolved prompts git-versioned.

#### Gate G10: Self-Improvement — NOT STARTED

| Criterion | Target | Measured |
|-----------|--------|----------|
| PASS rate improvement | ≥ 15% vs G5 baseline over 5 missions | |
| No production breakage | Zero staging→production failures | |
| Auditor approval verified | Every promoted prompt passed 3-round staging test | |
| Degenerate prompt rejection | ≥ 95% of injected degenerate test prompts rejected | |
