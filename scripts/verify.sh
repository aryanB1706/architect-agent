#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -d ".venv/bin" ]]; then
    export PATH="$REPO_ROOT/.venv/bin:$PATH"
fi

ruff check .
ruff format --check .
mypy app
pytest -m "not integration and not live"
