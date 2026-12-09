#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x .venv/bin/uvicorn ]]; then
  UV="$(command -v uv || true)"
  if [[ -z "$UV" && -x "$HOME/.local/bin/uv" ]]; then
    UV="$HOME/.local/bin/uv"
  fi
  if [[ -n "$UV" ]]; then
    "$UV" sync --frozen --no-dev
  else
    python3.12 -m venv .venv
    .venv/bin/python - <<'PYLIBS'
import subprocess
import sys
import tomllib

with open("pyproject.toml", "rb") as config:
    packages = tomllib.load(config)["project"]["dependencies"]
subprocess.run([sys.executable, "-m", "pip", "install", *packages], check=True)
PYLIBS
  fi
fi
if [[ ! -d frontend/node_modules ]]; then
  npm --prefix frontend ci
fi
if [[ ! -f frontend/dist/index.html ]] || [[ -n "$(find frontend/src frontend/package.json frontend/index.html -newer frontend/dist/index.html -print -quit 2>/dev/null)" ]]; then
  npm --prefix frontend run build
fi
exec .venv/bin/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port "${PAPER_DOC2X_PORT:-8765}"
