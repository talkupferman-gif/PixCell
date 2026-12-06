#!/usr/bin/env bash
set -euo pipefail
umask 007
release=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
project=$(cd "$release/../.." && pwd -P)
state=$(cd "${PILOT_STATE:-$project/runtimes/live}" && pwd -P)
test -f "$state/config.yaml"
exec 9>"$state/service.lock"
flock -x 9
if [[ -s "$state/service.job" ]]; then
    previous=$(<"$state/service.job")
    if [[ $previous =~ ^[0-9]+$ ]] && [[ -n $(squeue --noheader --jobs "$previous" --format '%i' 2>/dev/null) ]]; then
        printf 'Pilot already scheduled as job %s\n' "$previous"
        squeue --jobs "$previous" --format '%i %T %N %R'
        exit 0
    fi
fi
if [[ "$state" == "$project/runtimes/live" && -f "$state/release-control.py" ]]; then
    if [[ -s "$state/service.next" ]]; then
        next=$(<"$state/service.next")
        if [[ $next =~ ^[0-9]+$ ]] && [[ -n $(squeue --noheader --jobs "$next" --format '%i' 2>/dev/null) ]]; then
            printf '%s\n' "$next" > "$state/service.job"
            exit 0
        fi
    fi
    flags=()
    clients=$(find "$state/clients" -maxdepth 1 -type f -mmin "-${PIXCELL_GRACE_MINUTES:-30}" ! -name "${PIXCELL_CLIENT_ID:-}" -print -quit 2>/dev/null || true)
    [[ -n "$clients" ]] || flags+=(--allow-pending)
    release=$(python3 "$state/release-control.py" "$project" activate "${flags[@]}")
fi
job=$(sbatch --parsable --partition=elscn.q --nodes=1 --ntasks=1 --cpus-per-task=2 \
    --mem=4G --time="${1:-08:00:00}" --job-name="astroseg-pilot${PILOT_STATE:+-staging}" \
    --chdir="$release/platform" --output="$state/service-%j.log" \
    "$release/platform/scripts/serve_pilot.sh" "$release" "$state")
job=${job%%;*}
printf '%s\n' "$job" > "$state/service.job"
printf 'Pilot scheduled as job %s\n' "$job"
