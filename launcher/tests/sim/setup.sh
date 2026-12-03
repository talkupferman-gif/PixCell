#!/bin/bash
# Builds a fake cluster under /tmp/pixsim for exercising the launcher.
set -e
SIM=/tmp/pixsim
pkill -f "http.server 18790" 2>/dev/null || true
rm -rf "$SIM"
mkdir -p "$SIM/bin" "$SIM/jobs" "$SIM/www/api"
echo '{"ok": true}' > "$SIM/www/api/health"

cat > "$SIM/bin/squeue" <<'EOF'
#!/bin/bash
fmt=""
while [ $# -gt 0 ]; do case "$1" in -j) id=$2; shift;; -o) fmt=$2; shift;; esac; shift; done
f=/tmp/pixsim/jobs/$id
if [ ! -f "$f" ]; then echo "slurm_load_jobs error: Invalid job id specified" >&2; exit 1; fi
if [ "$fmt" = "%T" ]; then cut -d'|' -f1 "$f"; else cat "$f"; fi
EOF
cat > "$SIM/bin/sbatch" <<'EOF'
#!/bin/bash
dep=""
for a in "$@"; do case "$a" in --dependency=*) dep=${a#--dependency=};; esac; done
n=$(( $(cat /tmp/pixsim/counter 2>/dev/null || echo 100) + 1 )); echo $n > /tmp/pixsim/counter
if [ -n "$dep" ]; then echo "PENDING|(Dependency)|1-00:00:00" > /tmp/pixsim/jobs/$n
else echo "RUNNING|simnode|8:00:00" > /tmp/pixsim/jobs/$n; fi
echo "$*" > /tmp/pixsim/jobs/$n.args
echo $n
EOF
cat > "$SIM/bin/sinfo" <<'EOF'
#!/bin/bash
echo "1-00:00:00"
EOF
cat > "$SIM/bin/scancel" <<'EOF'
#!/bin/bash
rm -f /tmp/pixsim/jobs/$1
EOF
chmod +x "$SIM"/bin/*

REL="$SIM/proj/.releases/r1"
mkdir -p "$REL/platform/scripts" "$REL/venv/bin" "$SIM/proj/.pilot"
tr -d '\r' < "/mnt/c/Users/segev/GitHub Projects/PixCell/platform/scripts/start_pilot.sh" > "$REL/platform/scripts/start_pilot.sh"
echo '#!/bin/bash' > "$REL/platform/scripts/serve_pilot.sh"
cat > "$REL/platform/scripts/issue_pilot_login.py" <<'EOF'
print("starting db...")
print("A" * 43)
EOF
ln -s /usr/bin/python3 "$REL/venv/bin/python"
chmod +x "$REL"/platform/scripts/*.sh
ln -s "$REL" "$SIM/proj/current"
touch "$SIM/proj/.pilot/config.yaml"
echo 18790 > "$SIM/proj/.pilot/port"

# the fake "node" server
(cd "$SIM/www" && nohup python3 -m http.server 18790 --bind 127.0.0.1 >/dev/null 2>&1 &)
sleep 1
echo setup done
