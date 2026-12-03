#!/usr/bin/env bash
set -euo pipefail
umask 007
export ANNOTATOR_CONFIG="$2/config.yaml"
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
host=127.0.0.1
if [[ -s "$2/bind-host" ]]; then
    host=$(<"$2/bind-host")
fi
port=18780
if [[ -s "$2/port" ]]; then
    port=$(<"$2/port")
fi
exec "$1/venv/bin/python" -m uvicorn annotator_platform.app:app \
    --host "$host" --port "$port" --workers 1 --no-access-log --no-proxy-headers
