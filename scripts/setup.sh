#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

python_command="${PYTHON:-python3}"
"$python_command" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 or later is required.")
PY

venv_python="$repo_root/.venv/bin/python"
if [[ ! -x "$venv_python" ]]; then
  "$python_command" -m venv "$repo_root/.venv"
fi

"$venv_python" -m pip install -e ".[test]" >&2

config_args=(--python-executable "$venv_python")
if [[ -n "${NEOCSCP_APP_ROOT:-}" ]]; then
  config_args+=(--app-root "$NEOCSCP_APP_ROOT")
fi
"$venv_python" -m neocscp_mcp.client_config "${config_args[@]}"
