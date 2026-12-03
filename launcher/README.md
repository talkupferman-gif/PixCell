# PixCell launcher

`PixCell.exe` is a small Windows launcher. It contains no backend: the server
keeps running on a cluster compute node.

Double-click it and it will:

1. find your running Slurm node, or request a new one automatically;
2. open an SSH tunnel to it and sign you in with a one-time grant;
3. open the app in its own window (Edge or Chrome app mode).

It stays connected until you close the app window. It restarts the tunnel after
network drops or sleep, stops Windows from idling to sleep while open, and keeps
a successor Slurm job queued behind the current node so the app carries on when
the node's time limit ends. On exit the tunnel is closed and a still-pending
successor is cancelled; the running node is left for the next click.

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
`keep_awake`, `keep_successor`.

## Options

```text
PixCell.exe --path /stacks/<id>/cascade   open a specific page (use in a shortcut)
PixCell.exe --host my-cluster             set and save the SSH host
python pixcell_launcher.py --status       print node status and exit (from source)
```

## Tests

```powershell
python -m unittest discover -s tests
```

`tests\sim` holds a fake cluster for WSL (fake `squeue`/`sbatch`, a stand-in
`ssh`) that exercises the real node, tunnel, successor and shutdown logic
without the real cluster: run `tests\sim\setup.sh` in WSL, then
`python tests\sim\scenario.py` or `python tests\sim\run_app_sim.py`.
