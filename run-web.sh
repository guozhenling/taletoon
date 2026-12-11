#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PYTHON="$ROOT_DIR/.venv/bin/python"
ENV_FILE="$ROOT_DIR/.env"
PORT="${PORT:-8000}"
APP_URL="${APP_URL:-http://127.0.0.1:${PORT}/}"

if [[ ! -x "$VENV_PYTHON" ]]; then
  echo "Missing virtualenv python at $VENV_PYTHON" >&2
  echo "Create it first: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi

mkdir -p "$ROOT_DIR/work" "$ROOT_DIR/outputs"

if [[ ! -f "$ENV_FILE" ]]; then
  cp "$ROOT_DIR/.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE from .env.example. Add provider API keys to enable generation."
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "Warning: ffmpeg not found on PATH; video composition steps will fail." >&2
fi

cd "$ROOT_DIR"
if [[ "${1:-}" == "--reset-db" ]]; then
  "$VENV_PYTHON" -m taletoon.db.reset --yes
  shift
fi
echo "Starting TaleToon at $APP_URL"
echo "API docs: ${APP_URL}docs"

if command -v open >/dev/null 2>&1; then
  (
    sleep 2
    open "$APP_URL" >/dev/null 2>&1 || true
  ) &
fi

exec "$VENV_PYTHON" -m uvicorn taletoon.api.main:app --port "$PORT" --reload --reload-dir src
