#!/usr/bin/env bash
# Start agent0 backend (:8000) and the Vite dev server (:5173) together.
# Ctrl-C stops both. Loads .env if present; override ports with
# AGENT0_PORT (backend) or VITE_PORT (frontend).
set -euo pipefail
cd "$(dirname "$0")"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

API_PORT="${AGENT0_PORT:-8000}"
WEB_PORT="${VITE_PORT:-5173}"

if [ ! -x .venv/bin/python ]; then
  echo "error: .venv/bin/python not found. Create it first:" >&2
  echo "  python3 -m venv .venv && .venv/bin/pip install -e .[dev]" >&2
  exit 1
fi

if [ ! -x web/node_modules/.bin/vite ]; then
  echo "web dependencies missing, running npm install..."
  (cd web && npm install)
fi

pids=()
cleanup() {
  local status=$?
  for p in "${pids[@]:-}"; do
    [ -n "$p" ] || continue
    kill -- "-$p" 2>/dev/null || kill "$p" 2>/dev/null || true
  done
  exit "$status"
}
trap cleanup EXIT INT TERM

echo "starting backend on http://127.0.0.1:$API_PORT ..."
if [ -x .venv/bin/agent0 ]; then
  setsid .venv/bin/agent0 serve --port "$API_PORT" &
else
  setsid env PYTHONPATH=src .venv/bin/python -m agent0.cli serve --port "$API_PORT" &
fi
pids+=($!)

echo "starting frontend on http://127.0.0.1:$WEB_PORT ..."
(cd web && exec setsid npm run dev -- --host 127.0.0.1 --port "$WEB_PORT") &
pids+=($!)

echo
echo "  UI:      http://127.0.0.1:$WEB_PORT"
echo "  API:     http://127.0.0.1:$API_PORT/healthz"
echo "  Ctrl-C stops both."
echo

# Exit when either process exits; the trap cleans up the other one.
wait -n 2>/dev/null || wait
