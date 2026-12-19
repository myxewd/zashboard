#!/bin/sh
# Ordinary (non-Docker) entrypoint for zashd: run migrations, then start the API server.
#
# Usage: ./entrypoint.sh [--config PATH] [--host HOST] [--port PORT]
# Config precedence: --config > ZASHD_CONFIG > ./config.yaml (relative to server/).
# Migrations run unless ZASHD_RUN_MIGRATIONS=0. All arguments are forwarded to zashd.
set -eu

SERVER_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SERVER_DIR"

# Pick the interpreter: explicit override, active virtualenv, server/.venv, then system Python.
if [ -n "${ZASHD_PYTHON:-}" ]; then
  PYTHON="$ZASHD_PYTHON"
elif [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
  PYTHON="$VIRTUAL_ENV/bin/python"
elif [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/Scripts/python.exe" ]; then
  PYTHON="$VIRTUAL_ENV/Scripts/python.exe"
elif [ -x "$SERVER_DIR/.venv/bin/python" ]; then
  PYTHON="$SERVER_DIR/.venv/bin/python"
elif [ -x "$SERVER_DIR/.venv/Scripts/python.exe" ]; then
  PYTHON="$SERVER_DIR/.venv/Scripts/python.exe"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "zashd: no Python interpreter found (set ZASHD_PYTHON or install Python 3.11+)" >&2
  exit 127
fi

CONFIG="${ZASHD_CONFIG:-config.yaml}"

# Keep migrations and the server on the same config when --config is passed on the CLI.
previous=
for arg in "$@"; do
  if [ "$previous" = "--config" ]; then
    CONFIG="$arg"
  fi
  case "$arg" in
    --config=*) CONFIG="${arg#--config=}" ;;
  esac
  previous="$arg"
done
if [ "$previous" = "--config" ]; then
  echo "zashd: --config requires a path" >&2
  exit 2
fi

if [ ! -f "$CONFIG" ]; then
  echo "zashd: config file not found: $CONFIG (copy config.example.yaml to config.yaml)" >&2
  exit 2
fi

# Run straight from the source tree; an editable install is not required.
PYTHONPATH="$SERVER_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
PYTHONUNBUFFERED="${PYTHONUNBUFFERED:-1}"
export PYTHONPATH PYTHONUNBUFFERED

if [ "${ZASHD_RUN_MIGRATIONS:-1}" != "0" ]; then
  "$PYTHON" -m zashd.migrate --config "$CONFIG"
fi

exec "$PYTHON" -m zashd --config "$CONFIG" "$@"
