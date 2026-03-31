// probe-bandwidth.cu — NVLink-C2C bandwidth measurement for GH200
//
// Measures bidirectional bandwidth between HBM3e (GPU) and LPDDR5X (CPU)
// using cudaMemAdvise for explicit placement, forcing traffic over NVLink-C2C.
//
// Compile: nvcc -O3 -arch=sm_90 -std=c++17 -o bin/probe-bandwidth probe-bandwidth.cu
// Run:     ./bin/probe-bandwidth
//
// Output: JSON to stdout
// Exit 0 = all thresholds met, exit 1 = thresholds missed or error
//
// Reference: research/15-gh200-real-benchmarks.md — nvlink_c2c_bench.cu

#include <cuda_runtime.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <string>

// ---- Configuration --------------------------------------------------------

// Transfer sizes to test (bytes)
static const size_t SIZES[] = {
    1ULL  * 1024 * 1024,       //   1 MB — small, warmup / latency indicator
    10ULL * 1024 * 1024,       //  10 MB
    100ULL * 1024 * 1024,      // 100 MB
    512ULL * 1024 * 1024,      // 512 MB
    1ULL  * 1024 * 1024 * 1024 //   1 GB — steady-state bandwidth
};
static const int N_SIZES = sizeof(SIZES) / sizeof(SIZES[0]);

// Iterations per size (more iterations = more accurate average)
static const int WARMUP_ITERS = 3;
static const int BENCH_ITERS  = 10;

// Thresholds
static const double BW_THRESHOLD_GBPS = 100.0; // Minimum acceptable bandwidth

// ---- CUDA error check macro ----------------------------------------------

#define CUDA_CHECK(call)                                                        \
    do {                                                                        \
        cudaError_t err = (call);                                               \
        if (err != cudaSuccess) {                                               \
            fprintf(stderr, "[probe-bandwidth] CUDA error at %s:%d: %s\n",     \
                    __FILE__, __LINE__, cudaGetErrorString(err));               \
            return false;                                                       \
        }                                                                       \
    } while (0)

// ---- GPU kernel: copy src -> dst (bulk streaming read/write) --------------

__global__ void stream_copy(const float* __restrict__ src,
                             float*       __restrict__ dst,
                             size_t n) {
    size_t idx    = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    size_t stride = (size_t)gridDim.x  * blockDim.x;
    for (size_t i = idx; i < n; i += stride) {
        dst[i] = src[i];
    }
}

// ---- Kernel launch parameters for GH200 ----------------------------------
// 132 SMs, 256 threads/block gives good occupancy for streaming
static const int THREADS = 256;
static const int BLOCKS  = 4096; // ~1M threads total, saturates NVLink

// ---- Timing helper --------------------------------------------------------

struct BwResult {
    double bw_gbps;
    double elapsed_s;
    bool   valid;
    char   error[256];
};

// ---- Measure one direction: src placement -> dst placement ----------------

static BwResult measure_bandwidth(
    float* src, size_t src_size,
    float* dst, size_t dst_size,
    size_t transfer_bytes,
    cudaStream_t stream)
{
    BwResult r{};
    r.valid = false;

    size_t n = transfer_bytes / sizeof(float);

    // Warmup passes
    for (int i = 0; i < WARMUP_ITERS; i++) {
        stream_copy<<<BLOCKS, THREADS, 0, stream>>>(src, dst, n);
    }
    cudaError_t err = cudaStreamSynchronize(stream);
    if (err != cudaSuccess) {
        snprintf(r.error, sizeof(r.error), "warmup sync: %s", cudaGetErrorString(err));
        return r;
    }

    // Timed benchmark
    auto t0 = std::chrono::high_resolution_clock::now();
    for (int i = 0; i < BENCH_ITERS; i++) {
        stream_copy<<<BLOCKS, THREADS, 0, stream>>>(src, dst, n);
    }
    err = cudaStreamSynchronize(stream);
    auto t1 = std::chrono::high_resolution_clock::now();

    if (err != cudaSuccess) {
        snprintf(r.error, sizeof(r.error), "bench sync: %s", cudaGetErrorString(err));
        return r;
    }

    r.elapsed_s = std::chrono::duration<double>(t1 - t0).count();
    // Total bytes transferred across all iterations
    double total_bytes = (double)transfer_bytes * BENCH_ITERS;
    r.bw_gbps = total_bytes / r.elapsed_s / 1e9;
    r.valid = true;
    return r;
}

