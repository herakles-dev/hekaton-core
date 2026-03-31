// probe-memory.cu — CUDA memory placement verification for GH200
//
// Tests:
//   1. cudaMemAdvise SetPreferredLocation for HBM3e and LPDDR5X
//   2. cudaMemRangeGetAttribute to verify placement was applied
//   3. Unified allocation spanning both memory types
//   4. Prefetch round-trip: CPU -> GPU -> CPU
//   5. Kernel access to CPU-resident memory via NVLink-C2C
//
// Compile: nvcc -O3 -arch=sm_90 -std=c++17 -o bin/probe-memory probe-memory.cu
// Output:  JSON to stdout

#include <cuda_runtime.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>

// ---- CUDA check macro -----------------------------------------------------

#define CUDA_CHECK(call, label)                                                 \
    do {                                                                        \
        cudaError_t _e = (call);                                                \
        if (_e != cudaSuccess) {                                                \
            fprintf(stderr, "[probe-memory] CUDA error [%s]: %s\n",            \
                    (label), cudaGetErrorString(_e));                           \
            errors++;                                                           \
        }                                                                       \
    } while (0)

// ---- Test sizes -----------------------------------------------------------

static const size_t TEST_SIZE = 256ULL * 1024 * 1024; // 256 MB — enough to verify placement

// ---- Kernel: verify values set by CPU are visible on GPU ------------------

__global__ void verify_pattern(const uint8_t* buf, size_t n,
                                uint32_t* mismatch_count) {
    size_t idx = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    size_t stride = (size_t)gridDim.x * blockDim.x;
    uint32_t local_mismatches = 0;
    for (size_t i = idx; i < n; i += stride) {
        if (buf[i] != (uint8_t)(i & 0xFF)) {
            local_mismatches++;
        }
    }
    atomicAdd(mismatch_count, local_mismatches);
}

// ---- Kernel: write pattern from GPU to CPU-resident buffer ----------------

__global__ void write_pattern_gpu(uint8_t* buf, size_t n) {
    size_t idx = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    size_t stride = (size_t)gridDim.x * blockDim.x;
    for (size_t i = idx; i < n; i += stride) {
        buf[i] = (uint8_t)(i & 0xFF);
    }
}

// ---- JSON helpers ---------------------------------------------------------

struct TestResult {
    const char* name;
    bool        pass;
    char        detail[512];
};

static void print_test(const TestResult& r, bool last) {
    char escaped[1024];
    const char* src = r.detail;
    char* dst = escaped;
    while (*src && (dst - escaped) < 1020) {
        if (*src == '"') { *dst++ = '\\'; }
        *dst++ = *src++;
    }
    *dst = '\0';
    printf("    {\"name\": \"%s\", \"pass\": %s, \"detail\": \"%s\"}%s\n",
           r.name, r.pass ? "true" : "false", escaped, last ? "" : ",");
}

// ---- Main -----------------------------------------------------------------

