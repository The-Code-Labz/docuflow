#!/bin/bash
# start.sh — Start Document Parser FastAPI + MCP server
# ───────────────────────────────────────────────────────
# FastAPI REST  → http://0.0.0.0:8765  (docs at /docs)
# MCP SSE       → http://0.0.0.0:8766/sse

set -e

# Resolve project root regardless of where this script is called from
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# ── Critical: tell Python where to find the 'server' package ──
export PYTHONPATH="${SCRIPT_DIR}:${PYTHONPATH}"

# Activate venv if present
if [ -f "${SCRIPT_DIR}/venv/bin/activate" ]; then
    source "${SCRIPT_DIR}/venv/bin/activate"
fi

echo ""
echo "  Document Parser — Starting servers"
echo "═══════════════════════════════════════════"
echo "  FastAPI REST  →  http://0.0.0.0:8765"
echo "  MCP SSE       →  http://0.0.0.0:8766/sse"
echo "  API Docs      →  http://0.0.0.0:8765/docs"
echo "  PYTHONPATH    →  ${PYTHONPATH}"
echo "═══════════════════════════════════════════"
echo ""

# MCP server — run as script (not -m) so sys.path.insert in file also helps
MCP_HOST=0.0.0.0 MCP_PORT=8766 python3 "${SCRIPT_DIR}/server/mcp_server.py" &
MCP_PID=$!
echo "[+] MCP server started (PID: $MCP_PID)"

# FastAPI — PYTHONPATH is set so uvicorn can resolve server.api:app
python3 -m uvicorn server.api:app --host 0.0.0.0 --port 8765 &
API_PID=$!
echo "[+] FastAPI started (PID: $API_PID)"

echo ""
echo "[→] Both servers running. Press Ctrl+C to stop."
echo ""

trap "kill $MCP_PID $API_PID 2>/dev/null; echo ''; echo '[→] Servers stopped.'" EXIT INT TERM
wait
