# Open the app with PixCell.exe

`PixCell.exe` is a small Windows launcher. It contains no backend: the server
keeps running on a cluster compute node.

Double-click **PixCell** and it will:

1. find your running Slurm node, or request a new one automatically;
2. open an SSH tunnel to it and sign you in with a one-time grant;
3. open the app in its own window (Edge or Chrome app mode).

It stays connected until you close the app window. It restarts the tunnel after
network drops or sleep, stops Windows from idling to sleep while open, and keeps
a successor Slurm job queued behind the current node so the app carries on when
the node's time limit ends.

## Live vs Development

| App | Opens | Code | Data / leases | Port |
|---|---|---|---|---|
| **PixCell.exe** | Live lab app | `current/` → `main/` | `data/` + `data/runtime/` | 18780 |
| **PixCellDevLauncher.exe** | Staging build | `development/` | `development/staging/` + its `runtime/` | 18781 |

Both are real clickable executables (same program; Development mode is selected
from the exe name). They can run at the same time (separate mutex, AppData
profile, and cluster node). Development settings live under
`%APPDATA%\PixCellDev\`.

## One shared node, one version

Every open launcher keeps a lease file under the mode's runtime `clients/`
folder on the cluster (`data/runtime/clients/` for live), refreshed every
`heartbeat_seconds` (120). A lease counts for `grace_minutes` (30) after its
last refresh, so a crashed launcher stops counting after that.

- Someone else has the same mode open: your click joins their node (same version).
  The window shows how many people are connected and the release name.
- Nobody else has that mode open: your click stops the running node and starts a
  new one from `current` (live) or `development` (Development).
- Closing the app removes your lease. If you were the last one, the node is
  asked to stop (a `stop-requested` file that the watchdog in `serve_pilot.sh`
  obeys, plus `scancel` when you own the job) and a queued successor is cancelled.
- A reconnect after a network drop or sleep never replaces a node.
- The queued successor uses the same release as the running node and exits at
  once if nobody has the app open when it starts.

If an old node (without the watchdog) cannot be stopped by you, the launcher
waits about 2.5 minutes, withdraws the stop request and joins it with a warning.

## Build

```powershell
.\build.ps1
```

Output: `dist\PixCell.exe`. Needs Python with tkinter. Optional: put
`pixcell.ico` next to the script for a custom icon.

## First run

It asks once for your SSH host (the name in `ssh <host>`). That ssh login must
work without prompts (key or ssh-agent). Settings live in
`%APPDATA%\PixCell\launcher.json`, logs in `%APPDATA%\PixCell\launcher.log`.

Settings: `ssh_host`, `project_dir`, `port` (default 18780), `open_path`,
`job_time` (`auto` = longest the partition allows, capped at 3 days),
`keep_awake`, `keep_successor`, `grace_minutes` (30), `heartbeat_seconds` (120).

## Options

```text
PixCell.exe                              live (current + data)
PixCellDevLauncher.exe                   Development (development + staging)
PixCell.exe --path /stacks/<id>/cascade  open a specific page (use in a shortcut)
PixCell.exe --host my-cluster            set and save the SSH host
python pixcell_launcher.py --status      print live node status and exit
python pixcell_launcher.py --dev --status
```

## Tests

```powershell
python -m unittest discover -s tests
```

`tests\sim` holds a fake cluster for WSL (fake `squeue`/`sbatch`/`scontrol`/`scancel`,
a stand-in `ssh`, the real `start_pilot.sh` and `serve_pilot.sh`) that exercises
the real node, tunnel, lease, successor and shutdown logic without the real
cluster: run `tests\sim\setup.sh` in WSL, then
`python tests\sim\scenario_shared.py` (joins, replacements, races, expiry),
`python tests\sim\scenario.py` or `python tests\sim\run_app_sim.py`. The
watchdog test runs in WSL: `tr -d '\r' < tests/sim/test_watchdog.sh | bash`.
