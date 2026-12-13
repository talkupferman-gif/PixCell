"""PixCell one-click launcher.

Finds the running PixCell Slurm node (or requests a new one), opens an SSH
tunnel to it, signs in with a one-time grant and shows the app in a standalone
window. It stays connected until the user closes the app: it restarts the
tunnel after network drops or sleep, and queues a successor Slurm job so the
node can be replaced when its time limit ends.

Only the standard library is used. All cluster work is done with short
`ssh HOST bash -s` calls; the only long-lived SSH process is the local
`ssh -N -L` tunnel, which is always killed on exit.
"""

import argparse
import atexit
import ctypes
import json
import logging
import logging.handlers
import os
import queue
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.client import HTTPConnection, HTTPException
from ctypes import wintypes
from pathlib import Path

APP_NAME = "PixCell"
DEFAULT_PROJECT = "/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform"
LIVE_PORT = 18780
DEV_PORT = 18781

# Set by activate_paths() before load_config / logging for the chosen mode.
DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
CONFIG_PATH = DATA_DIR / "launcher.json"
LOG_PATH = DATA_DIR / "launcher.log"
TUNNEL_LOG_PATH = DATA_DIR / "tunnel.log"
PROFILE_DIR = DATA_DIR / "profile"
DISPLAY_NAME = APP_NAME

DEFAULT_CONFIG = {
    "ssh_host": "",
    "ssh_command": "ssh",
    "project_dir": DEFAULT_PROJECT,
    "port": LIVE_PORT,
    "open_path": "/",
    # "auto" requests the partition's longest time limit (capped by AUTO_TIME_CAP).
    "job_time": "auto",
    "keep_awake": True,
    "keep_successor": True,
    # A launcher counts as "app open" while its lease is newer than this.
    "grace_minutes": 30,
    "heartbeat_seconds": 120,
}


def is_dev_executable(argv0=None):
    """True when launched as PixCellDevLauncher.exe (or an explicit --dev CLI)."""
    stem = Path(argv0 if argv0 is not None else sys.argv[0]).stem.lower()
    return stem in {"pixcelldevlauncher", "pixcell-dev", "pixcelldev"}


def activate_paths(mode="live"):
    """Point AppData / logs / browser profile at live or Development."""
    global DATA_DIR, CONFIG_PATH, LOG_PATH, TUNNEL_LOG_PATH, PROFILE_DIR, DISPLAY_NAME
    if mode == "dev":
        DISPLAY_NAME = "PixCellDevLauncher"
        DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "PixCellDev"
        PROFILE_DIR = DATA_DIR / "dev-profile"
    else:
        DISPLAY_NAME = APP_NAME
        DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
        PROFILE_DIR = DATA_DIR / "profile"
    CONFIG_PATH = DATA_DIR / "launcher.json"
    LOG_PATH = DATA_DIR / "launcher.log"
    TUNNEL_LOG_PATH = DATA_DIR / "tunnel.log"


def apply_mode(config, mode="live"):
    """Attach release/state paths for live (current + data) or Development."""
    merged = dict(DEFAULT_CONFIG)
    merged.update(config)
    merged["mode"] = mode
    project = merged["project_dir"].rstrip("/")
    if mode == "dev":
        merged["port"] = DEV_PORT
        merged["release_root"] = f"{project}/development"
        merged["state_dir"] = f"{project}/development/staging/runtime"
        merged["annotator_config"] = f"{project}/development/staging/config.yaml"
    else:
        merged["port"] = int(merged.get("port") or LIVE_PORT)
        merged["release_root"] = f"{project}/current"
        merged["state_dir"] = f"{project}/data/runtime"
        merged["annotator_config"] = f"{project}/data/config.yaml"
    return merged


def seed_ssh_host_from_live(config):
    """Reuse the live launcher's SSH host when Development has none yet."""
    if config.get("ssh_host"):
        return config
    live = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME / "launcher.json"
    try:
        host = json.loads(live.read_text(encoding="utf-8-sig")).get("ssh_host", "")
    except (OSError, ValueError):
        return config
    if host:
        config = dict(config)
        config["ssh_host"] = host
    return config

SSH_COMMON = [
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=15",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
]
CREATE_NO_WINDOW = 0x08000000
AUTO_TIME_CAP = "3-00:00:00"
CPU_PARTITION = "elscn.q"
POLL_QUEUE_SECONDS = 10
MONITOR_SECONDS = 5
STOP_WAIT_SECONDS = 150
HEALTH_TIMEOUT_SECONDS = 300
WAKE_GAP_SECONDS = 30

log = logging.getLogger(APP_NAME)


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class Stop(Exception):
    """The user asked to quit."""


class Fatal(Exception):
    """Unrecoverable problem to show to the user."""


class RemoteError(Exception):
    """An ssh call failed (network, auth or remote script error)."""

    def __init__(self, message, returncode=None):
        super().__init__(message)
        self.returncode = returncode


# --------------------------------------------------------------------------
# Configuration and logging
# --------------------------------------------------------------------------

def setup_logging(verbose=False):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=512_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(handler)


def load_config():
    config = dict(DEFAULT_CONFIG)
    try:
        config.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        log.exception("Could not read %s; using defaults", CONFIG_PATH)
    return config


def save_config(config):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")


def log_tail(lines=12):
    try:
        text = LOG_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


# --------------------------------------------------------------------------
# Pure helpers (unit tested)
# --------------------------------------------------------------------------

