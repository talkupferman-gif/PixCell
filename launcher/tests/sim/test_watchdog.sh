#!/bin/bash
# Exercises platform/scripts/serve_pilot.sh against the fake cluster from setup.sh.
# Run inside WSL after setup:  tr -d '\r' < test_watchdog.sh | bash
set -u
SIM=/tmp/pixsim
export PATH="$SIM/bin:$PATH"
REL="$SIM/proj/.releases/r1"
T=$SIM/wd; rm -rf "$T"; mkdir -p "$T/clients"
touch "$T/config.yaml"
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   - $1"; else echo "FAIL - $1 (expected '$3', got '$2')"; fail=1; fi; }
alive() { kill -0 "$1" 2>/dev/null && echo yes || echo no; }
export PIXCELL_WATCHDOG_SECONDS=1

# 1. a stop request for this job id stops the server and exits 0
SLURM_JOB_ID=900 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" > "$T/out1.log" 2>&1 &
pid=$!; sleep 2
check "server starts" "$(alive $pid)" yes
echo 900 > "$T/stop-requested"; sleep 4
check "stop request for own id ends the job" "$(alive $pid)" no
wait $pid; check "exit status is 0" "$?" 0
check "stop file is kept for other launchers" "$(test -e "$T/stop-requested" && echo yes || echo no)" yes

# 2. a stop request for a different job id is ignored
rm -f "$T/stop-requested"
SLURM_JOB_ID=901 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" > "$T/out2.log" 2>&1 &
pid=$!; sleep 2
echo 900 > "$T/stop-requested"; sleep 3
check "stale stop request for another job is ignored" "$(alive $pid)" yes
kill -TERM $pid; sleep 2
check "SIGTERM (scancel) still stops it" "$(alive $pid)" no
rm -f "$T/stop-requested"

# 3. successor with no fresh lease ends at once without a server
SLURM_JOB_ID=902 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" successor > "$T/out3.log" 2>&1
check "successor without leases exits 0" "$?" 0
check "successor without leases says so" "$(grep -c 'No launcher has the app open' "$T/out3.log")" 1

# 4. successor with a fresh lease runs
touch "$T/clients/someone"
SLURM_JOB_ID=903 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" successor > "$T/out4.log" 2>&1 &
pid=$!; sleep 2
check "successor with a fresh lease serves" "$(alive $pid)" yes
kill -TERM $pid; sleep 2

# 5. an expired lease does not count
touch -d '2 hours ago' "$T/clients/someone"
SLURM_JOB_ID=904 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" successor > "$T/out5.log" 2>&1
check "successor with only an expired lease exits" "$(grep -c 'No launcher has the app open' "$T/out5.log")" 1

# 6. successor stands down when another job is already serving
touch "$T/clients/someone"
echo "RUNNING|simnode|8:00:00" > "$SIM/jobs/555"; echo 555 > "$T/service.job"
SLURM_JOB_ID=905 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" successor > "$T/out6.log" 2>&1
check "successor stands down if another job is serving" "$(grep -c 'already serving' "$T/out6.log")" 1
rm -f "$SIM/jobs/555"

# 7. a normal (non-successor) start ignores leases, so the manual workflow still works
rm -f "$T/clients/someone" "$T/service.job"
SLURM_JOB_ID=906 bash "$REL/platform/scripts/serve_pilot.sh" "$REL" "$T" > "$T/out7.log" 2>&1 &
pid=$!; sleep 2
check "normal start does not need leases" "$(alive $pid)" yes
kill -TERM $pid; sleep 2

[ $fail -eq 0 ] && echo "WATCHDOG TESTS PASSED" || { echo "WATCHDOG TESTS FAILED"; exit 1; }
