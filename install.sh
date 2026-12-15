#!/usr/bin/env sh
# One-step setup: a private Python environment, the service, the mod, and RCON.
set -eu
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)' 2>/dev/null; then
  echo "Python 3.11 or newer is needed (set PYTHON=/path/to/python to choose one)." >&2
  exit 1
fi

[ -x .venv/bin/python ] || "$PY" -m venv .venv
echo "Installing the companion service. This can take a minute..."
.venv/bin/python -m pip install --quiet --disable-pip-version-check -e ".[claude]"
.venv/bin/python -m factorio_companion setup "$@"
