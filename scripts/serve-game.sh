#!/bin/bash
# Serve War Room game builds for browser testing
# Usage: ./serve-game.sh [workspace_dir] [port]
#
# After GH200 mission completes, SCP the workspace back:
#   scp -r ubuntu@GH200_IP:/workspace/WR-*/index.html ./results/games/
# Then serve locally:
#   ./serve-game.sh ./results/games 8888

set -e

SERVE_DIR="${1:-./results/games}"
PORT="${2:-8888}"

if [ ! -d "$SERVE_DIR" ]; then
    echo "Directory $SERVE_DIR does not exist."
    echo "Usage: $0 [directory] [port]"
    echo ""
    echo "After a GH200 game mission, retrieve files with:"
    echo "  scp -r ubuntu@GH200_IP:/workspace/WR-*/index.html $SERVE_DIR/"
    exit 1
fi

echo "Serving War Room game builds from: $SERVE_DIR"
echo "Open in browser: http://localhost:$PORT"
echo ""
ls -la "$SERVE_DIR"/*.html 2>/dev/null || echo "(no .html files found yet)"
echo ""
echo "Press Ctrl+C to stop."

cd "$SERVE_DIR"
python3 -m http.server "$PORT" --bind 0.0.0.0
