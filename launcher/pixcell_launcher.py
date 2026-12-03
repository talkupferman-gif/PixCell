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
import urllib.request
from ctypes import wintypes
from pathlib import Path

APP_NAME = "PixCell"
DEFAULT_PROJECT = "/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform"
DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
CONFIG_PATH = DATA_DIR / "launcher.json"
LOG_PATH = DATA_DIR / "launcher.log"
TUNNEL_LOG_PATH = DATA_DIR / "tunnel.log"
PROFILE_DIR = DATA_DIR / "profile"

DEFAULT_CONFIG = {
    "ssh_host": "",
    "ssh_command": "ssh",
    "project_dir": DEFAULT_PROJECT,
    "port": 18780,
    "open_path": "/",
    # "auto" requests the partition's longest time limit (capped by AUTO_TIME_CAP).
    "job_time": "auto",
    "keep_awake": True,
    "keep_successor": True,
}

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
STATUS_CHECK_SECONDS = 300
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
        config.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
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
    def __init__(self, port, job, successor):
        self.port = port
        self.job = job
        self.successor = successor


def _parse_job(job_id, info):
    if not job_id or not info:
        return None
    fields = (info.split("|") + ["", "", ""])[:3]
    state, node, left = (field.strip() for field in fields)
    node = node.split(",")[0].strip()
    if node.startswith("(") or node.lower() in {"none", "n/a"}:
        node = ""
    return JobInfo(job_id, state.upper(), node, parse_slurm_duration(left))


def parse_status(output):
    """Parse the PIXCELL: lines printed by STATUS_SCRIPT."""
    port, job, successor = 18780, None, None
    for line in output.splitlines():
        if not line.startswith("PIXCELL:"):
            continue
        kind, _, rest = line[len("PIXCELL:"):].partition("|")
        if kind == "PORT":
            if rest.strip().isdigit():
                port = int(rest.strip())
        elif kind in {"JOB", "NEXT"}:
            job_id, _, info = rest.partition("|")
            parsed = _parse_job(job_id.strip(), info)
            if kind == "JOB":
                job = parsed
            else:
                successor = parsed
    return ClusterStatus(port, job, successor)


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
STATE="$PROJECT/.pilot"
resolve_time() {
    if [ "$JOB_TIME" != "auto" ]; then printf '%s' "$JOB_TIME"; return; fi
    m=$(sinfo -h -p "$CPU_PARTITION" -o '%l' 2>/dev/null | head -n 1 | tr -d '[:space:]')
    case "$m" in
        ""|infinite|UNLIMITED|n/a) printf '%s' "$AUTO_TIME_CAP" ;;
        *) printf '%s' "$m" ;;
    esac
}
"""

STATUS_SCRIPT = r"""
[ -d "$STATE" ] || { echo "PIXCELL:ERR|pilot state folder not found: $STATE" >&2; exit 3; }
PORT=18780
[ -s "$STATE/port" ] && PORT=$(tr -dc '0-9' < "$STATE/port")
info() {
    out=$(squeue -h -j "$1" -o '%T|%N|%L' 2>&1); rc=$?
    if [ $rc -ne 0 ]; then
        case "$out" in
            *nvalid*job*) return 0 ;;
            *) printf 'ERR|squeue failed' ; return 0 ;;
        esac
    fi
    printf '%s' "$out" | head -n 1
}
cur=""; [ -s "$STATE/service.job" ] && cur=$(tr -dc '0-9' < "$STATE/service.job")
cur_info=""; [ -n "$cur" ] && cur_info=$(info "$cur")
nxt=""; [ -s "$STATE/service.next" ] && nxt=$(tr -dc '0-9' < "$STATE/service.next")
nxt_info=""; [ -n "$nxt" ] && nxt_info=$(info "$nxt")
case "$cur_info" in ERR*) ;; *)
    case "$nxt_info" in ERR*) ;; *)
        if [ -z "$cur_info" ] && [ -n "$nxt_info" ]; then
            ( flock -x 9; echo "$nxt" > "$STATE/service.job"; rm -f "$STATE/service.next" ) 9>"$STATE/service.lock"
            cur=$nxt; cur_info=$nxt_info; nxt=""; nxt_info=""
        fi
        if [ -n "$nxt" ] && [ -z "$nxt_info" ]; then
            rm -f "$STATE/service.next"; nxt=""
        fi
    ;; esac
