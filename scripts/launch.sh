#!/usr/bin/env bash
# Start Ollama (if needed), the Jarvis FastAPI backend, and the Electron HUD.
# Ctrl-C tears everything down cleanly.

set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VENV_PY="$ROOT/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "xx Project venv missing. Run scripts/setup.sh first." >&2
  exit 1
fi

HOST="${JARVIS_HOST:-127.0.0.1}"
PORT="${JARVIS_PORT:-8000}"
OLLAMA_LOG="$HOME/Library/Logs/ollama-jarvis.log"
mkdir -p "$(dirname "$OLLAMA_LOG")"

# Source the model recommendation written by setup.sh so the backend uses
# exactly the tier the installer pulled. Per-shell `JARVIS_*` env vars
# still override these because we use `:-`.
APP_SUPPORT_ENV="$HOME/Library/Application Support/Jarvis/.env"
if [[ -f "$APP_SUPPORT_ENV" ]]; then
  # shellcheck disable=SC1090
  set -a; . "$APP_SUPPORT_ENV"; set +a
fi

# Keep Ollama focused on a single warm model for low-latency first token,
# especially on constrained Macs (e.g. M1 8 GB).
export OLLAMA_KEEP_ALIVE="${OLLAMA_KEEP_ALIVE:--1}"
export OLLAMA_FLASH_ATTENTION="${OLLAMA_FLASH_ATTENTION:-1}"
export OLLAMA_NUM_GPU="${OLLAMA_NUM_GPU:-999}"
export OLLAMA_MAX_LOADED_MODELS="${OLLAMA_MAX_LOADED_MODELS:-1}"
export OLLAMA_NUM_PARALLEL="${OLLAMA_NUM_PARALLEL:-1}"

# ---- Ensure Ollama is reachable ---------------------------------------------
if ! curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  echo "==> Starting Ollama daemon"
  if command -v brew >/dev/null 2>&1; then
    brew services start ollama >/dev/null 2>&1 || true
  fi
  for _ in $(seq 1 10); do
    curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
    sleep 0.5
  done
  if ! curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    nohup ollama serve >>"$OLLAMA_LOG" 2>&1 &
    OLLAMA_PID=$!
    for _ in $(seq 1 30); do
      curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
      sleep 0.5
    done
  fi
fi

if ! curl -fs http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  echo "xx Ollama is not responding on :11434 (see $OLLAMA_LOG)." >&2
  exit 1
fi
echo "==> Ollama online"

# ---- Backend ----------------------------------------------------------------
echo "==> Starting backend on http://$HOST:$PORT"
"$VENV_PY" -m uvicorn backend.main:app --host "$HOST" --port "$PORT" --log-level info &
BACKEND_PID=$!

cleanup() {
  echo "==> Shutting down"
  kill "$BACKEND_PID" 2>/dev/null || true
  if [[ -n "${OLLAMA_PID:-}" ]]; then
    kill "$OLLAMA_PID" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# Wait for backend to come up.
for _ in $(seq 1 60); do
  curl -fs "http://$HOST:$PORT/healthz" >/dev/null 2>&1 && break
  sleep 0.25
done

# ---- Frontend ---------------------------------------------------------------
echo "==> Starting frontend"
( cd frontend && JARVIS_BACKEND_HOST="$HOST" JARVIS_BACKEND_PORT="$PORT" npm run dev )
