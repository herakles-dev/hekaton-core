# GH200 Hardware Probe Suite

Validation scripts for the NVIDIA GH200 Grace Hopper Superchip. Run these during a Lambda Labs session to verify NVLink-C2C is accessible and functional before committing to the Hekaton architecture.

## Quick Start

```bash
# 1. Compile CUDA probes
./compile.sh

# 2. Run full validation (< 15 minutes)
./validate.sh

# 3. Check results
cat results/latest/summary.json | python3 -m json.tool
```

## Files

| File | Purpose |
|------|---------|
| `validate.sh` | Entry point — runs all probes, produces `results/summary.json` |
| `compile.sh` | Compiles all `.cu` files into `bin/` |
| `probe-cuda-info.sh` | CUDA version, driver, GPU name, clock speeds, memory totals |
| `probe-nvlink.sh` | NVLink-C2C link status, topology matrix, unified memory check |
| `probe-memory.sh` | HBM3e + LPDDR5X capacity, invokes CUDA placement binary |
| `probe-memory.cu` | CUDA: cudaMemAdvise placement, coherency tests, CPU/GPU read-write |
| `probe-bandwidth.cu` | CUDA: NVLink-C2C bidirectional bandwidth sweep (1MB to 1GB) |

## Exit Codes

- `validate.sh` exits `0` if all probes pass, `1` if any fail.
- Individual probes follow the same convention.

## Output

All results land in `results/<TIMESTAMP>/`:

```
results/
  latest/                  # Symlink to most recent run
  20260317T120000Z/
    summary.json           # Aggregated results + Gate 0 verdict
    validate.log           # Full run log
    cuda-info.json
    nvlink.json
    memory.json
    bandwidth.json
    compile.log
    *.log                  # Per-probe stderr logs
```

## Gate 0 Criteria

The `summary.json` includes a `gate0` section:

```json
{
  "gate0": {
    "verdict": "pass|fail|pending",
    "nvlink_active": true,
    "placement_works": true,
    "bandwidth_lpddr5x_to_hbm3e_gbps": 380.5,
    "bandwidth_hbm3e_to_lpddr5x_gbps": 375.2,
    "bandwidth_threshold_gbps": 100.0
  }
}
```

**Pass requires:** NVLink-C2C active + memory placement API works + both directions > 100 GB/s.

Expected on a healthy GH200:
- LPDDR5X -> HBM3e: 370-410 GB/s
- HBM3e -> LPDDR5X: 360-400 GB/s

## Build Requirements

- `nvcc` (CUDA Toolkit 12.x+)
- `nvidia-smi`
- `python3` (standard library only)
- `bc` (for shell arithmetic)
- Linux with `/proc/meminfo`

Compiled for `sm_90` (Hopper / GH200). Will compile on any CUDA-capable system but bandwidth numbers are only meaningful on GH200.

## Non-GH200 Behavior

The shell probes detect non-GH200 hardware and emit warnings but still run. CUDA probes run but emit a `"is_gh200": false` flag and the bandwidth numbers will not match GH200 thresholds. The Gate 0 verdict will be `"pending"` rather than `"fail"` on non-GH200 hardware.

## Lambda Labs Notes

- Instance type: `gpu_1x_gh200`
- OS: Ubuntu 22.04 (aarch64)
- CUDA: 12.4+, driver 550.x+
- Binaries are aarch64-native — do not scp x86 builds

Compile on the instance itself:
```bash
git clone <repo> && cd hekaton/scripts/gh200-probe
./compile.sh && ./validate.sh
```