int main() {
    int errors = 0;
    int device_id = 0;

    // ---- Device check -----------------------------------------------------

    int device_count = 0;
    cudaGetDeviceCount(&device_count);
    if (device_count == 0) {
        printf("{\n  \"probe\": \"memory-placement\",\n  \"status\": \"error\",\n");
        printf("  \"error\": \"no CUDA devices\",\n  \"placement_works\": false\n}\n");
        return 1;
    }

    cudaSetDevice(device_id);
    cudaDeviceProp prop;
    cudaGetDeviceProperties(&prop, device_id);

    bool is_gh200 = (strstr(prop.name, "GH200") != nullptr);
    bool has_managed = (prop.managedMemory != 0);

    fprintf(stderr, "[probe-memory] GPU: %s, managedMemory=%d\n",
            prop.name, prop.managedMemory);

    if (!has_managed) {
        printf("{\n  \"probe\": \"memory-placement\",\n  \"status\": \"error\",\n");
        printf("  \"error\": \"GPU does not support managed memory\",\n  \"placement_works\": false\n}\n");
        return 1;
    }

    // ---- Test buffer allocations ------------------------------------------

    uint8_t*  cpu_buf   = nullptr; // Will be placed on LPDDR5X
    uint8_t*  gpu_buf   = nullptr; // Will be placed on HBM3e
    uint8_t*  uni_buf   = nullptr; // Unified — hardware decides
    uint32_t* mismatch  = nullptr; // GPU-side mismatch counter

    CUDA_CHECK(cudaMallocManaged(&cpu_buf,  TEST_SIZE,          cudaMemAttachGlobal), "alloc cpu_buf");
    CUDA_CHECK(cudaMallocManaged(&gpu_buf,  TEST_SIZE,          cudaMemAttachGlobal), "alloc gpu_buf");
    CUDA_CHECK(cudaMallocManaged(&uni_buf,  TEST_SIZE,          cudaMemAttachGlobal), "alloc uni_buf");
    CUDA_CHECK(cudaMallocManaged(&mismatch, sizeof(uint32_t),   cudaMemAttachGlobal), "alloc mismatch");
    if (errors > 0) {
        printf("{\n  \"probe\": \"memory-placement\",\n  \"status\": \"error\",\n");
        printf("  \"error\": \"managed memory allocation failed (OOM)\",\n  \"placement_works\": false\n}\n");
        return 1;
    }

    // ---- Test results collection -------------------------------------------

    static const int MAX_TESTS = 16;
    TestResult tests[MAX_TESTS];
    int n_tests = 0;

    // ---- Test 1: Preferred location — CPU (LPDDR5X) ----------------------

    {
        TestResult& t = tests[n_tests++];
        t.name = "set_preferred_location_cpu";
        int pre_errors = errors;

        CUDA_CHECK(
            cudaMemAdvise(cpu_buf, TEST_SIZE, cudaMemAdviseSetPreferredLocation, cudaCpuDeviceId),
            "advise cpu_buf preferred = CPU"
        );
        CUDA_CHECK(
            cudaMemPrefetchAsync(cpu_buf, TEST_SIZE, cudaCpuDeviceId, 0),
            "prefetch cpu_buf to CPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync after cpu prefetch");

        int location = -99;
        CUDA_CHECK(
            cudaMemRangeGetAttribute(&location, sizeof(int),
                                     cudaMemRangeAttributePreferredLocation,
                                     cpu_buf, TEST_SIZE),
            "query cpu_buf location"
        );

        t.pass = (errors == pre_errors) && (location == cudaCpuDeviceId);
        snprintf(t.detail, sizeof(t.detail),
                 "preferred_location=%d (expect %d=CPU)", location, cudaCpuDeviceId);
        fprintf(stderr, "[probe-memory] Test 1 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 2: Preferred location — GPU (HBM3e) ------------------------

    {
        TestResult& t = tests[n_tests++];
        t.name = "set_preferred_location_gpu";
        int pre_errors = errors;

        CUDA_CHECK(
            cudaMemAdvise(gpu_buf, TEST_SIZE, cudaMemAdviseSetPreferredLocation, device_id),
            "advise gpu_buf preferred = GPU"
        );
        CUDA_CHECK(
            cudaMemPrefetchAsync(gpu_buf, TEST_SIZE, device_id, 0),
            "prefetch gpu_buf to GPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync after gpu prefetch");

        int location = -99;
        CUDA_CHECK(
            cudaMemRangeGetAttribute(&location, sizeof(int),
                                     cudaMemRangeAttributePreferredLocation,
                                     gpu_buf, TEST_SIZE),
            "query gpu_buf location"
        );

        t.pass = (errors == pre_errors) && (location == device_id);
        snprintf(t.detail, sizeof(t.detail),
                 "preferred_location=%d (expect %d=GPU)", location, device_id);
        fprintf(stderr, "[probe-memory] Test 2 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 3: AccessedBy hint — GPU accesses CPU-resident data ---------

    {
        TestResult& t = tests[n_tests++];
        t.name = "accessed_by_gpu_hint";
        int pre_errors = errors;

        // Tell page migration engine: GPU will access cpu_buf over NVLink-C2C
        CUDA_CHECK(
            cudaMemAdvise(cpu_buf, TEST_SIZE, cudaMemAdviseSetAccessedBy, device_id),
            "advise cpu_buf accessed by GPU"
        );

        int accessed_by = -99;
        CUDA_CHECK(
            cudaMemRangeGetAttribute(&accessed_by, sizeof(int),
                                     cudaMemRangeAttributeAccessedBy,
                                     cpu_buf, sizeof(int)),
            "query cpu_buf accessed_by"
        );
        // Note: cudaMemRangeGetAttribute for AccessedBy returns a device bitmask
        // on some CUDA versions — just check no errors
        t.pass = (errors == pre_errors);
        snprintf(t.detail, sizeof(t.detail),
                 "AccessedBy hint applied, query result=%d", accessed_by);
        fprintf(stderr, "[probe-memory] Test 3 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 4: ReadMostly hint (embedding table pattern) ---------------

    {
        TestResult& t = tests[n_tests++];
        t.name = "read_mostly_hint";
        int pre_errors = errors;

        CUDA_CHECK(
            cudaMemAdvise(uni_buf, TEST_SIZE, cudaMemAdviseSetReadMostly, device_id),
            "advise uni_buf read-mostly"
        );

        int read_mostly = 0;
        CUDA_CHECK(
            cudaMemRangeGetAttribute(&read_mostly, sizeof(int),
                                     cudaMemRangeAttributeReadMostly,
                                     uni_buf, TEST_SIZE),
            "query uni_buf read_mostly"
        );

        t.pass = (errors == pre_errors) && (read_mostly != 0);
        snprintf(t.detail, sizeof(t.detail),
                 "ReadMostly attribute = %d (expect non-zero)", read_mostly);
        fprintf(stderr, "[probe-memory] Test 4 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 5: CPU write -> GPU read over NVLink-C2C -------------------
    // CPU sets a pattern in cpu_buf, GPU kernel verifies it.
    // This is the fundamental NVLink-C2C coherency test.

    {
        TestResult& t = tests[n_tests++];
        t.name = "cpu_write_gpu_read_nvlink";
        int pre_errors = errors;

        // Restore cpu_buf to CPU
        CUDA_CHECK(
            cudaMemAdvise(cpu_buf, TEST_SIZE, cudaMemAdviseSetPreferredLocation, cudaCpuDeviceId),
            "re-advise cpu_buf to CPU"
        );
        CUDA_CHECK(
            cudaMemPrefetchAsync(cpu_buf, TEST_SIZE, cudaCpuDeviceId, 0),
            "prefetch cpu_buf back to CPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync");

        // CPU writes pattern
        for (size_t i = 0; i < TEST_SIZE; i++) {
            cpu_buf[i] = (uint8_t)(i & 0xFF);
        }

        // Reset mismatch counter
        *mismatch = 0;
        CUDA_CHECK(
            cudaMemPrefetchAsync(mismatch, sizeof(uint32_t), device_id, 0),
            "prefetch mismatch counter to GPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync mismatch prefetch");

        // GPU reads cpu_buf via NVLink-C2C
        verify_pattern<<<4096, 256>>>(cpu_buf, TEST_SIZE, mismatch);
        CUDA_CHECK(cudaDeviceSynchronize(), "sync verify kernel");

        // Read back mismatch count
        CUDA_CHECK(
            cudaMemPrefetchAsync(mismatch, sizeof(uint32_t), cudaCpuDeviceId, 0),
            "prefetch mismatch back to CPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync mismatch readback");

        uint32_t mm = *mismatch;
        t.pass = (errors == pre_errors) && (mm == 0);
        snprintf(t.detail, sizeof(t.detail),
                 "mismatch_count=%u (expect 0), %zu bytes verified",
                 mm, TEST_SIZE);
        fprintf(stderr, "[probe-memory] Test 5 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 6: GPU write -> CPU read over NVLink-C2C -------------------
    // GPU writes pattern to cpu_buf, CPU reads it back.

    {
        TestResult& t = tests[n_tests++];
        t.name = "gpu_write_cpu_read_nvlink";
        int pre_errors = errors;

        // Ensure cpu_buf is CPU-preferred, GPU can write via NVLink-C2C
        CUDA_CHECK(
            cudaMemAdvise(cpu_buf, TEST_SIZE, cudaMemAdviseSetPreferredLocation, cudaCpuDeviceId),
            "advise cpu_buf to CPU"
        );
        CUDA_CHECK(
            cudaMemPrefetchAsync(cpu_buf, TEST_SIZE, cudaCpuDeviceId, 0),
            "prefetch cpu_buf to CPU before GPU write"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync");

        // Zero out on CPU
        memset(cpu_buf, 0, TEST_SIZE);

        // GPU writes pattern (accesses CPU memory over NVLink-C2C)
        write_pattern_gpu<<<4096, 256>>>(cpu_buf, TEST_SIZE);
        CUDA_CHECK(cudaDeviceSynchronize(), "sync gpu write");

        // CPU reads back and verifies
        uint64_t mismatches = 0;
        for (size_t i = 0; i < TEST_SIZE; i++) {
            if (cpu_buf[i] != (uint8_t)(i & 0xFF)) {
                mismatches++;
            }
        }

        t.pass = (errors == pre_errors) && (mismatches == 0);
        snprintf(t.detail, sizeof(t.detail),
                 "cpu_readback_mismatches=%llu (expect 0), %zu bytes verified",
                 (unsigned long long)mismatches, TEST_SIZE);
        fprintf(stderr, "[probe-memory] Test 6 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 7: Prefetch round-trip CPU -> GPU -> CPU -------------------

    {
        TestResult& t = tests[n_tests++];
        t.name = "prefetch_roundtrip";
        int pre_errors = errors;

        // Start on CPU
        CUDA_CHECK(
            cudaMemPrefetchAsync(gpu_buf, TEST_SIZE, cudaCpuDeviceId, 0),
            "prefetch gpu_buf to CPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync to cpu");

        // Move to GPU
        CUDA_CHECK(
            cudaMemPrefetchAsync(gpu_buf, TEST_SIZE, device_id, 0),
            "prefetch gpu_buf to GPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync to gpu");

        // Move back to CPU
        CUDA_CHECK(
            cudaMemPrefetchAsync(gpu_buf, TEST_SIZE, cudaCpuDeviceId, 0),
            "prefetch gpu_buf back to CPU"
        );
        CUDA_CHECK(cudaDeviceSynchronize(), "sync back to cpu");

        t.pass = (errors == pre_errors);
        snprintf(t.detail, sizeof(t.detail),
                 "prefetch CPU->GPU->CPU completed for %zu bytes", TEST_SIZE);
        fprintf(stderr, "[probe-memory] Test 7 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Test 8: Huge page suitability check -----------------------------
    // Test whether large aligned allocations work (needed for 1GB Arrow buffers)

    {
        TestResult& t = tests[n_tests++];
        t.name = "large_allocation_2gb";
        int pre_errors = errors;

        static const size_t LARGE_SIZE = 2ULL * 1024 * 1024 * 1024; // 2 GB
        void* large_buf = nullptr;
        cudaError_t err = cudaMallocManaged(&large_buf, LARGE_SIZE, cudaMemAttachGlobal);
        if (err == cudaSuccess) {
            // Advise CPU placement
            cudaMemAdvise(large_buf, LARGE_SIZE, cudaMemAdviseSetPreferredLocation, cudaCpuDeviceId);
            cudaMemFree(large_buf);
            t.pass = (errors == pre_errors);
            snprintf(t.detail, sizeof(t.detail),
                     "2 GB managed allocation successful");
        } else {
            t.pass = false;
            snprintf(t.detail, sizeof(t.detail),
                     "2 GB managed allocation failed: %s", cudaGetErrorString(err));
        }
        fprintf(stderr, "[probe-memory] Test 8 [%s]: %s — %s\n",
                t.name, t.pass ? "PASS" : "FAIL", t.detail);
    }

    // ---- Aggregate results ------------------------------------------------

    int passed = 0;
    int total  = n_tests;
    for (int i = 0; i < n_tests; i++) {
        if (tests[i].pass) passed++;
    }

    // placement_works = critical tests 1,2,5,6 all pass
    bool placement_works = tests[0].pass && tests[1].pass &&
                           tests[4].pass && tests[5].pass;

    bool overall_pass = (passed == total);

    fprintf(stderr, "[probe-memory] Results: %d/%d tests passed, placement_works=%s\n",
            passed, total, placement_works ? "true" : "false");

    // ---- Emit JSON -------------------------------------------------------

    printf("{\n");
    printf("  \"probe\": \"memory-placement\",\n");
    printf("  \"status\": \"%s\",\n", overall_pass ? "ok" : (placement_works ? "partial" : "fail"));
    printf("  \"pass\": %s,\n", overall_pass ? "true" : "false");
    printf("  \"placement_works\": %s,\n", placement_works ? "true" : "false");
    printf("  \"gpu\": \"%s\",\n", prop.name);
    printf("  \"is_gh200\": %s,\n", is_gh200 ? "true" : "false");
    printf("  \"tests_passed\": %d,\n", passed);
    printf("  \"tests_total\": %d,\n", total);
    printf("  \"tests\": [\n");
    for (int i = 0; i < n_tests; i++) {
        print_test(tests[i], i == n_tests - 1);
    }
    printf("  ]\n");
    printf("}\n");

    // Cleanup
    cudaFree(cpu_buf);
    cudaFree(gpu_buf);
    cudaFree(uni_buf);
    cudaFree(mismatch);

    return overall_pass ? 0 : 1;
}
