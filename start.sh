#!/usr/bin/env bash
# REWIND — Simple one-command launcher: starts the server and opens the app.
#
#   ./start.sh               start REWIND on http://127.0.0.1:8000 and open browser
#   PORT=9000 ./start.sh     use a custom port
#   NO_OPEN=1 ./start.sh     start server without opening a browser window

set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"
PORT="${PORT:-8000}"
URL="http://127.0.0.1:${PORT}"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"

# 1. Free the port if a previous REWIND server is still running
if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -ti "tcp:${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
  if [ -n "$pids" ]; then
    kill $pids 2>/dev/null || true
    sleep 1
  fi
fi

# 2. Locate Python environment (create only if missing)
if [ -x "$ROOT/venv.nosync/bin/python" ]; then
  PY="$ROOT/venv.nosync/bin/python"
elif [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  echo "▸ Creating Python virtual environment..."
  python3 -m venv "$ROOT/venv.nosync"
  ln -sfn venv.nosync "$ROOT/.venv"
  PY="$ROOT/venv.nosync/bin/python"
  "$PY" -m pip install --quiet -e ".[dev,market]"
fi

# 3. Rebuild frontend only if bundle is missing or web/src changed
STATIC_INDEX="$ROOT/src/agent_bench/dashboard/static/app/index.html"
if command -v npm >/dev/null 2>&1; then
  if [ ! -f "$STATIC_INDEX" ] || [ -n "$(find "$ROOT/web/src" -newer "$STATIC_INDEX" 2>/dev/null | head -n 1)" ]; then
    echo "▸ Building frontend bundle..."
    (cd "$ROOT/web" && npm run build --silent)
  fi
fi

# 4. Enable enterprise Gemini cloud key automatically when configured in .env
[ -f "$ROOT/.env" ] || cp "$ROOT/.env.example" "$ROOT/.env" 2>/dev/null || true
ALLOW_CLOUD=""
if [ -f "$ROOT/.env" ] && grep -Eq '^GEMINI_API_KEY=.+' "$ROOT/.env"; then
  ALLOW_CLOUD="--allow-cloud"
fi

# 5. Start REWIND server & open the application in the browser
echo "▸ Starting REWIND on ${URL} ..."
"$PY" -m agent_bench.cli dashboard \
  --host 127.0.0.1 \
  --port "$PORT" \
  --db "$LOG_DIR/telemetry_metrics.db" \
  $ALLOW_CLOUD >"$LOG_DIR/rewind.log" 2>&1 &
SERVER_PID=$!
trap 'echo; echo "▸ Stopping REWIND..."; kill $SERVER_PID 2>/dev/null || true; exit 0' INT TERM

for _ in $(seq 1 40); do
  curl -fsS "$URL/api/health" >/dev/null 2>&1 && break
  sleep 0.25
done

if ! curl -fsS "$URL/api/health" >/dev/null 2>&1; then
  echo "✗ REWIND failed to start. Check logs/rewind.log:" >&2
  tail -n 25 "$LOG_DIR/rewind.log" >&2 || true
  exit 1
fi

printf '\n\033[1;32m✓ REWIND is running at %s\033[0m\n' "$URL"
echo "  (Press Ctrl+C to stop)"

if [ -z "${NO_OPEN:-}" ]; then
  if command -v open >/dev/null 2>&1; then
    open "$URL"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
fi

wait $SERVER_PID