;; esac
echo "PIXCELL:PORT|$PORT"
echo "PIXCELL:JOB|$cur|$cur_info"
echo "PIXCELL:NEXT|$nxt|$nxt_info"
"""

SUBMIT_SCRIPT = r"""
T=$(resolve_time)
echo "PIXCELL:MSG|submitting node with time limit $T"
bash "$PROJECT/current/platform/scripts/start_pilot.sh" "$T" 2>&1 | sed 's/^/PIXCELL:MSG|/'
exit "${PIPESTATUS[0]}"
"""

SUCCESSOR_SCRIPT = r"""
REL=$(readlink -f "$PROJECT/current")
T=$(resolve_time)
(
    flock -x 9
    cur=""; [ -s "$STATE/service.job" ] && cur=$(tr -dc '0-9' < "$STATE/service.job")
    [ -n "$cur" ] || exit 0
    if [ -s "$STATE/service.next" ]; then
        n=$(tr -dc '0-9' < "$STATE/service.next")
        if [ -n "$n" ] && [ -n "$(squeue -h -j "$n" 2>/dev/null)" ]; then
            echo "PIXCELL:MSG|successor $n already queued"; exit 0
        fi
    fi
    job=$(sbatch --parsable --partition="$CPU_PARTITION" --nodes=1 --ntasks=1 --cpus-per-task=2 \
        --mem=4G --time="$T" --job-name=astroseg-pilot --dependency="afterany:$cur" \
        --chdir="$REL/platform" --output="$STATE/service-%j.log" \
        "$REL/platform/scripts/serve_pilot.sh" "$REL" "$STATE") || exit 4
    job=${job%%;*}
    echo "$job" > "$STATE/service.next"
    echo "PIXCELL:MSG|queued successor $job after $cur"
) 9>"$STATE/service.lock"
"""

CANCEL_SUCCESSOR_SCRIPT = r"""
(
    flock -x 9
    [ -s "$STATE/service.next" ] || exit 0
    n=$(tr -dc '0-9' < "$STATE/service.next")
    [ -n "$n" ] || exit 0
    state=$(squeue -h -j "$n" -o '%T' 2>/dev/null | head -n 1)
    if [ "$state" = "PENDING" ]; then
        scancel "$n" && rm -f "$STATE/service.next"
        echo "PIXCELL:MSG|cancelled pending successor $n"
    fi
) 9>"$STATE/service.lock"
"""

GRANT_SCRIPT = r"""
ANNOTATOR_CONFIG="$STATE/config.yaml" "$PROJECT/current/venv/bin/python" \
    "$PROJECT/current/platform/scripts/issue_pilot_login.py"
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


def acquire_single_instance():
    """Return a mutex handle, or None when another launcher is running."""
    if os.name != "nt":
        return object()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, "Local\\PixCellLauncher")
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


