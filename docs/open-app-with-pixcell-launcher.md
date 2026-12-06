# Open the app with PixCell.exe

**Who this is for:** anyone who annotates on the live cluster pilot from Windows.

`PixCell.exe` is a small Windows launcher. It has no backend of its own: the
server runs on an ELSC compute node. Double-click it and it will find (or start)
that node, open an SSH tunnel, sign you in with a one-time grant, and open the
app in Edge or Chrome app mode.

Related: [run the pilot and publish releases](run-pilot-and-publish-releases.md).

## Prerequisites

- University network or VPN so `ssh` to the cluster works.
- An SSH host alias that logs in **without a password prompt** (key or
  ssh-agent). The lab alias is usually `elsc`.
- The installer zip (or a Desktop / Start-menu shortcut from a previous
  install).

PixCell does **not** ask for an SSH password. If `ssh elsc` prompts for a
password, fix your key setup first.

## Install

1. Unzip `PixCell-Installer.zip` somewhere convenient.
2. Run `Install-PixCell.cmd` (or `Install-PixCell.ps1`). It copies the exe to
   `%LOCALAPPDATA%\Programs\PixCell\`, saves your SSH host, checks cluster
   login, and adds Desktop / Start-menu shortcuts.
3. When asked for the SSH host, use the name you type after `ssh` (default
   `elsc`).

Settings live in `%APPDATA%\PixCell\launcher.json`. Logs:
`%APPDATA%\PixCell\launcher.log`.

### Windows Defender

Unsigned builds are sometimes quarantined as “potentially unwanted software.”
If the app will not start, open **Windows Security → Virus & threat protection →
Protection history**, allow/restore `PixCell.exe`, then try again.

## Day-to-day use

1. Double-click **PixCell** (or the Desktop shortcut).
2. Wait while it checks the cluster, joins or starts a node, and opens the
   browser window.
3. Work as usual. Keep the launcher window open; closing the app window ends
   your session.
4. The launcher restarts the tunnel after network drops or sleep, and can keep
   a successor Slurm job queued so work continues when the node’s time limit
   ends.

Useful options:

```text
PixCell.exe --host elsc                 set and save the SSH host
PixCell.exe --path /stacks/<id>/cascade open a specific page (shortcut)
```

From source (maintainers): `python pixcell_launcher.py --status`.

## One shared node, one version

Every open launcher keeps a lease file in `runtimes/live/clients/` on the
cluster, refreshed every `heartbeat_seconds` (120). A lease still counts for
`grace_minutes` (30) after its last refresh, so a crashed launcher stops
counting after that.

- Someone else has the app open → your click **joins** their node (same release).
  The window shows how many people are connected and the release name.
- Nobody else has it open → your click stops any leftover node and starts a new
  one from `current`, so a newly linked release is picked up.
- Closing the app removes your lease. If you were last, the node is asked to
  stop (`stop-requested` + watchdog in `serve_pilot.sh`, and `scancel` when you
  own the job). A queued successor is cancelled.
- A reconnect after network drop or sleep **never** replaces a node.
- The queued successor uses the same release as the running node and exits
  immediately if nobody has the app open when it starts.

If an old node (without the watchdog) cannot be stopped by you, the launcher
waits about 2.5 minutes, withdraws the stop request, and joins it with a
warning.

Optional settings in `launcher.json`: `project_dir`, `port` (default 18780),
`open_path`, `job_time` (`auto` = longest the partition allows, capped at 3
days), `keep_awake`, `keep_successor`, `grace_minutes`, `heartbeat_seconds`.

## Developers

### Build

From `launcher/`:

```powershell
.\build.ps1
```

Output: `dist\PixCell.exe`. Needs Python with tkinter. Optional: put
`pixcell.ico` next to the script for a custom icon. Package the installer zip
with the scripts beside the exe (`Install-PixCell.ps1`, README, etc.).

### Tests

```powershell
python -m unittest discover -s tests
```

`tests\sim` is a fake cluster for WSL (fake `squeue` / `sbatch` / `ssh`, real
`start_pilot.sh` and `serve_pilot.sh`). It exercises node, tunnel, lease,
successor, and shutdown logic without the real cluster:

1. Run `tests\sim\setup.sh` in WSL.
2. `python tests\sim\scenario_shared.py` (joins, replacements, races, expiry).
3. `python tests\sim\scenario.py` or `python tests\sim\run_app_sim.py`.
4. Watchdog: `tr -d '\r' < tests/sim/test_watchdog.sh | bash`.
