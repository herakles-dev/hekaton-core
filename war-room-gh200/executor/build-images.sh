#!/bin/bash
# Build sandbox images for Hekaton code execution
# Run this on GH200 before starting validation
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
echo "Building hekaton-python sandbox image..."
docker build -t hekaton-python:latest -f "$SCRIPT_DIR/Dockerfile.python" "$SCRIPT_DIR"
echo "Building hekaton-node sandbox image..."
docker build -t hekaton-node:latest -f "$SCRIPT_DIR/Dockerfile.node" "$SCRIPT_DIR"
echo "Verifying images..."
docker run --rm hekaton-python:latest python3 -c "import pytest, flask, fastapi; print('Python sandbox OK')"
docker run --rm hekaton-node:latest node -e "try{require('jest');require('express');console.log('Node sandbox OK')}catch(e){console.error(e);process.exit(1)}"
docker run --rm hekaton-python:latest python3 -c "import flask_sqlalchemy, alembic; print('Python expanded OK')"
docker run --rm -e NODE_PATH=/usr/local/lib/node_modules hekaton-node:latest node -e "require('jsdom'); require('react'); require('typescript'); console.log('Node expanded OK')"
echo "All sandbox images built and verified."
