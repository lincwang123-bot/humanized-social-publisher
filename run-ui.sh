#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -n "${PUBLISHER_PYTHON:-}" ]]; then
  PYTHON_BIN="${PUBLISHER_PYTHON}"
elif [[ -x "${PROJECT_ROOT}/.venv/bin/python" ]]; then
  PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3)"
fi

export PYTHONUNBUFFERED=1
cd "${PROJECT_ROOT}"
exec "${PYTHON_BIN}" -m src.server
