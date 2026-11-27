#!/usr/bin/env bash
# REWIND: one command to install everything and open the app.
#
#   ./start.sh                 install what is missing, start REWIND, open the browser
#   PORT=9000 ./start.sh       use another port
#   SKIP_OLLAMA=1 ./start.sh   do not start or check Ollama
#   NO_OPEN=1 ./start.sh       do not open the browser
#
# It stops any REWIND server already running, creates the Python environment if
# needed, installs dependencies, rebuilds the web app when Node is available,
# makes sure Ollama is serving qwen3:8b, and serves everything (API + web app)
# from ONE address. Press Ctrl+C to stop.

set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"
PORT="${PORT:-8000}"
URL="http://127.0.0.1:${PORT}"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"

say()  { printf '\033[1;34m▸\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m✓\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m✗\033[0m %s\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------------------
# 1. Stop anything from a previous run
# --------------------------------------------------------------------------
say "Stopping previous REWIND servers"
pkill -f "agent-bench dashboard" 2>/dev/null || true
pkill -f "agent_bench.cli dashboard" 2>/dev/null || true
if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -ti "tcp:${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
  if [ -n "$pids" ]; then
    warn "port ${PORT} was busy; stopping process(es) $pids"
    kill $pids 2>/dev/null || true
    sleep 1
  fi
fi

# --------------------------------------------------------------------------
# 2. Python environment
# --------------------------------------------------------------------------
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && \
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PYTHON_BIN="$(command -v "$candidate")"; break
  fi
done
[ -n "$PYTHON_BIN" ] || die "Python 3.11+ is required (install it from python.org or Homebrew)."

# iCloud Drive hides files inside dot-folders, which breaks editable installs, so
# the environment lives in venv.nosync and .venv is a link to it (see README).
if [ ! -x "$ROOT/.venv/bin/python" ]; then
  say "Creating the Python environment"
  "$PYTHON_BIN" -m venv "$ROOT/venv.nosync"
  ln -sfn venv.nosync "$ROOT/.venv"
fi
PY="$ROOT/.venv/bin/python"

say "Installing Python dependencies"
EXTRAS="dev"
grep -q '^market' pyproject.toml 2>/dev/null && EXTRAS="dev,market"
"$PY" -m pip install --quiet --upgrade pip >/dev/null
"$PY" -m pip install --quiet -e ".[${EXTRAS}]" || die "pip install failed (see the output above)."
ok "Python ready ($("$PY" --version))"

# --------------------------------------------------------------------------
# 3. Web app (a built copy ships with the repo; rebuild when Node is present)
# --------------------------------------------------------------------------
if command -v npm >/dev/null 2>&1; then
  say "Building the web app"
  (
    cd web
    if [ ! -d node_modules ] || [ package-lock.json -nt node_modules ]; then
      npm ci --no-audit --no-fund --silent
    fi
    npm run build --silent >"$LOG_DIR/web-build.log" 2>&1
  ) && ok "Web app built" || warn "Web build failed (see logs/web-build.log); using the bundled copy"
else
  warn "Node.js not found: using the pre-built web app shipped with the repo"
fi

# --------------------------------------------------------------------------
# 4. Secrets and model providers
# --------------------------------------------------------------------------
[ -f .env ] || { cp .env.example .env; ok "Created .env (paste GEMINI_API_KEY there to use Gemini)"; }
ALLOW_CLOUD=""
if grep -Eq '^GEMINI_API_KEY=.+' .env; then
  ALLOW_CLOUD="--allow-cloud"
  ok "Gemini key found: Gemini missions enabled"
fi

if [ -z "${SKIP_OLLAMA:-}" ]; then
  if command -v ollama >/dev/null 2>&1; then
    if ! curl -fsS "http://localhost:11434/api/tags" >/dev/null 2>&1; then
      say "Starting Ollama"
      nohup ollama serve >"$LOG_DIR/ollama.log" 2>&1 &
      for _ in $(seq 1 20); do
        curl -fsS "http://localhost:11434/api/tags" >/dev/null 2>&1 && break
        sleep 0.5
      done
    fi
    if curl -fsS "http://localhost:11434/api/tags" | grep -q '"qwen3:8b"'; then
      ok "Ollama ready with qwen3:8b"
    else
      say "Downloading qwen3:8b for local missions (one-off, about 5 GB)"
      ollama pull qwen3:8b || warn "Could not pull qwen3:8b; local missions will be unavailable"
    fi
  else
    warn "Ollama not installed: local-model missions are off (mock and Gemini still work). Get it at https://ollama.com"
  fi
fi

# --------------------------------------------------------------------------
# 5. Run REWIND (API + web app on one address)
# --------------------------------------------------------------------------
say "Starting REWIND"
"$ROOT/.venv/bin/agent-bench" dashboard --host 127.0.0.1 --port "$PORT" \
  --db "$LOG_DIR/telemetry_metrics.db" $ALLOW_CLOUD >"$LOG_DIR/rewind.log" 2>&1 &
SERVER_PID=$!
trap 'echo; say "Stopping REWIND"; kill $SERVER_PID 2>/dev/null || true; exit 0' INT TERM

for _ in $(seq 1 60); do
  curl -fsS "$URL/api/health" >/dev/null 2>&1 && break
  kill -0 $SERVER_PID 2>/dev/null || die "REWIND failed to start; see logs/rewind.log"
  sleep 0.5
done
curl -fsS "$URL/api/health" >/dev/null 2>&1 || die "REWIND did not answer; see logs/rewind.log"

echo
printf '\033[1;32m  REWIND is running:  %s\033[0m\n' "$URL"
echo   "  (logs: logs/rewind.log · stop with Ctrl+C)"
echo
[ -n "${NO_OPEN:-}" ] || { command -v open >/dev/null && open "$URL" || command -v xdg-open >/dev/null && xdg-open "$URL" >/dev/null 2>&1 || true; }
wait $SERVER_PID
