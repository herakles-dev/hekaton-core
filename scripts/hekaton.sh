#!/usr/bin/env bash
# Hekaton workspace manager — switch between modes, run common tasks
# Usage: ./scripts/hekaton.sh <command> [args]

set -euo pipefail
cd "$(dirname "$0")/.."

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

case "${1:-help}" in

  ## ---- MODE SWITCHING ----

  research)
    echo -e "${CYAN}[RESEARCH MODE]${NC} Opening Athenaeum search..."
    echo "Library: hekaton-research (ID: 113)"
    echo ""
    if [ -n "${2:-}" ]; then
      curl -s "http://localhost:8140/api/libraries/113/search?q=${2}&mode=hybrid&limit=5" \
        | jq '.results[] | {doc: .document_title, text: .text[:200]}'
    else
      echo "Usage: ./scripts/hekaton.sh research \"query\""
      echo "       ./scripts/hekaton.sh research-list"
    fi
    ;;

  research-list)
    echo -e "${CYAN}[RESEARCH]${NC} Documents in library:"
    curl -s "http://localhost:8140/api/libraries/113/documents" | jq -r '.[] | "  \(.id): \(.title)"'
    ;;

  research-read)
    if [ -z "${2:-}" ]; then echo "Usage: ./scripts/hekaton.sh research-read DOC_ID"; exit 1; fi
    curl -s "http://localhost:8140/api/libraries/113/documents/${2}" | jq -r '.full_text'
    ;;

  research-ingest)
    echo -e "${CYAN}[INGEST]${NC} Ingesting research docs to Athenaeum..."
    for f in research/*.md; do
      echo -n "  $f... "
      curl -s -X POST "http://localhost:8140/api/libraries/113/upload" \
        -H "Remote-User: ${HEKATON_ATHENAEUM_USER:-user@your-domain.example.com}" -F "file=@$f" > /dev/null && echo "ok" || echo "FAIL"
    done
    echo -e "${GREEN}Done.${NC} Library stats:"
    curl -s "http://localhost:8140/api/libraries/113" | jq '{documents: .document_count, chunks: .chunk_count}'
    ;;

  ## ---- DEVELOPMENT ----

  build)
    echo -e "${GREEN}[BUILD]${NC} cargo build --features mock"
    cargo build --features mock 2>&1
    ;;

  test)
    echo -e "${GREEN}[TEST]${NC} Running all tests..."
    cargo test 2>&1
    if [ -f requirements.txt ]; then
      echo -e "${GREEN}[PYTEST]${NC}"
      python3 -m pytest tests/ -v 2>&1 || true
    fi
    ;;

  check)
    echo -e "${GREEN}[CHECK]${NC} cargo clippy + fmt check"
    cargo clippy --all-targets --features mock 2>&1
    cargo fmt --check 2>&1 || echo -e "${YELLOW}Format issues found. Run: cargo fmt${NC}"
    ;;

  ci)
    echo -e "${GREEN}[CI]${NC} Full CI pipeline..."
    cargo fmt --check 2>&1
    cargo clippy --all-targets --features mock -- -D warnings 2>&1
    cargo test 2>&1
    echo -e "${GREEN}CI passed.${NC}"
    ;;

  ## ---- INFRASTRUCTURE ----

  up)
    echo -e "${GREEN}[DOCKER]${NC} Starting Neo4j + Postgres..."
    source .env 2>/dev/null || { cp .env.example .env && echo "Created .env from .env.example — please edit it"; }
    docker compose up -d
    ;;

  down)
    docker compose down
    ;;

  status)
    echo -e "${CYAN}=== Hekaton Project Status ===${NC}"
    echo ""
    echo -e "${CYAN}Git:${NC}"
    git log --oneline -5 2>/dev/null || echo "  Not a git repo"
    echo ""
    echo -e "${CYAN}Docker:${NC}"
    docker compose ps 2>/dev/null || echo "  Not running"
    echo ""
    echo -e "${CYAN}Rust:${NC}"
    cargo metadata --format-version 1 2>/dev/null | jq -r '.workspace_members[]' || echo "  Cargo not configured"
    echo ""
    echo -e "${CYAN}Research:${NC}"
    echo "  $(ls research/*.md 2>/dev/null | wc -l) documents locally"
    curl -s "http://localhost:8140/api/libraries/113" 2>/dev/null | jq '"  Athenaeum: \(.document_count) docs, \(.chunk_count) chunks"' -r || echo "  Athenaeum offline"
    echo ""
    echo -e "${CYAN}Spec:${NC}"
    grep "^## Phase" spec.md 2>/dev/null | head -10
    ;;

  ## ---- GATE PROTOCOL ----

  gate)
    echo -e "${YELLOW}[GATE]${NC} Use Claude CLI skill:"
    echo "  /hekaton-gate start <phase>   # Begin phase with full protocol"
    echo "  /hekaton-gate review <gate>   # Gate decision with bias audit"
    echo "  /hekaton-gate harden <doc>    # Harden a document"
    ;;

  ## ---- GH200 VALIDATION ----

  validate-gh200)
    echo -e "${RED}[GH200 VALIDATION]${NC} Pre-flight for cloud session"
    echo "This script is a placeholder. Write actual probes in Phase 2A."
    echo ""
    echo "Planned probes:"
    echo "  1. nvidia-smi nvlink --status"
    echo "  2. /proc/meminfo (LPDDR5X verification)"
    echo "  3. CUDA unified memory bandwidth test"
    echo "  4. cudarc allocator smoke test"
    echo "  5. Arrow zero-copy verification"
    echo "  6. Mamba-2 weight loading"
    ;;

  ## ---- HELP ----

  help|*)
    echo -e "${CYAN}Hekaton Workspace Manager${NC}"
    echo ""
    echo "RESEARCH:"
    echo "  research \"query\"    Search Athenaeum (programmatic)"
    echo "  research-list       List all research documents"
    echo "  research-read ID    Read full document by ID"
    echo "  research-ingest     Batch ingest research/ to Athenaeum"
    echo ""
    echo "DEVELOPMENT:"
    echo "  build               cargo build --features mock"
    echo "  test                cargo test + pytest"
    echo "  check               clippy + fmt check"
    echo "  ci                  Full CI pipeline"
    echo ""
    echo "INFRASTRUCTURE:"
    echo "  up                  Start Neo4j + Postgres"
    echo "  down                Stop services"
    echo "  status              Project overview"
    echo ""
    echo "PROTOCOL:"
    echo "  gate                Gate protocol help"
    echo "  validate-gh200      GH200 validation pre-flight"
    ;;

esac
