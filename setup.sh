#!/usr/bin/env bash
set -euo pipefail

# Hekaton Core — First-time setup
# Usage: ./setup.sh
# Run this once after cloning. Re-running is safe (idempotent).

echo "=== Hekaton Core Setup ==="
echo ""

# ── Check prerequisites ────────────────────────────────────────────────────────

command -v python3 >/dev/null 2>&1 || {
  echo "Error: python3 is required but not installed."
  echo "  Ubuntu/Debian: sudo apt install python3 python3-venv python3-pip"
  echo "  macOS:         brew install python@3.12"
  exit 1
}

PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PYTHON_MAJOR=$(python3 -c "import sys; print(sys.version_info.major)")
PYTHON_MINOR=$(python3 -c "import sys; print(sys.version_info.minor)")

if [ "$PYTHON_MAJOR" -lt 3 ] || { [ "$PYTHON_MAJOR" -eq 3 ] && [ "$PYTHON_MINOR" -lt 10 ]; }; then
  echo "Error: Python 3.10+ required, found ${PYTHON_VERSION}."
  exit 1
fi

echo "Python ${PYTHON_VERSION} detected."

command -v docker >/dev/null 2>&1 || {
  echo "Warning: Docker not found. PostgreSQL (required for memory system) won't start."
  echo "  Install Docker: https://docs.docker.com/get-docker/"
  echo "  Continuing setup — run 'docker compose up -d' manually when Docker is available."
}

if command -v docker >/dev/null 2>&1; then
  if ! docker compose version >/dev/null 2>&1; then
    if ! docker-compose version >/dev/null 2>&1; then
      echo "Warning: 'docker compose' not found. Try installing Docker Desktop or the Compose plugin."
    fi
  fi
fi

# ── Environment ────────────────────────────────────────────────────────────────

if [ ! -f .env ]; then
  if [ -f .env.example ]; then
    cp .env.example .env
    echo "Created .env from .env.example"
    echo "  --> Edit .env and set: HEKATON_DB_PASSWORD, GEMINI_API_KEY"
    echo "  --> LAMBDA_API_KEY is only needed for GH200 cloud deployment"
  else
    echo "Warning: .env.example not found. Create .env manually."
  fi
else
  echo ".env already exists, skipping copy."
fi

# ── Python virtual environment ─────────────────────────────────────────────────

if [ ! -d .venv ]; then
  echo ""
  echo "Creating Python virtual environment..."
  python3 -m venv .venv
fi

echo "Activating virtual environment..."
# shellcheck source=/dev/null
source .venv/bin/activate

# ── Dependencies ───────────────────────────────────────────────────────────────

echo ""
echo "Installing Python dependencies..."
pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet
echo "Dependencies installed."

# ── PostgreSQL / Database ──────────────────────────────────────────────────────

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  echo ""
  echo "Checking PostgreSQL status..."

  # Source .env to get DB password
  set -a
  # shellcheck source=.env
  [ -f .env ] && source .env
  set +a

  if docker compose ps postgres 2>/dev/null | grep -q "Up\|running"; then
    echo "PostgreSQL already running."
  else
    if [ -z "${HEKATON_DB_PASSWORD:-}" ]; then
      echo "Warning: HEKATON_DB_PASSWORD not set in .env — skipping database start."
      echo "  Set it and run: docker compose up -d"
    else
      echo "Starting PostgreSQL..."
      docker compose up -d postgres
      echo "Waiting for PostgreSQL to be ready..."
      for i in $(seq 1 15); do
        if docker compose exec postgres pg_isready -U hekaton >/dev/null 2>&1; then
          echo "PostgreSQL is ready."
          break
        fi
        if [ "$i" -eq 15 ]; then
          echo "Warning: PostgreSQL did not become ready in time. Check: docker compose logs postgres"
        fi
        sleep 2
      done
    fi
  fi
else
  echo ""
  echo "Skipping PostgreSQL start (Docker not available)."
  echo "  The memory system requires PostgreSQL. Start it manually when ready:"
  echo "  docker compose up -d"
fi

# ── Verify test suite ──────────────────────────────────────────────────────────

echo ""
echo "Running unit tests (fast, no GPU required)..."
if python3 -m pytest tests/unit/ -q --tb=short 2>&1 | tail -5; then
  echo "Unit tests passed."
else
  echo "Warning: some unit tests failed. Check the output above."
  echo "  This may be expected if optional dependencies (e.g. torch with CUDA) are not installed."
fi

# ── Done ───────────────────────────────────────────────────────────────────────

echo ""
echo "=== Setup complete ==="
echo ""
echo "Next steps:"
echo "  1. Edit .env — set HEKATON_DB_PASSWORD and GEMINI_API_KEY"
echo "  2. Start services:    docker compose up -d"
echo "  3. Run full tests:    source .venv/bin/activate && pytest tests/"
echo "  4. Run a benchmark:   python3 scripts/run_benchmark.py --level 1"
echo "  5. Start dashboard:   python3 war-room-gh200/dashboard/api.py"
echo "     Then open:         http://localhost:8475"
echo ""
echo "For GH200 deployment:"
echo "  HEKATON_FORMATION=heavy-hitter-tq ./scripts/gh200-deploy.sh YOUR_GH200_IP"
echo ""
echo "Using Claude Code? Run 'claude' in this directory — CLAUDE.md has full context."
