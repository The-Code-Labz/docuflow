#!/bin/bash
# start.sh — Start PDF Parser FastAPI + MCP server
# ──────────────────────────────────────────────────
# FastAPI REST  → http://0.0.0.0:8765  (docs at /docs)
# MCP SSE       → http://0.0.0.0:8766/sse

set -e

cd "$(dirname "$0")"

# Activate venv
if [ -f "venv/bin/activate" ]; then
    source venv/bin/activate
fi

echo ""
echo "  PDF Parser — Starting servers"
echo "═══════════════════════════════════════════"
echo "  FastAPI REST  →  http://0.0.0.0:8765"
echo "  MCP SSE       →  http://0.0.0.0:8766/sse"
echo "  API Docs      →  http://0.0.0.0:8765/docs"
echo "═══════════════════════════════════════════"
echo ""

# Start MCP server (background)
MCP_HOST=0.0.0.0 MCP_PORT=8766 python3 -m server.mcp_server &
MCP_PID=$!
echo "[+] MCP server started (PID: $MCP_PID)"

# Start FastAPI (background)
python3 -m uvicorn server.api:app --host 0.0.0.0 --port 8765 &
API_PID=$!
echo "[+] FastAPI started (PID: $API_PID)"

echo ""
echo "[→] Both servers running. Press Ctrl+C to stop."
echo ""

trap "kill $MCP_PID $API_PID 2>/dev/null; echo ''; echo '[→] Servers stopped.'" EXIT INT TERM
wait
