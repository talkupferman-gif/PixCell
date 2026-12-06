import json
import queue
import subprocess
import sys
import time

from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import pixcell_launcher as L

L.setup_logging(True)
config = dict(L.DEFAULT_CONFIG)
config.update(ssh_host="sim", ssh_command=str(HERE / "fake_ssh.cmd"),
              project_dir="/tmp/pixsim/proj", port=18781)
events = queue.Queue()
sup = L.Supervisor(config, events, L.JobObject(), "/")


def wsl(cmd):
    return subprocess.run(["wsl", "bash", "-c", cmd], capture_output=True, text=True).stdout.strip()


def wait_event(kind, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        try:
            ev = events.get(timeout=1)
        except queue.Empty:
            continue
        print("  event:", ev)
        if ev[0] == kind and (kind != "status" or ev[1] == "Connected"):
            return ev
        if ev[0] == "fatal":
            raise SystemExit("FATAL " + ev[1])
    raise SystemExit(f"timeout waiting for {kind}")


def ssh_procs():
    out = subprocess.run(["powershell", "-c",
        "@(Get-CimInstance Win32_Process | ? {$_.CommandLine -like '*fake_ssh.py*-N*'}).Count"],
        capture_output=True, text=True).stdout.strip()
    return int(out or 0)


print("A: no job -> submit -> connect")
sup.start()
wait_event("status")
ev = wait_event("launch")
print("  launch url:", ev[1])
assert ev[1].startswith("http://127.0.0.1:18781/login#ssh=" + "A" * 43)
time.sleep(8)
print("  jobs:", wsl("ls /tmp/pixsim/jobs; cat /tmp/pixsim/proj/runtimes/live/service.job /tmp/pixsim/proj/runtimes/live/service.next"))
print("  sbatch args:", wsl("cat /tmp/pixsim/jobs/101.args; cat /tmp/pixsim/jobs/102.args"))
assert wsl("test -s /tmp/pixsim/proj/runtimes/live/service.next && echo yes") == "yes", "successor not queued"
print("  tunnels:", ssh_procs())

print("B: kill the tunnel, expect recovery")
subprocess.run(["taskkill", "/PID", str(sup.tunnel.pid), "/T", "/F"], capture_output=True)
wait_event("status")  # 'Reconnecting' or similar
ev = wait_event("status")
assert L.health_ok(18781), "health not ok after recovery"
print("  recovered; tunnels:", ssh_procs())

print("C: node ends, successor takes over")
wsl("rm /tmp/pixsim/jobs/101; echo 'RUNNING|simnode2|8:00:00' > /tmp/pixsim/jobs/102")
subprocess.run(["taskkill", "/PID", str(sup.tunnel.pid), "/T", "/F"], capture_output=True)
time.sleep(1)
wait_event("status")
for _ in range(10):
    ev = wait_event("status")
    if ev[1] == "Connected" and "102" in ev[2]:
        break
print("  service.job:", wsl("cat /tmp/pixsim/proj/runtimes/live/service.job"), "next exists:",
      wsl("test -e /tmp/pixsim/proj/runtimes/live/service.next && echo yes || echo no"))

print("D: stop, tunnel must die; the last one out stops the node")
sup.stop()
sup.join(15)
assert not sup.is_alive()
time.sleep(1)
print("  tunnels after stop:", ssh_procs())
sup.cluster.close()
print("  jobs now:", wsl("ls /tmp/pixsim/jobs | grep -v '\\.' | tr '\\n' ' '"))
assert wsl("ls /tmp/pixsim/jobs | grep -v '\\.' | wc -l") == "0", "node was not stopped"
assert wsl("ls /tmp/pixsim/proj/runtimes/live/clients | wc -l") == "0", "lease not removed"
print("ALL OK")
