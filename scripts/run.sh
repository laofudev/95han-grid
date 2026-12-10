#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ ! -d .venv ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
fi
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
# shellcheck disable=SC1091
set -a
[[ -f .env ]] && source .env
set +a
PORT="${PORT:-8765}"
echo "启动 ETF 网格研究看板 → http://127.0.0.1:${PORT}"
exec .venv/bin/python -m uvicorn backend.app.main:app --host 0.0.0.0 --port "$PORT"