def health_ok(port, timeout=5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


# --------------------------------------------------------------------------
# Cluster access
# --------------------------------------------------------------------------

class Cluster:
    """Short ssh calls to the login server."""

    def __init__(self, config):
        self.config = config

    def ssh_base(self):
        return [self.config["ssh_command"], *SSH_COMMON]

    def run(self, body, timeout=90, job_time=None):
        env = {
            "PROJECT": self.config["project_dir"],
            "JOB_TIME": job_time or self.config["job_time"],
            "CPU_PARTITION": CPU_PARTITION,
            "AUTO_TIME_CAP": AUTO_TIME_CAP,
        }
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
        return parse_status(self.run(STATUS_SCRIPT, timeout=45))

    def submit(self):
        return self.run(SUBMIT_SCRIPT, timeout=120)

    def ensure_successor(self):
        return self.run(SUCCESSOR_SCRIPT, timeout=60)

    def cancel_successor(self):
        return self.run(CANCEL_SUCCESSOR_SCRIPT, timeout=30)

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
        self.cluster = Cluster(config)
        self.events = events
        self.jobs = jobs
        self.open_path = open_path
        self.stopping = threading.Event()
        self.tunnel = None
        self.local_port = None
        self.window_requested = False
        self.submit_times = []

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
            raise Fatal(
                "The cluster node keeps ending right after it is requested. "
                "Check the newest .pilot/service-JOBID.log on the cluster.")

    def ensure_node(self, initial):
        failures = 0
        while True:
            try:
                status = self.cluster.status()
                job = status.job
                if job is None:
                    self.say("Requesting a new node", "No running node was found")
                    self.note_submit()
                    self.cluster.submit()
                    self.wait(3)
                    continue
                failures = 0
                if job.state == "ERR":
                    self.say("Checking the cluster", "Slurm is not answering, retrying")
                    self.wait(POLL_QUEUE_SECONDS)
                    continue
                if job.state == "RUNNING" and job.node:
                    return job, status.port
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

    def wait_healthy(self, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.tunnel is None or self.tunnel.poll() is not None:
                return False
            if health_ok(self.local_port):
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
            job, remote_port = self.ensure_node(initial=not connected_once)
            self.say("Connecting", f"Opening a tunnel to {job.node}")
            self.start_tunnel(job.node, remote_port)
            if not self.wait_healthy(HEALTH_TIMEOUT_SECONDS):
                log.warning("Server on %s did not become healthy", job.node)
                self.kill_tunnel()
                self.wait(5)
                continue
            connected_once = True
            self.say("Connected", f"Node {job.node} (job {job.job_id})", connected=True)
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
        next_status = 0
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
            if now >= next_status:
                next_status = now + STATUS_CHECK_SECONDS
                try:
                    status = self.cluster.status()
                    current = status.job
                    if current is None or current.node != job.node or current.job_id != job.job_id:
                        return "The node changed"
                    if self.config["keep_successor"] and status.successor is None:
                        self.cluster.ensure_successor()
                    self.say("Connected",
                             f"Node {job.node} (job {job.job_id}), "
                             f"{format_duration(current.seconds_left)} left on this node",
                             connected=True)
                except RemoteError as exc:
                    log.info("Status check failed, will retry: %s", exc)
                    next_status = now + 60


# --------------------------------------------------------------------------
# User interface
# --------------------------------------------------------------------------

def run_app(config, open_path):
    import tkinter as tk
    from tkinter import messagebox

    events = queue.Queue()
    jobs = JobObject()
    supervisor = Supervisor(config, events, jobs, open_path)
    state = {"browser": None, "fallback": False, "closing": False}

    root = tk.Tk()
    root.title(f"{APP_NAME} connection")
    root.geometry("380x150")
    root.resizable(False, False)
    status_var, detail_var = tk.StringVar(value="Starting..."), tk.StringVar(value="")
    tk.Label(root, textvariable=status_var, font=("Segoe UI", 13, "bold")).pack(pady=(18, 2))
    tk.Label(root, textvariable=detail_var, wraplength=340, justify="center").pack()
    quit_button = tk.Button(root, text="Quit PixCell")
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
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        command = [str(browser), f"--app={url}", f"--user-data-dir={PROFILE_DIR}",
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
                        root.title(f"{APP_NAME} - connected")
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
                        f"{APP_NAME} cannot connect",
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
        if config["keep_successor"]:
            try:
                Cluster(config).cancel_successor()
            except (RemoteError, Fatal):
                log.warning("Could not cancel the pending successor job", exc_info=True)
        browser = state["browser"]
        if browser is not None and browser.poll() is None:
            browser.kill()


def ask_for_host():
    import tkinter as tk
    from tkinter import simpledialog

    root = tk.Tk()
    root.withdraw()
    host = simpledialog.askstring(
        f"{APP_NAME} first run",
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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Open PixCell on the cluster with one click.")
    parser.add_argument("--host", help="SSH host (saved for next time)")
    parser.add_argument("--path", help="App page to open, such as /stacks/ID/cascade")
    parser.add_argument("--status", action="store_true", help="Print the node status and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    config = load_config()
    if args.host:
        config["ssh_host"] = args.host
        save_config(config)

    if args.status:
        if not config["ssh_host"]:
            print("No SSH host configured; pass --host.")
            return 2
        status = Cluster(config).status()
        print(f"port={status.port} job={status.job} next={status.successor}")
        return 0

    mutex = acquire_single_instance()
    if mutex is None:
        show_error(APP_NAME, "PixCell is already running.")
        return 1
    if not config["ssh_host"]:
        config["ssh_host"] = ask_for_host()
        if not config["ssh_host"]:
            return 1
        save_config(config)

    log.info("Starting launcher, host=%s", config["ssh_host"])
    atexit.register(set_keep_awake, False)
    open_path = args.path or config["open_path"]
    try:
        run_app(config, open_path)
    except Exception as exc:
        log.exception("Launcher crashed")
        show_error(f"{APP_NAME} stopped", f"{exc}\n\nLog: {LOG_PATH}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
