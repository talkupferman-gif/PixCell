#!/usr/bin/env bash
# Usage: serve_pilot.sh RELEASE STATE [successor]
#
# Runs the app server on this compute node and stops it when a launcher asks:
# the launcher writes this job's id into STATE/stop-requested when the last
# person closes the app. Works for any cluster user, unlike scancel.
# A "successor" job (queued to replace a node at its time limit) exits at once
# when no launcher has the app open, so it never starts an idle node.
set -euo pipefail
umask 007
export PIXCELL_RELEASE_ROOT="$1"
export ANNOTATOR_CONFIG="$2/config.yaml"
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
state="$2"
mode="${3:-}"
grace_minutes="${PIXCELL_GRACE_MINUTES:-30}"
poll_seconds="${PIXCELL_WATCHDOG_SECONDS:-10}"

if [[ $mode == successor ]]; then
    fresh=$(find "$state/clients" -maxdepth 1 -type f -mmin "-$grace_minutes" 2>/dev/null | head -n 1 || true)
    if [[ -z $fresh ]]; then
        echo "No launcher has the app open; this successor job ends without starting a server."
        exit 0
    fi
    # Never run two servers on one database: stand down if another job is serving.
    other=$(tr -dc '0-9' < "$state/service.job" 2>/dev/null || true)
    if [[ -n $other && $other != "${SLURM_JOB_ID:-}" ]]; then
        other_state=$(squeue -h -j "$other" -o '%T' 2>/dev/null | head -n 1 || true)
        if [[ $other_state == RUNNING ]]; then
            echo "Job $other is already serving; this successor job ends."
            exit 0
        fi
    fi
fi

host=127.0.0.1
if [[ -s "$state/bind-host" ]]; then
    host=$(<"$state/bind-host")
fi
port=18780
if [[ -s "$state/port" ]]; then
    port=$(<"$state/port")
fi

"$1/venv/bin/python" -m uvicorn annotator_platform.app:app \
    --host "$host" --port "$port" --workers 1 --no-access-log --no-proxy-headers &
server=$!

stopped_by_request=0
stop_server() { kill -TERM "$server" 2>/dev/null || true; }
trap stop_server TERM INT

project=$(cd "$1/../.." && pwd -P)
controller="$state/release-control.py"
if [[ "$state" == "$project/runtimes/live" && -f "$controller" ]]; then
    ready=0
    for ((attempt=0; attempt<60; attempt++)); do
        if curl -fsS --max-time 2 "http://127.0.0.1:$port/api/health" | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("release") != sys.argv[1])' "$(basename "$1")" 2>/dev/null; then
            ready=1
            break
        fi
        kill -0 "$server" 2>/dev/null || break
        sleep 1
    done
    if (( ! ready )); then
        stop_server
        wait "$server" || true
        exit 1
    fi
    ( flock -x 9; python3 "$controller" "$project" healthy "$(basename "$1")" ) 9>"$state/service.lock"
fi

while kill -0 "$server" 2>/dev/null; do
    if [[ -n ${SLURM_JOB_ID:-} && -s "$state/stop-requested" ]]; then
        requested=$(tr -dc '0-9' < "$state/stop-requested" || true)
        if [[ $requested == "$SLURM_JOB_ID" ]]; then
            echo "Stop requested for job $SLURM_JOB_ID; stopping the server."
            stopped_by_request=1
            # Leave the file: until this job has ended it tells other launchers
            # that the node is going away. Launchers delete it once the job is gone.
            stop_server
            break
        fi
    fi
    sleep "$poll_seconds" &
    wait $! || true
done

status=0
wait "$server" || status=$?
if [[ $stopped_by_request == 1 ]]; then
    exit 0
fi
exit "$status"
