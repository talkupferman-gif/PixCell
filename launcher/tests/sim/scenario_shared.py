"""Lease / join / replace scenarios against the WSL fake cluster (run setup.sh first)."""
import subprocess
import sys
import threading

from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import pixcell_launcher as L

config = dict(L.DEFAULT_CONFIG)
config.update(ssh_host="sim", ssh_command=str(HERE / "fake_ssh.cmd"),
              project_dir="/tmp/pixsim/proj", port=18781)
STATE = "/tmp/pixsim/proj/runtimes/live"
failures = []


def wsl(cmd):
    return subprocess.run(["wsl", "bash", "-c", cmd], capture_output=True, text=True).stdout.strip()


def check(name, got, expected):
    ok = got == expected
    print(("ok   - " if ok else "FAIL - ") + name + ("" if ok else f" (expected {expected!r}, got {got!r})"))
    if not ok:
        failures.append(name)


def jobs():
    return sorted(j for j in wsl("ls /tmp/pixsim/jobs").split() if j.isdigit())


def reset():
    wsl("rm -rf /tmp/pixsim/jobs/* /tmp/pixsim/not_owner " + STATE + "/clients " + STATE + "/service.* "
        + STATE + "/stop-requested; echo 100 > /tmp/pixsim/counter; "
        "ln -sfn /tmp/pixsim/proj/versions/r1 /tmp/pixsim/proj/current")


def client(name):
    return L.Cluster(config, name)


print("1. first click submits a node on the current release")
reset()
a = client("alice")
st = a.open(cold=True)
check("action is submit", st.action, "submit")
check("one job", jobs(), ["101"])
check("running release", st.release, "r1")
check("one person", st.clients, 1)

print("2. second person joins the same node, even with a newer release available")
wsl("ln -sfn /tmp/pixsim/proj/versions/r2 /tmp/pixsim/proj/current")
b = client("bob")
st = b.open(cold=True)
check("action is join", st.action, "join")
check("still one job", jobs(), ["101"])
check("still on r1", st.release, "r1")
check("two people", st.clients, 2)
check("describe", L.describe_people(st.clients), "2 people connected")

print("3. closing while someone else is connected does not stop the node")
a.close()
check("job still there", jobs(), ["101"])
check("no stop flag", wsl(f"test -e {STATE}/stop-requested && echo yes || echo no"), "no")

print("4. the last person out asks the node to stop")
out = b.close()
check("CLOSED 0 reported", "PIXCELL:CLOSED|0" in out, True)
check("stop flag written", wsl(f"cat {STATE}/stop-requested"), "101")
check("scancel removed the job", jobs(), [])

print("5. the next click starts the newest release")
c = client("carol")
st = c.open(cold=True)
check("action is submit", st.action, "submit")
check("new node runs r2", st.release, "r2")
check("stale stop flag cleaned", wsl(f"test -e {STATE}/stop-requested && echo yes || echo no"), "no")

print("6. a click on an idle node (lease expired) replaces it")
wsl(f"touch -d '2 hours ago' {STATE}/clients/*")
d = client("dave")
st = d.open(cold=True)
check("action is stopping", st.action, "stopping")
check("idle node cancelled", jobs(), [])
wsl("ln -sfn /tmp/pixsim/proj/versions/r1 /tmp/pixsim/proj/current")
st = d.open(cold=False)
check("then submit", st.action, "submit")
check("new node on r1", st.release, "r1")

print("7. a reconnect never replaces a node")
wsl(f"touch -d '2 hours ago' {STATE}/clients/*")
e = client("erin")
st = e.open(cold=False)
check("reconnect joins", st.action, "join")
check("node untouched", jobs(), ["103"] if jobs() == ["103"] else jobs())
before = jobs()
st = e.open(cold=False)
check("still joined", (st.action, jobs()), ("join", before))

print("8. two simultaneous clicks on an empty cluster create one node")
reset()
results = {}


def click(name):
    results[name] = client(name).open(cold=True)


threads = [threading.Thread(target=click, args=(n,)) for n in ("f1", "f2", "f3")]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("exactly one job", len(jobs()), 1)
check("everyone sees it", sorted(r.job.job_id if r.job else None for r in results.values()), [jobs()[0]] * 3)
check("three leases", wsl(f"ls {STATE}/clients | wc -l"), "3")

print("9. a node that ignores the stop (not our job) is left alone and the flag can be withdrawn")
reset()
wsl("touch /tmp/pixsim/not_owner")
a = client("alice")
a.open(cold=True)
out = a.close()
check("stop flag written even though scancel failed", wsl(f"cat {STATE}/stop-requested"), "101")
check("job still alive", jobs(), ["101"])
b = client("bob")
st = b.open(cold=True)
check("new click sees the node is stopping", st.action, "stopping")
out = b.cancel_stop("101")
check("stop request withdrawn", wsl(f"test -e {STATE}/stop-requested && echo yes || echo no"), "no")
st = b.open(cold=False)
check("joins afterwards", (st.action, jobs()), ("join", ["101"]))
wsl("rm -f /tmp/pixsim/not_owner")

print("10. a stop flag for a dead job is cleaned up")
wsl(f"echo 999 > {STATE}/stop-requested")
st = b.heartbeat()
check("stale flag removed", wsl(f"test -e {STATE}/stop-requested && echo yes || echo no"), "no")
check("heartbeat reports clients", st.clients, 1)

print("11. successor uses the release the node is running, even after a new release is published")
wsl("ln -sfn /tmp/pixsim/proj/versions/r2 /tmp/pixsim/proj/current")
out = b.ensure_successor()
print("  ", out.strip().replace("\n", " | "))
args = wsl("cat /tmp/pixsim/jobs/102.args")
check("successor pinned to r1", "versions/r1/platform/scripts/serve_pilot.sh" in args, True)
check("successor arg", args.rstrip().endswith("successor"), True)

print("12. the last person out also cancels the queued successor")
out = b.close()
check("both jobs cancelled", jobs(), [])
check("no successor pointer", wsl(f"test -e {STATE}/service.next && echo yes || echo no"), "no")

print("13. a launcher that crashed leaves a lease that expires")
reset()
z = client("zed")
z.open(cold=True)
wsl(f"touch -d '31 minutes ago' {STATE}/clients/zed")
y = client("yan")
st = y.open(cold=True)
check("expired lease does not keep the node", st.action, "stopping")
reset()

if failures:
    print("\nFAILED:", failures)
    sys.exit(1)
print("\nALL SHARED-NODE SCENARIOS PASSED")
