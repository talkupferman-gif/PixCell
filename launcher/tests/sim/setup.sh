#!/bin/bash
# Builds a fake cluster under /tmp/pixsim for exercising the launcher.
# Run inside WSL:  tr -d '\r' < setup.sh > /tmp/pixsim-setup.sh && bash /tmp/pixsim-setup.sh
set -e
SIM=/tmp/pixsim
REPO="${REPO:-/mnt/c/Users/segev/GitHub Projects/PixCell}"
pkill -f "http.server 18790" 2>/dev/null || true
rm -rf "$SIM"
mkdir -p "$SIM/bin" "$SIM/jobs" "$SIM/www/api"
echo '{"ok": true}' > "$SIM/www/api/health"

cat > "$SIM/bin/squeue" <<'EOF'
#!/bin/bash
fmt=""
while [ $# -gt 0 ]; do case "$1" in -j|--jobs) id=$2; shift;; -o|--format) fmt=$2; shift;; esac; shift; done
f=/tmp/pixsim/jobs/$id
if [ ! -f "$f" ]; then echo "slurm_load_jobs error: Invalid job id specified" >&2; exit 1; fi
if [ "$fmt" = "%T" ]; then cut -d'|' -f1 "$f"; elif [ "$fmt" = "%i" ]; then echo "$id"; else cat "$f"; fi
EOF
cat > "$SIM/bin/sbatch" <<'EOF'
#!/bin/bash
dep=""; script=""
for a in "$@"; do
  case "$a" in
    --dependency=*) dep=${a#--dependency=};;
    */serve_pilot.sh) script=$a;;
  esac
done
n=$(( $(cat /tmp/pixsim/counter 2>/dev/null || echo 100) + 1 )); echo $n > /tmp/pixsim/counter
if [ -n "$dep" ]; then echo "PENDING|(Dependency)|1-00:00:00" > /tmp/pixsim/jobs/$n
else echo "RUNNING|simnode|8:00:00" > /tmp/pixsim/jobs/$n; fi
echo "$*" > /tmp/pixsim/jobs/$n.args
echo "$script" > /tmp/pixsim/jobs/$n.cmd
echo $n
EOF
cat > "$SIM/bin/scontrol" <<'EOF'
#!/bin/bash
# scontrol show job -o ID
id=${@: -1}
[ -f /tmp/pixsim/jobs/$id.cmd ] || exit 1
echo "JobId=$id JobName=astroseg-pilot Command=$(cat /tmp/pixsim/jobs/$id.cmd) WorkDir=/tmp"
EOF
cat > "$SIM/bin/sinfo" <<'EOF'
#!/bin/bash
echo "1-00:00:00"
EOF
cat > "$SIM/bin/scancel" <<'EOF'
#!/bin/bash
# Touch /tmp/pixsim/not_owner to behave like a job that belongs to another user.
if [ -e /tmp/pixsim/not_owner ]; then echo "scancel: error: Access/permission denied" >&2; exit 1; fi
rm -f /tmp/pixsim/jobs/$1
EOF
chmod +x "$SIM"/bin/*

make_release() {
  local REL="$SIM/proj/versions/$1"
  mkdir -p "$REL/platform/scripts" "$REL/venv/bin"
  tr -d '\r' < "$REPO/platform/scripts/start_pilot.sh" > "$REL/platform/scripts/start_pilot.sh"
  tr -d '\r' < "$REPO/platform/scripts/serve_pilot.sh" > "$REL/platform/scripts/serve_pilot.sh"
  cat > "$REL/platform/scripts/issue_pilot_login.py" <<'EOF'
print("starting db...")
print("A" * 43)
EOF
  # fake interpreter: "-m uvicorn" just sleeps, everything else runs python3
  cat > "$REL/venv/bin/python" <<'EOF'
#!/bin/bash
if [ "${1:-}" = "-m" ] && [ "${2:-}" = "uvicorn" ]; then exec sleep 3600; fi
exec python3 "$@"
EOF
  chmod +x "$REL"/platform/scripts/*.sh "$REL/venv/bin/python"
}
make_release r1
make_release r2
ln -s "$SIM/proj/versions/r1" "$SIM/proj/current"
mkdir -p "$SIM/proj/runtimes/live"
touch "$SIM/proj/runtimes/live/config.yaml"
echo 18790 > "$SIM/proj/runtimes/live/port"

# the fake "node" server
(cd "$SIM/www" && nohup python3 -m http.server 18790 --bind 127.0.0.1 >/dev/null 2>&1 &)
sleep 1
echo setup done
