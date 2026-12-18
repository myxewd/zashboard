#!/bin/sh
set -eu

CONFIG="${ZASHD_CONFIG:-/app/config.yaml}"

if [ "${ZASHD_RUN_MIGRATIONS:-1}" != "0" ]; then
  python -m zashd.migrate --config "$CONFIG"
fi

exec python -m zashd --config "$CONFIG"