def parse_slurm_duration(text):
    """Seconds from a Slurm duration such as 1-02:03:04, 7:59:12 or 59:12."""
    text = (text or "").strip()
    if not re.fullmatch(r"(?:\d+-)?\d+(?::\d+){0,2}", text):
        return None
    days = 0
    if "-" in text:
        day_text, text = text.split("-", 1)
        days = int(day_text)
    parts = [int(part) for part in text.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    hours, minutes, seconds = parts
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def format_duration(seconds):
    if seconds is None:
        return "unknown"
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    if hours >= 48:
        return f"{hours // 24}d {hours % 24}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


class JobInfo:
    def __init__(self, job_id, state, node, seconds_left):
        self.job_id = job_id
        self.state = state
        self.node = node
        self.seconds_left = seconds_left

    def __repr__(self):
        return f"JobInfo({self.job_id}, {self.state}, {self.node}, {self.seconds_left})"


class ClusterStatus:
    def __init__(self, port, job, successor, clients=None, release="", action=""):
        self.port = port
        self.job = job
        self.successor = successor
        self.clients = clients      # launchers with a fresh lease (including this one)
        self.release = release      # release folder name of the running job
        self.action = action        # result of the "open" script: join, submit or stopping


def _parse_job(job_id, info):
    if not job_id or not info:
        return None
    fields = (info.split("|") + ["", "", ""])[:3]
    state, node, left = (field.strip() for field in fields)
    node = node.split(",")[0].strip()
    if node.startswith("(") or node.lower() in {"none", "n/a"}:
        node = ""
    return JobInfo(job_id, state.upper(), node, parse_slurm_duration(left))


def parse_status(output, default_port=LIVE_PORT):
    """Parse the PIXCELL: lines printed by STATUS_SCRIPT."""
    port, job, successor = default_port, None, None
    clients, release, action = None, "", ""
    for line in output.splitlines():
        if not line.startswith("PIXCELL:"):
            continue
        kind, _, rest = line[len("PIXCELL:"):].partition("|")
        if kind == "PORT":
            if rest.strip().isdigit():
                port = int(rest.strip())
        elif kind == "CLIENTS":
            if rest.strip().isdigit():
                clients = int(rest.strip())
        elif kind == "RELEASE":
            release = rest.strip()
        elif kind == "ACTION":
            action = rest.strip()
        elif kind in {"JOB", "NEXT"}:
            job_id, _, info = rest.partition("|")
            parsed = _parse_job(job_id.strip(), info)
            if kind == "JOB":
                job = parsed
            else:
                successor = parsed
    return ClusterStatus(port, job, successor, clients, release, action)


def new_client_id():
    """Lease name for this launcher: safe characters only, unique per run."""
    user = re.sub(r"[^A-Za-z0-9._-]", "", os.environ.get("USERNAME", "user"))[:24] or "user"
    pc = re.sub(r"[^A-Za-z0-9._-]", "", socket.gethostname())[:24] or "pc"
    return f"{user}-{pc}-{os.urandom(4).hex()}"


def describe_people(clients):
    if not clients:
        return ""
    return "1 person connected" if clients == 1 else f"{clients} people connected"


def parse_grant(output):
    for line in reversed(output.splitlines()):
        line = line.strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", line):
            return line
    return None


def build_app_url(port, code, open_path):
    path = open_path if re.match(r"^/(?![\\/])", open_path or "") else "/"
    fragment = urllib.parse.urlencode({"ssh": code, "next": path})
    return f"http://127.0.0.1:{port}/login#{fragment}"


# --------------------------------------------------------------------------
# Remote scripts (run with `ssh HOST bash -s`)
# --------------------------------------------------------------------------

REMOTE_PRELUDE = r"""
set -u
umask 007
STATE="$STATE_DIR"
CLIENTS="$STATE/clients"
resolve_time() {
    if [ "$JOB_TIME" != "auto" ]; then printf '%s' "$JOB_TIME"; return; fi
    m=$(sinfo -h -p "$CPU_PARTITION" -o '%l' 2>/dev/null | head -n 1 | tr -d '[:space:]')
    case "$m" in
        ""|infinite|UNLIMITED|n/a) printf '%s' "$AUTO_TIME_CAP" ;;
        *) printf '%s' "$m" ;;
    esac
}
info() {
    local out rc
    out=$(squeue -h -j "$1" -o '%T|%N|%L' 2>&1); rc=$?
    if [ $rc -ne 0 ]; then
        case "$out" in
            *nvalid*job*) return 0 ;;
            *) printf 'ERR|squeue failed'; return 0 ;;
        esac
    fi
    printf '%s' "$out" | head -n 1
}
# Launchers with a lease touched in the last GRACE_MINUTES count as "app open".
fresh_all() {
    [ -d "$CLIENTS" ] || { echo 0; return; }
    find "$CLIENTS" -maxdepth 1 -type f -mmin "-$GRACE_MINUTES" 2>/dev/null | wc -l | tr -d ' '
}
fresh_others() {
    [ -d "$CLIENTS" ] || { echo 0; return; }
    find "$CLIENTS" -maxdepth 1 -type f -mmin "-$GRACE_MINUTES" ! -name "$CLIENT_ID" 2>/dev/null | wc -l | tr -d ' '
}
promote_next() { echo "$nxt" > "$STATE/service.job"; rm -f "$STATE/service.next"; }
# Sets PORT cur cur_info nxt nxt_info. Pass "locked" when the caller already
# holds service.lock (a second flock on the same file would deadlock).
load_state() {
    PORT="$DEFAULT_PORT"; [ -s "$STATE/port" ] && PORT=$(tr -dc '0-9' < "$STATE/port")
    cur=""; [ -s "$STATE/service.job" ] && cur=$(tr -dc '0-9' < "$STATE/service.job")
    cur_info=""; [ -n "$cur" ] && cur_info=$(info "$cur")
    nxt=""; [ -s "$STATE/service.next" ] && nxt=$(tr -dc '0-9' < "$STATE/service.next")
    nxt_info=""; [ -n "$nxt" ] && nxt_info=$(info "$nxt")
    case "$cur_info" in ERR*) return 0 ;; esac
    case "$nxt_info" in ERR*) return 0 ;; esac
    if [ -z "$cur_info" ] && [ -n "$nxt_info" ]; then
        if [ "${1:-}" = locked ]; then promote_next
        else ( flock -x 9; promote_next ) 9>"$STATE/service.lock"; fi
        cur=$nxt; cur_info=$nxt_info; nxt=""; nxt_info=""
    fi
    if [ -n "$nxt" ] && [ -z "$nxt_info" ]; then rm -f "$STATE/service.next"; nxt=""; fi
    if [ -s "$STATE/stop-requested" ]; then
        sid=$(tr -dc '0-9' < "$STATE/stop-requested")
        if [ -z "$cur_info" ] || [ "$sid" != "$cur" ]; then rm -f "$STATE/stop-requested"; fi
    fi
}
emit_state() {
    echo "PIXCELL:PORT|$PORT"
    echo "PIXCELL:JOB|$cur|$cur_info"
    echo "PIXCELL:NEXT|$nxt|$nxt_info"
    echo "PIXCELL:CLIENTS|$(fresh_all)"
    rel=""
    if [ -n "$cur_info" ]; then
        cmd=$(scontrol show job -o "$cur" 2>/dev/null | tr ' ' '\n' | sed -n 's/^Command=//p' | head -n 1)
        [ -n "$cmd" ] && rel=$(basename "${cmd%/platform/scripts/serve_pilot.sh}")
    fi
    echo "PIXCELL:RELEASE|$rel"
}
"""

STATUS_SCRIPT = r"""
[ -d "$STATE" ] || { echo "PIXCELL:ERR|pilot state folder not found: $STATE" >&2; exit 3; }
load_state
emit_state
"""

# Keeps this launcher's lease fresh and reports the cluster state.
HEARTBEAT_SCRIPT = r"""
[ -d "$STATE" ] || { echo "PIXCELL:ERR|pilot state folder not found: $STATE" >&2; exit 3; }
mkdir -p "$CLIENTS"; touch "$CLIENTS/$CLIENT_ID"
load_state
emit_state
"""

# Registers this launcher and decides, under service.lock, whether to join the
# running node, replace an idle one (cold start only) or submit a new one.
OPEN_SCRIPT = r"""
[ -d "$STATE" ] || { echo "PIXCELL:ERR|pilot state folder not found: $STATE" >&2; exit 3; }
exec 9>"$STATE/service.lock"
flock -w 30 -x 9 || { echo "PIXCELL:ERR|service.lock is busy" >&2; exit 5; }
mkdir -p "$CLIENTS"
find "$CLIENTS" -maxdepth 1 -type f -mmin +1440 -delete 2>/dev/null
touch "$CLIENTS/$CLIENT_ID"
load_state locked
others=$(fresh_others)
action=join
if [ -z "$cur_info" ]; then
    action=submit
else
    case "$cur_info" in
        ERR*) action=join ;;
        *)
            job_state=${cur_info%%|*}
            stopflag=""; [ -s "$STATE/stop-requested" ] && stopflag=$(tr -dc '0-9' < "$STATE/stop-requested")
            if [ "$job_state" = COMPLETING ] || [ "$stopflag" = "$cur" ]; then
                action=stopping
            elif [ "$COLD" = 1 ] && [ "$others" -eq 0 ]; then
                echo "$cur" > "$STATE/stop-requested"
                if [ -n "$nxt" ]; then scancel "$nxt" 2>/dev/null && rm -f "$STATE/service.next"; fi
                scancel "$cur" 2>/dev/null
                echo "PIXCELL:MSG|nobody has the app open; stopping node $cur"
                action=stopping
            fi
            ;;
    esac
fi
echo "PIXCELL:ACTION|$action"
flock -u 9; exec 9>&-
if [ "$action" = submit ]; then
    T=$(resolve_time)
    echo "PIXCELL:MSG|submitting node with time limit $T"
    PIXCELL_CLIENT_ID="$CLIENT_ID" PIXCELL_GRACE_MINUTES="$GRACE_MINUTES" \
      ANNOTATOR_CONFIG="$ANNOTATOR_CONFIG" PILOT_STATE="$STATE" \
      bash "$RELEASE_ROOT/platform/scripts/start_pilot.sh" "$T" 2>&1 | sed 's/^/PIXCELL:MSG|/'
    rc=${PIPESTATUS[0]}
    [ "$rc" -eq 0 ] || exit "$rc"
fi
load_state
emit_state
"""

# Removes this launcher's lease; when nobody else has the app open, asks the
# node to stop (stop-requested is read by the watchdog in serve_pilot.sh).
CLOSE_SCRIPT = r"""
[ -d "$STATE" ] || exit 0
exec 9>"$STATE/service.lock"
flock -w 30 -x 9 || { echo "PIXCELL:ERR|service.lock is busy" >&2; exit 5; }
rm -f "$CLIENTS/$CLIENT_ID"
load_state locked
others=$(fresh_others)
if [ "$others" -eq 0 ]; then
    case "$cur_info" in
        ""|ERR*) ;;
        *)
            echo "$cur" > "$STATE/stop-requested"
            scancel "$cur" 2>/dev/null
            echo "PIXCELL:MSG|nobody left; stopping node $cur"
            ;;
    esac
    if [ -n "$nxt" ]; then scancel "$nxt" 2>/dev/null && rm -f "$STATE/service.next"; fi
fi
echo "PIXCELL:CLOSED|$others"
"""

CANCEL_STOP_SCRIPT = r"""
[ -d "$STATE" ] || exit 0
exec 9>"$STATE/service.lock"
flock -w 30 -x 9 || exit 5
if [ -s "$STATE/stop-requested" ] && [ "$(tr -dc '0-9' < "$STATE/stop-requested")" = "$JOB_ID" ]; then
    rm -f "$STATE/stop-requested"
    echo "PIXCELL:MSG|withdrew stop request for job $JOB_ID"
fi
"""

# Queues a replacement node behind the running one for its time limit. It runs
# the SAME release as the running job so a handover never changes the version
# under people who are working. The "successor" argument makes serve_pilot.sh
# exit at once if nobody has the app open when it starts.
SUCCESSOR_SCRIPT = r"""
T=$(resolve_time)
(
    flock -w 30 -x 9 || exit 5
    cur=""; [ -s "$STATE/service.job" ] && cur=$(tr -dc '0-9' < "$STATE/service.job")
    [ -n "$cur" ] || exit 0
    if [ -s "$STATE/service.next" ]; then
        n=$(tr -dc '0-9' < "$STATE/service.next")
        if [ -n "$n" ] && [ -n "$(squeue -h -j "$n" 2>/dev/null)" ]; then
            echo "PIXCELL:MSG|successor $n already queued"; exit 0
        fi
    fi
    cmd=$(scontrol show job -o "$cur" 2>/dev/null | tr ' ' '\n' | sed -n 's/^Command=//p' | head -n 1)
    REL=${cmd%/platform/scripts/serve_pilot.sh}
    if [ -z "$cmd" ] || [ ! -d "$REL/platform" ]; then REL=$(readlink -f "$RELEASE_ROOT"); fi
    job=$(sbatch --parsable --partition="$CPU_PARTITION" --nodes=1 --ntasks=1 --cpus-per-task=2 \
        --mem=4G --time="$T" --job-name=astroseg-pilot --dependency="afterany:$cur" \
        --chdir="$REL/platform" --output="$STATE/service-%j.log" \
        "$REL/platform/scripts/serve_pilot.sh" "$REL" "$STATE" successor) || exit 4
    job=${job%%;*}
    echo "$job" > "$STATE/service.next"
    echo "PIXCELL:MSG|queued successor $job after $cur (release $(basename "$REL"))"
) 9>"$STATE/service.lock"
"""

GRANT_SCRIPT = r"""
load_state
REL=$(readlink -f "$RELEASE_ROOT")
if [ -n "$cur_info" ]; then
    cmd=$(scontrol show job -o "$cur" 2>/dev/null | tr ' ' '\n' | sed -n 's/^Command=//p' | head -n 1)
    case "$cmd" in
        */platform/scripts/serve_pilot.sh) REL=${cmd%/platform/scripts/serve_pilot.sh} ;;
    esac
fi
ANNOTATOR_CONFIG="$ANNOTATOR_CONFIG" "$REL/venv/bin/python" \
    "$REL/platform/scripts/issue_pilot_login.py"
"""


# --------------------------------------------------------------------------
# Windows helpers
# --------------------------------------------------------------------------

class JobObject:
    """Windows job object that kills its processes when the launcher dies."""

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        try:
            self._create()
        except Exception:
            log.exception("Could not create the process job object")
            self.handle = None

    def _create(self):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._kernel32 = kernel32

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
                handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle

    def add(self, process):
        if not self.handle:
            return
        try:
            if not self._kernel32.AssignProcessToJobObject(
                    self.handle, wintypes.HANDLE(int(process._handle))):
                log.warning("AssignProcessToJobObject failed: %s", ctypes.get_last_error())
        except Exception:
            log.exception("Could not add process %s to the job object", process.pid)


def acquire_single_instance(mode="live"):
    """Return a mutex handle, or None when another launcher of this mode is running."""
    if os.name != "nt":
        return object()
    names = {
        "live": "Local\\PixCellLauncher",
        "dev": "Local\\PixCellDevLauncher",
        "preview": "Local\\PixCellPreview",
    }
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, names.get(mode, names["live"]))
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def set_keep_awake(enabled):
    if os.name != "nt":
        return
    es_continuous, es_system_required = 0x80000000, 0x00000001
    flags = es_continuous | (es_system_required if enabled else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(flags)


def find_app_browser():
    roots = [os.environ.get(name) for name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
    candidates = []
    for root in filter(None, roots):
        candidates.append(Path(root) / "Microsoft/Edge/Application/msedge.exe")
    for root in filter(None, roots):
        candidates.append(Path(root) / "Google/Chrome/Application/chrome.exe")
    return next((path for path in candidates if path.is_file()), None)


def pick_local_port(preferred):
    for port in (preferred, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return probe.getsockname()[1]
            except OSError:
                continue
    raise Fatal("No free local port is available.")


def health_ok(port, timeout=5, release=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", "/api/health")
        with connection.getresponse() as response:
            if response.status != 200:
                return False
            # Releases predating the readiness identity still return HTTP 200.
            if release:
                advertised = json.load(response).get("release")
                return advertised is None or advertised == release
            return True
    except (OSError, HTTPException, ValueError, AttributeError):
        return False
    finally:
        connection.close()


# --------------------------------------------------------------------------
# Cluster access
# --------------------------------------------------------------------------

class Cluster:
    """Short ssh calls to the login server."""

    def __init__(self, config, client_id=None):
        self.config = config
        self.client_id = client_id or new_client_id()

    def ssh_base(self):
        return [self.config["ssh_command"], *SSH_COMMON]

    def default_port(self):
        return int(self.config.get("port") or LIVE_PORT)

    def run(self, body, timeout=90, job_time=None, extra=None):
        env = {
            "PROJECT": self.config["project_dir"],
            "STATE_DIR": self.config["state_dir"],
            "RELEASE_ROOT": self.config["release_root"],
            "ANNOTATOR_CONFIG": self.config["annotator_config"],
            "DEFAULT_PORT": self.default_port(),
            "JOB_TIME": job_time or self.config["job_time"],
            "CPU_PARTITION": CPU_PARTITION,
            "AUTO_TIME_CAP": AUTO_TIME_CAP,
            "CLIENT_ID": self.client_id,
            "GRACE_MINUTES": int(self.config["grace_minutes"]),
            "COLD": 0,
        }
        env.update(extra or {})
        exports = "".join(f"export {k}={shlex.quote(str(v))}\n" for k, v in env.items())
        # Wrap the body in a function and run it with stdin closed, so no remote
        # command can swallow the rest of the script that bash reads from stdin.
        script = (exports + "main() {\n" + REMOTE_PRELUDE + body + "\n}\nmain </dev/null\n")
        script = script.replace("\r\n", "\n")
        command = [*self.ssh_base(), self.config["ssh_host"], "bash", "-s"]
        try:
            result = subprocess.run(
                command, input=script.encode("utf-8"), capture_output=True,
                timeout=timeout, creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        except subprocess.TimeoutExpired:
            raise RemoteError("ssh timed out") from None
        except OSError as exc:
            raise Fatal(f"Could not run '{self.config['ssh_command']}': {exc}") from exc
        stdout = result.stdout.decode("utf-8", "replace")
        stderr = result.stderr.decode("utf-8", "replace").strip()
        if result.returncode != 0:
            detail = (stderr.splitlines() or [f"exit code {result.returncode}"])[-1]
            log.warning("ssh failed (%s): %s", result.returncode, stderr[-500:])
            raise RemoteError(detail, result.returncode)
        return stdout

    def status(self):
        """Read-only state of the node (never changes leases)."""
        return parse_status(self.run(STATUS_SCRIPT, timeout=45), self.default_port())

    def heartbeat(self):
        """Refresh this launcher's lease and read the node state."""
        return parse_status(self.run(HEARTBEAT_SCRIPT, timeout=45), self.default_port())

    def open(self, cold):
        """Register this launcher and decide join, submit or stopping.

        cold=True is a fresh click: if nobody else has the app open, an
        existing node is stopped so the new one runs the newest release.
        cold=False (a reconnect) never stops a node.
        """
        output = self.run(OPEN_SCRIPT, timeout=150, extra={"COLD": 1 if cold else 0})
        return parse_status(output, self.default_port())

    def close(self):
        """Remove this launcher's lease; the last one out stops the node."""
        return self.run(CLOSE_SCRIPT, timeout=60)

    def cancel_stop(self, job_id):
        """Withdraw a stop request that the node ignored (a node without the watchdog)."""
        return self.run(CANCEL_STOP_SCRIPT, timeout=45, extra={"JOB_ID": job_id})

    def ensure_successor(self):
        return self.run(SUCCESSOR_SCRIPT, timeout=60)

    def grant(self):
        code = parse_grant(self.run(GRANT_SCRIPT, timeout=60))
        if not code:
            raise RemoteError("The server did not return a sign-in grant")
        return code


# --------------------------------------------------------------------------
# Supervisor: keeps the node, tunnel and health up while the app is open
# --------------------------------------------------------------------------

class Supervisor(threading.Thread):
    def __init__(self, config, events, jobs, open_path):
        super().__init__(name="supervisor", daemon=True)
        self.config = config
        self.client_id = new_client_id()
        self.cluster = Cluster(config, self.client_id)
        self.events = events
        self.jobs = jobs
        self.open_path = open_path
        self.stopping = threading.Event()
        self.tunnel = None
        self.local_port = None
        self.window_requested = False
        self.submit_times = []
        self.cold = True               # the first open after a click may replace an idle node
        self.old_node_warning = False  # joined a node that could not be replaced

    # -- helpers ----------------------------------------------------------
    def say(self, text, detail="", connected=False):
        log.info("%s %s", text, detail)
        self.events.put(("status", text, detail, connected))

    def wait(self, seconds):
        if self.stopping.wait(seconds):
            raise Stop()

    def stop(self):
        self.stopping.set()

    # -- node -------------------------------------------------------------
    def note_submit(self):
        now = time.time()
        self.submit_times = [t for t in self.submit_times if now - t < 900] + [now]
        if len(self.submit_times) > 3:
            state = self.config.get("state_dir", "data/runtime")
            raise Fatal(
                "The cluster node keeps ending right after it is requested. "
                f"Check the newest service-JOBID.log under {state} on the cluster.")

    def describe(self, job, status):
        parts = [f"Node {job.node} (job {job.job_id})"]
        if status.release:
            parts.append(f"release {status.release}")
        people = describe_people(status.clients)
        if people:
            parts.append(people)
        if job.seconds_left is not None:
            parts.append(f"{format_duration(job.seconds_left)} left on this node")
        if self.old_node_warning:
            parts.append("older version that could not be stopped remotely")
        return ", ".join(parts)

    def ensure_node(self, initial):
        """Return (job, status) of a running node.

        Registers this launcher on the cluster first. If someone else has the
        app open it joins their node; if nobody does (cold start) an existing
        node is stopped so the new one runs the newest release.
        """
        failures = 0
        registered = False
        stop_job, stop_deadline = None, 0
        while True:
            try:
                if not registered:
                    status = self.cluster.open(cold=self.cold)
                    registered = True
                    self.cold = False  # only the first call after a click may replace a node
                    log.info("open: action=%s clients=%s release=%s",
                             status.action, status.clients, status.release)
                    if status.action == "submit":
                        self.say("Requesting a new node", "Nobody has the app open")
                        self.note_submit()
                    elif status.action == "stopping" and status.job:
                        stop_job, stop_deadline = status.job.job_id, time.time() + STOP_WAIT_SECONDS
                else:
                    status = self.cluster.heartbeat()
                job = status.job
                failures = 0
                if job is None:
                    # Nothing left (stopped, ended or never started): open again so
                    # a node is submitted from the current release.
                    stop_job, registered = None, False
                    self.wait(2)
                    continue
                if stop_job and job.job_id == stop_job:
                    if time.time() < stop_deadline:
                        self.say("Replacing the old node", "Stopping it so the newest version starts")
                        self.wait(5)
                        continue
                    log.warning("Node %s did not stop; joining it", stop_job)
                    self.cluster.cancel_stop(stop_job)
                    self.old_node_warning = True
                    stop_job = None
                if job.state == "ERR":
                    self.say("Checking the cluster", "Slurm is not answering, retrying")
                    self.wait(POLL_QUEUE_SECONDS)
                    continue
                if job.state == "RUNNING" and job.node:
                    return job, status
                label = "Waiting for a node" if job.state == "PENDING" else "Node is starting"
                self.say(label, f"Slurm job {job.job_id}: {job.state.lower()}")
                self.wait(POLL_QUEUE_SECONDS)
            except RemoteError as exc:
                failures += 1
                if initial and failures >= 3:
                    raise Fatal(
                        "Could not talk to the cluster over SSH.\n\n"
                        f"{exc}\n\nCheck that 'ssh {self.config['ssh_host']}' works without "
                        "a password prompt (key or ssh-agent) and that you are on the "
                        "university network or VPN.") from exc
                self.say("Cannot reach the cluster", f"Retrying... ({exc})")
                self.wait(min(60, 5 * failures))

    # -- tunnel -----------------------------------------------------------
    def kill_tunnel(self):
        proc, self.tunnel = self.tunnel, None
        if proc is None:
            return
        if proc.poll() is None:
            if os.name == "nt":
                # /T also ends any child process of the tunnel (wrappers, proxy commands).
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, creationflags=CREATE_NO_WINDOW)
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("Tunnel process %s did not exit", proc.pid)

    def start_tunnel(self, node, remote_port):
        self.kill_tunnel()
        if self.local_port is None:
            self.local_port = pick_local_port(int(self.config["port"]))
        forward = f"127.0.0.1:{self.local_port}:{node}:{remote_port}"
        command = [*self.cluster.ssh_base(), "-o", "ExitOnForwardFailure=yes",
                   "-N", "-L", forward, self.config["ssh_host"]]
        log.info("Starting tunnel %s", forward)
        with TUNNEL_LOG_PATH.open("ab") as errors:
            self.tunnel = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.jobs.add(self.tunnel)

    def wait_healthy(self, timeout, release=None):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.tunnel is None or self.tunnel.poll() is not None:
                return False
            if health_ok(self.local_port, release=release):
                return True
            self.wait(3)
        return False

    # -- main loop --------------------------------------------------------
    def run(self):
        try:
            self.loop()
        except Stop:
            pass
        except Fatal as exc:
            self.events.put(("fatal", str(exc)))
        except Exception as exc:
            log.exception("Supervisor crashed")
            self.events.put(("fatal", f"Unexpected error: {exc}"))
        finally:
            self.kill_tunnel()

    def loop(self):
        connected_once = False
        while True:
            self.say("Looking for your node", "Checking the cluster")
            job, status = self.ensure_node(initial=not connected_once)
            self.say("Connecting", f"Opening a tunnel to {job.node}")
            self.start_tunnel(job.node, status.port)
            if not self.wait_healthy(HEALTH_TIMEOUT_SECONDS, status.release):
                log.warning("Server on %s did not become healthy", job.node)
                self.kill_tunnel()
                self.wait(5)
                continue
            connected_once = True
            self.say("Connected", self.describe(job, status), connected=True)
            if not self.window_requested:
                self.request_window()
            reason = self.monitor(job)
            self.say("Reconnecting", reason)
            self.kill_tunnel()

    def request_window(self):
        for attempt in range(3):
            try:
                code = self.cluster.grant()
                break
            except RemoteError as exc:
                if attempt == 2:
                    raise Fatal(f"Could not sign in to the app: {exc}") from exc
                self.wait(3)
        url = build_app_url(self.local_port, code, self.open_path)
        self.window_requested = True
        self.events.put(("launch", url))

    def monitor(self, job):
        """Return the reason the connection needs rebuilding."""
        last_tick = time.time()
        bad = 0
        next_beat = 0
        while True:
            self.wait(MONITOR_SECONDS)
            now = time.time()
            woke = now - last_tick > WAKE_GAP_SECONDS
            last_tick = now
            if woke:
                return "The computer woke up"
            if self.tunnel is None or self.tunnel.poll() is not None:
                return "The tunnel closed"
            bad = 0 if health_ok(self.local_port) else bad + 1
            if bad >= 3:
                return "The server stopped responding"
            if now >= next_beat:
                next_beat = now + int(self.config["heartbeat_seconds"])
                try:
                    # Refreshing the lease is what tells other launchers the app is open.
                    status = self.cluster.heartbeat()
                    current = status.job
                    if current is None or current.node != job.node or current.job_id != job.job_id:
                        return "The node changed"
                    if self.config["keep_successor"] and status.successor is None:
                        self.cluster.ensure_successor()
                    self.say("Connected", self.describe(current, status), connected=True)
                except RemoteError as exc:
                    log.info("Heartbeat failed, will retry: %s", exc)
                    next_beat = now + 30


# --------------------------------------------------------------------------
# User interface
# --------------------------------------------------------------------------

class PreviewCluster(Cluster):
    def preview(self, action, release=""):
        output = self.run(
            'REL=$(readlink -f "$PROJECT/current")\n'
            '"$REL/venv/bin/python" "$REL/platform/scripts/preview_runtime.py" '
            '"$PROJECT" "$ACTION" "$CLIENT_ID" "$RELEASE"\n',
            extra={"ACTION": action, "RELEASE": release},
        )
        return json.loads(output.strip().splitlines()[-1]) if action != "stop" else output

    def close(self):
        return self.preview("stop")


class PreviewSupervisor(Supervisor):
    def __init__(self, config, events, jobs, open_path, release):
        super().__init__(config, events, jobs, open_path)
        self.cluster = PreviewCluster(config, __import__("uuid").uuid4().hex)
        self.release = release

    def loop(self):
        self.cluster.preview("start", self.release)
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            info = self.cluster.preview("status")
            if info["state"] == "ENDED":
                raise Fatal("The preview ended. Inspect preview.log in its cluster runtime directory.")
            self.say("Preparing read-only preview", self.release)
            if info.get("port"):
                self.start_tunnel(info["node"], info["port"])
                if self.wait_healthy(10):
                    grant = self.cluster.preview("grant")["grant"]
                    self.events.put(("launch", build_app_url(self.local_port, grant, self.open_path)))
                    self.say("Read-only preview", f"{self.release} · {info['captured']}", connected=True)
                    while True:
                        self.wait(30)
                        if self.cluster.preview("status")["state"] == "ENDED":
                            raise Fatal("The read-only preview allocation ended.")
                self.kill_tunnel()
            self.wait(3)
        raise Fatal("The read-only preview did not become ready within five minutes.")


def pick_preview(config):
    import tkinter as tk
    from tkinter import ttk

    releases = PreviewCluster(config).preview("list")
    if not releases:
        raise Fatal("There are no older releases available for preview.")
    root = tk.Tk()
    root.title("Preview older PixCell release")
    tk.Label(root, text="Select a release for read-only preview").pack(padx=20, pady=10)
    choice = ttk.Combobox(root, values=releases, state="readonly", width=48)
    choice.current(0)
    choice.pack(padx=20)
    result = []
    def accept():
        result.append(choice.get())
        root.destroy()
    tk.Button(root, text="Open preview", command=accept).pack(pady=10)
    root.mainloop()
    return result[0] if result else None


def run_app(config, open_path, preview=None):
    import tkinter as tk
    from tkinter import messagebox

    events = queue.Queue()
    jobs = JobObject()
    supervisor = PreviewSupervisor(config, events, jobs, open_path, preview) if preview else Supervisor(config, events, jobs, open_path)
    state = {"browser": None, "fallback": False, "closing": False}
    title_name = DISPLAY_NAME

    root = tk.Tk()
    root.title(f"{title_name} connection · {LAUNCHER_BUILD}")
    root.geometry("380x150")
    root.resizable(False, False)
    status_var, detail_var = tk.StringVar(value="Starting..."), tk.StringVar(value="")
    tk.Label(root, textvariable=status_var, font=("Segoe UI", 13, "bold")).pack(pady=(18, 2))
    tk.Label(root, textvariable=detail_var, wraplength=340, justify="center").pack()
    quit_button = tk.Button(root, text=f"Quit {title_name}")
    quit_button.pack(pady=14)

    def shutdown(*_):
        if state["closing"]:
            return
        state["closing"] = True
        supervisor.stop()
        root.quit()

    quit_button.configure(command=shutdown)
    root.protocol("WM_DELETE_WINDOW", shutdown)

    def watch_browser(process):
        started = time.time()
        process.wait()
        if time.time() - started < 5:
            log.warning("App window exited after %.1fs; keeping the connection open", time.time() - started)
            events.put(("fallback",))
        else:
            events.put(("browser_closed",))

    def launch(url):
        browser = find_app_browser()
        if browser is None:
            log.info("No Edge or Chrome found; using the default browser")
            os.startfile(url)  # noqa: S606 - local URL we built ourselves
            events.put(("fallback",))
            return
        profile = PROFILE_DIR.with_name("preview-profile") if preview else PROFILE_DIR
        profile.mkdir(parents=True, exist_ok=True)
        command = [str(browser), f"--app={url}", f"--user-data-dir={profile}",
                   "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                   # A private profile should not offer to sync the user's Windows account.
                   "--disable-sync", "--disable-features=msImplicitSignin,msEdgeSyncPromo"]
        log.info("Opening app window with %s", browser.name)
        state["browser"] = subprocess.Popen(command)
        jobs.add(state["browser"])
        threading.Thread(target=watch_browser, args=(state["browser"],), daemon=True).start()
        root.withdraw()

    def pump():
        try:
            while True:
                event = events.get_nowait()
                kind = event[0]
                if kind == "status":
                    _, text, detail, connected = event
                    status_var.set(text)
                    detail_var.set(detail)
                    if state["browser"] is not None and not state["fallback"]:
                        if connected:
                            root.withdraw()
                        else:
                            root.deiconify()
                    elif connected:
                        root.title(f"{title_name} - connected")
                elif kind == "launch":
                    launch(event[1])
                elif kind == "fallback":
                    state["fallback"] = True
                    root.deiconify()
                    detail_var.set("The app window is open in your browser. Quit here to disconnect.")
                elif kind == "browser_closed":
                    shutdown()
                elif kind == "fatal":
                    log.error("Fatal: %s", event[1])
                    root.deiconify()
                    messagebox.showerror(
                        f"{title_name} cannot connect",
                        f"{event[1]}\n\nLog: {LOG_PATH}", parent=root)
                    shutdown()
        except queue.Empty:
            pass
        if not state["closing"]:
            root.after(200, pump)

    set_keep_awake(bool(config["keep_awake"]))
    supervisor.start()
    root.after(200, pump)
    try:
        root.mainloop()
    finally:
        state["closing"] = True
        supervisor.stop()
        supervisor.join(timeout=15)
        supervisor.kill_tunnel()
        try:
            root.destroy()
        except Exception:
            pass
        set_keep_awake(False)
        # Remove this launcher's lease. If nobody else has the app open, this
        # also asks the node to stop, so the next click starts the newest version.
        try:
            output = supervisor.cluster.close()
            log.info("Closed lease: %s", [l for l in output.splitlines() if l.startswith("PIXCELL:")])
        except (RemoteError, Fatal):
            log.warning("Could not release the lease on the cluster", exc_info=True)
        browser = state["browser"]
        if browser is not None and browser.poll() is None:
            browser.kill()


def ask_for_host():
    import tkinter as tk
    from tkinter import simpledialog

    root = tk.Tk()
    root.withdraw()
    host = simpledialog.askstring(
        f"{DISPLAY_NAME} first run",
        "SSH host name of the cluster login server\n(the name you use in 'ssh <host>'):",
        parent=root)
    root.destroy()
    return (host or "").strip()


def show_error(title, message):
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message, parent=root)
        root.destroy()
    except Exception:
        log.exception("Could not show error dialog")


LAUNCHER_BUILD = "dev-mode-20261213"

def main(argv=None):
    parser = argparse.ArgumentParser(description="Open PixCell on the cluster with one click.")
    parser.add_argument("--version", action="version", version=LAUNCHER_BUILD)
    parser.add_argument("--host", help="SSH host (saved for next time)")
    parser.add_argument("--dev", action="store_true",
                        help="Open the Development build (development/ + staging data)")
    parser.add_argument("--preview", nargs="?", const="", metavar="RELEASE", help="Open a read-only older release")
    parser.add_argument("--path", help="App page to open, such as /stacks/ID/cascade")
    parser.add_argument("--status", action="store_true", help="Print the node status and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    # Same binary is shipped as PixCell.exe and PixCellDevLauncher.exe; the
    # executable name selects Development mode without needing --dev.
    if is_dev_executable(sys.argv[0]):
        args.dev = True

    if args.dev and args.preview is not None:
        show_error(APP_NAME, "Use either PixCellDevLauncher / --dev or --preview, not both.")
        return 2

    mode = "preview" if args.preview is not None else ("dev" if args.dev else "live")
    if mode == "preview":
        activate_paths("live")  # preview keeps live AppData; separate mutex only
    else:
        activate_paths(mode)

    setup_logging(args.verbose)
    raw = load_config()
    if mode == "dev":
        raw = seed_ssh_host_from_live(raw)
    config = apply_mode(raw, "dev" if mode == "dev" else "live")
    if args.host:
        config["ssh_host"] = args.host
        save_config({k: config[k] for k in DEFAULT_CONFIG if k in config})

    if args.status:
        if not config["ssh_host"]:
            print("No SSH host configured; pass --host.")
            return 2
        status = Cluster(config).status()
        print(f"mode={config['mode']} port={status.port} job={status.job} next={status.successor}")
        return 0

    mutex = acquire_single_instance(mode)
    if mutex is None:
        show_error(DISPLAY_NAME, f"{DISPLAY_NAME} is already running.")
        return 1
    if not config["ssh_host"]:
        config["ssh_host"] = ask_for_host()
        if not config["ssh_host"]:
            return 1
        save_config({k: config[k] for k in DEFAULT_CONFIG if k in config})

    log.info("Starting launcher mode=%s host=%s release=%s state=%s",
             config["mode"], config["ssh_host"], config["release_root"], config["state_dir"])
    atexit.register(set_keep_awake, False)
    open_path = args.path or config["open_path"]
    try:
        preview = args.preview
        if preview == "":
            preview = pick_preview(config)
            if preview is None:
                return 0
        run_app(config, open_path, preview)
    except Exception as exc:
        log.exception("Launcher crashed")
        show_error(f"{DISPLAY_NAME} stopped", f"{exc}\n\nLog: {LOG_PATH}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
