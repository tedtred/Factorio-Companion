#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Run ./install.sh first." >&2
  exit 1
fi
echo "Factorio Companion is running. Press Ctrl+C to stop it."
exec .venv/bin/python -m factorio_companion "$@"