// ---- JSON output helpers --------------------------------------------------

static void json_bw_entry(const char* label, size_t bytes, BwResult& r) {
    double mb = bytes / 1e6;
    if (r.valid) {
        printf("    {\n");
        printf("      \"size_bytes\": %zu,\n", bytes);
        printf("      \"size_mb\": %.1f,\n", mb);
        printf("      \"bw_gbps\": %.2f,\n", r.bw_gbps);
        printf("      \"elapsed_s\": %.4f,\n", r.elapsed_s);
        printf("      \"iterations\": %d,\n", BENCH_ITERS);
        printf("      \"above_threshold\": %s\n", r.bw_gbps >= BW_THRESHOLD_GBPS ? "true" : "false");
        printf("    }");
    } else {
        printf("    {\n");
        printf("      \"size_bytes\": %zu,\n", bytes);
        printf("      \"size_mb\": %.1f,\n", mb);
        printf("      \"bw_gbps\": null,\n");
        printf("      \"error\": \"%s\"\n", r.error);
        printf("    }");
    }
}

// ---- Main benchmark -------------------------------------------------------

int main() {
    // ---- Detect hardware --------------------------------------------------

    int device_id = 0;
    int device_count = 0;
    cudaGetDeviceCount(&device_count);
    if (device_count == 0) {
        printf("{\n");
        printf("  \"probe\": \"bandwidth\",\n");
        printf("  \"status\": \"error\",\n");
        printf("  \"error\": \"no CUDA devices found\"\n");
        printf("}\n");
        return 1;
    }

    cudaSetDevice(device_id);

    cudaDeviceProp prop;
    cudaGetDeviceProperties(&prop, device_id);

    bool is_gh200 = (strstr(prop.name, "GH200") != nullptr);
    int  sm_major = prop.major;
    int  sm_minor = prop.minor;

    fprintf(stderr, "[probe-bandwidth] GPU: %s (sm_%d%d)\n",
            prop.name, sm_major, sm_minor);
    fprintf(stderr, "[probe-bandwidth] Managed memory: %s\n",
            prop.managedMemory ? "yes" : "no");

    if (!prop.managedMemory) {
        printf("{\n");
        printf("  \"probe\": \"bandwidth\",\n");
        printf("  \"status\": \"error\",\n");
        printf("  \"error\": \"GPU does not support managed memory — cannot test NVLink-C2C\"\n");
        printf("}\n");
        return 1;
    }

    // ---- Allocate working buffers per size --------------------------------
    // We allocate the max size once and reuse for smaller tests.

    size_t MAX_SIZE = SIZES[N_SIZES - 1];
    size_t n_max    = MAX_SIZE / sizeof(float);

    float* cpu_buf = nullptr;
    float* gpu_buf = nullptr;

    {
        cudaError_t e1 = cudaMallocManaged(&cpu_buf, MAX_SIZE, cudaMemAttachGlobal);
        cudaError_t e2 = cudaMallocManaged(&gpu_buf, MAX_SIZE, cudaMemAttachGlobal);
        if (e1 != cudaSuccess || e2 != cudaSuccess) {
            printf("{\n");
            printf("  \"probe\": \"bandwidth\",\n");
            printf("  \"status\": \"error\",\n");
            printf("  \"error\": \"cudaMallocManaged failed (OOM or no managed memory support)\"\n");
            printf("}\n");
            return 1;
        }
    }

    // ---- Explicit placement via cudaMemAdvise ----------------------------
    //
    // cpu_buf: preferred location = CPU (Grace LPDDR5X)
    //          accessed by GPU   = tells PME to map pages for GPU access
    // gpu_buf: preferred location = GPU device 0 (H100 HBM3e)
    //          accessed by CPU   = tells PME to map pages for CPU access
    //
    // This forces NVLink-C2C traffic rather than automatic page migration.
    // Reference: research/15-gh200-real-benchmarks.md — cudaMemAdvise strategies

    cudaMemAdvise(cpu_buf, MAX_SIZE, cudaMemAdviseSetPreferredLocation, cudaCpuDeviceId);
    cudaMemAdvise(cpu_buf, MAX_SIZE, cudaMemAdviseSetAccessedBy, device_id);

    cudaMemAdvise(gpu_buf, MAX_SIZE, cudaMemAdviseSetPreferredLocation, device_id);
    cudaMemAdvise(gpu_buf, MAX_SIZE, cudaMemAdviseSetAccessedBy, cudaCpuDeviceId);

    // Prefetch to establish placement before benchmarking
    // (avoid measuring page fault latency in the benchmark itself)
    cudaMemPrefetchAsync(cpu_buf, MAX_SIZE, cudaCpuDeviceId, 0);
    cudaDeviceSynchronize();
    cudaMemPrefetchAsync(gpu_buf, MAX_SIZE, device_id, 0);
    cudaDeviceSynchronize();

    // Initialize data on CPU side
    for (size_t i = 0; i < n_max; i++) {
        cpu_buf[i] = 1.0f;
        gpu_buf[i] = 0.0f;
    }
    cudaDeviceSynchronize();

    // ---- Verify placement via cudaMemRangeGetAttribute ------------------

    cudaMemRangeAttribute attr;
    int cpu_location = -1;
    int gpu_location = -1;

    // Query preferred location of cpu_buf (should be cudaCpuDeviceId = -1)
    cudaMemRangeGetAttribute(&cpu_location, sizeof(int),
                              cudaMemRangeAttributePreferredLocation,
                              cpu_buf, MAX_SIZE);
    cudaMemRangeGetAttribute(&gpu_location, sizeof(int),
                              cudaMemRangeAttributePreferredLocation,
                              gpu_buf, MAX_SIZE);

    fprintf(stderr, "[probe-bandwidth] cpu_buf preferred location: %d (expect %d = CPU)\n",
            cpu_location, cudaCpuDeviceId);
    fprintf(stderr, "[probe-bandwidth] gpu_buf preferred location: %d (expect %d = GPU)\n",
            gpu_location, device_id);

    bool placement_cpu_ok = (cpu_location == cudaCpuDeviceId);
    bool placement_gpu_ok = (gpu_location == device_id);

    // ---- Create streams --------------------------------------------------

    cudaStream_t stream;
    cudaStreamCreate(&stream);

    // ---- Run benchmarks --------------------------------------------------

    fprintf(stderr, "[probe-bandwidth] Running bandwidth sweep (%d sizes, %d iters each)...\n",
            N_SIZES, BENCH_ITERS);

    // HBM3e -> LPDDR5X: GPU copies FROM cpu_buf (LPDDR5X) TO gpu_buf (HBM3e)
    //   NVLink-C2C direction: CPU -> GPU (C2C read by GPU)
    std::vector<BwResult> lpddr_to_hbm(N_SIZES);

    // LPDDR5X -> HBM3e: GPU copies FROM gpu_buf (HBM3e) back TO cpu_buf (LPDDR5X)
    //   NVLink-C2C direction: GPU -> CPU (C2C write by GPU)
    std::vector<BwResult> hbm_to_lpddr(N_SIZES);

    for (int s = 0; s < N_SIZES; s++) {
        size_t sz = SIZES[s];
        if (sz > MAX_SIZE) continue;

        fprintf(stderr, "[probe-bandwidth] Size %.0f MB: LPDDR5X->HBM3e... ",
                sz / 1e6);
        // Restore placement before each measurement
        cudaMemPrefetchAsync(cpu_buf, sz, cudaCpuDeviceId, stream);
        cudaMemPrefetchAsync(gpu_buf, sz, device_id,       stream);
        cudaStreamSynchronize(stream);

        // LPDDR5X -> HBM3e: GPU kernel reads from cpu_buf (LPDDR5X) -> gpu_buf (HBM3e)
        lpddr_to_hbm[s] = measure_bandwidth(cpu_buf, sz, gpu_buf, sz, sz, stream);
        fprintf(stderr, "%.1f GB/s\n",
                lpddr_to_hbm[s].valid ? lpddr_to_hbm[s].bw_gbps : 0.0);

        fprintf(stderr, "[probe-bandwidth] Size %.0f MB: HBM3e->LPDDR5X... ",
                sz / 1e6);
        // Restore placement
        cudaMemPrefetchAsync(cpu_buf, sz, cudaCpuDeviceId, stream);
        cudaMemPrefetchAsync(gpu_buf, sz, device_id,       stream);
        cudaStreamSynchronize(stream);

        // HBM3e -> LPDDR5X: GPU kernel reads from gpu_buf (HBM3e) -> cpu_buf (LPDDR5X)
        hbm_to_lpddr[s] = measure_bandwidth(gpu_buf, sz, cpu_buf, sz, sz, stream);
        fprintf(stderr, "%.1f GB/s\n",
                hbm_to_lpddr[s].valid ? hbm_to_lpddr[s].bw_gbps : 0.0);
    }

    // ---- Steady-state bandwidth (largest size) ---------------------------

    BwResult& ss_l2h = lpddr_to_hbm[N_SIZES - 1];
    BwResult& ss_h2l = hbm_to_lpddr[N_SIZES - 1];

    double steady_l2h = ss_l2h.valid ? ss_l2h.bw_gbps : 0.0;
    double steady_h2l = ss_h2l.valid ? ss_h2l.bw_gbps : 0.0;

    bool bw_l2h_pass = (steady_l2h >= BW_THRESHOLD_GBPS);
    bool bw_h2l_pass = (steady_h2l >= BW_THRESHOLD_GBPS);
    bool placement_works = placement_cpu_ok && placement_gpu_ok;
    bool overall_pass = bw_l2h_pass && bw_h2l_pass && placement_works;

    fprintf(stderr, "[probe-bandwidth] Steady-state LPDDR5X->HBM3e: %.1f GB/s (threshold %.0f GB/s, %s)\n",
            steady_l2h, BW_THRESHOLD_GBPS, bw_l2h_pass ? "PASS" : "FAIL");
    fprintf(stderr, "[probe-bandwidth] Steady-state HBM3e->LPDDR5X: %.1f GB/s (threshold %.0f GB/s, %s)\n",
            steady_h2l, BW_THRESHOLD_GBPS, bw_h2l_pass ? "PASS" : "FAIL");

    // ---- Emit JSON -------------------------------------------------------

    printf("{\n");
    printf("  \"probe\": \"bandwidth\",\n");
    printf("  \"status\": \"%s\",\n", overall_pass ? "ok" : "fail");
    printf("  \"pass\": %s,\n", overall_pass ? "true" : "false");
    printf("  \"timestamp\": \"\",\n");  // Filled by validate.sh
    printf("  \"gpu\": \"%s\",\n", prop.name);
    printf("  \"is_gh200\": %s,\n", is_gh200 ? "true" : "false");
    printf("  \"compute_capability\": \"%d.%d\",\n", sm_major, sm_minor);
    printf("  \"threshold_gbps\": %.1f,\n", BW_THRESHOLD_GBPS);
    printf("  \"placement\": {\n");
    printf("    \"cpu_buf_preferred_location\": %d,\n", cpu_location);
    printf("    \"gpu_buf_preferred_location\": %d,\n", gpu_location);
    printf("    \"cpu_placement_ok\": %s,\n", placement_cpu_ok ? "true" : "false");
    printf("    \"gpu_placement_ok\": %s,\n", placement_gpu_ok ? "true" : "false");
    printf("    \"placement_works\": %s\n", placement_works ? "true" : "false");
    printf("  },\n");
    printf("  \"steady_state\": {\n");
    printf("    \"size_gb\": %.0f,\n", SIZES[N_SIZES - 1] / 1e9);
    printf("    \"lpddr5x_to_hbm3e_gbps\": %.2f,\n", steady_l2h);
    printf("    \"hbm3e_to_lpddr5x_gbps\": %.2f,\n", steady_h2l);
    printf("    \"lpddr5x_to_hbm3e_pass\": %s,\n", bw_l2h_pass ? "true" : "false");
    printf("    \"hbm3e_to_lpddr5x_pass\": %s\n",  bw_h2l_pass ? "true" : "false");
    printf("  },\n");
    printf("  \"sweep_lpddr5x_to_hbm3e\": [\n");
    for (int s = 0; s < N_SIZES; s++) {
        json_bw_entry("lpddr5x_to_hbm3e", SIZES[s], lpddr_to_hbm[s]);
        printf("%s\n", (s < N_SIZES - 1) ? "," : "");
    }
    printf("  ],\n");
    printf("  \"sweep_hbm3e_to_lpddr5x\": [\n");
    for (int s = 0; s < N_SIZES; s++) {
        json_bw_entry("hbm3e_to_lpddr5x", SIZES[s], hbm_to_lpddr[s]);
        printf("%s\n", (s < N_SIZES - 1) ? "," : "");
    }
    printf("  ]\n");
    printf("}\n");

    // ---- Cleanup ---------------------------------------------------------

    cudaStreamDestroy(stream);
    cudaFree(cpu_buf);
    cudaFree(gpu_buf);

    return overall_pass ? 0 : 1;
}
