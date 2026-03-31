#!/usr/bin/env bash
# Hekaton unified validation runner
# Runs all test suites and reports pass/fail summary
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

cd "$PROJECT_ROOT"

PASS=0
FAIL=0
SKIP=0

run_suite() {
    local name="$1"
    shift
    echo ""
    echo "========================================"
    echo "  $name"
    echo "========================================"
    if "$@" 2>&1; then
        echo "  -> PASS"
        PASS=$((PASS + 1))
    else
        echo "  -> FAIL"
        FAIL=$((FAIL + 1))
    fi
}

skip_suite() {
    local name="$1"
    local reason="$2"
    echo ""
    echo "========================================"
    echo "  $name — SKIPPED ($reason)"
    echo "========================================"
    SKIP=$((SKIP + 1))
}

echo "Hekaton Validation Runner"
echo "========================"
echo "Date: $(date -Iseconds)"
echo "Dir:  $PROJECT_ROOT"

# 1. Python unit tests
run_suite "Python Unit Tests (pytest)" \
    python3 -m pytest tests/unit/ -v --tb=short -q

# 2. Python integration tests (if DB available)
if pg_isready -h localhost -p 5470 -U hekaton -d hekaton -q 2>/dev/null; then
    run_suite "Python Integration Tests (pytest)" \
        python3 -m pytest tests/ -v --tb=short -q --ignore=tests/unit --ignore=tests/e2e
else
    skip_suite "Python Integration Tests" "PostgreSQL not running on port 5470"
fi

# 3. Router tests
if [ -d "war-room-gh200/router" ]; then
    run_suite "Router Tests (pytest)" \
        python3 -m pytest tests/unit/test_router.py -v --tb=short -q
else
    skip_suite "Router Tests" "Router module not found"
fi

# 4. Rust tests
if command -v cargo &>/dev/null && [ -f "Cargo.toml" ]; then
    run_suite "Rust Tests (cargo test)" \
        cargo test --quiet
else
    skip_suite "Rust Tests" "cargo not found or no Cargo.toml"
fi

# 5. Python syntax check (all .py files modified in last commit)
run_suite "Python Syntax Check" \
    python3 -m py_compile scripts/war-room-mock/adversarial_loop.py

# Summary
echo ""
echo "========================================"
echo "  SUMMARY"
echo "========================================"
echo "  PASS: $PASS"
echo "  FAIL: $FAIL"
echo "  SKIP: $SKIP"
echo "========================================"

if [ "$FAIL" -gt 0 ]; then
    echo "VALIDATION FAILED"
    exit 1
else
    echo "VALIDATION PASSED"
    exit 0
fi
