# AstroSeg cluster pilot

The active release is linked at
`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/current`.
The pilot database, annotation files, models and private configuration live under
`.pilot` in the same project. A single CPU Slurm allocation serves the browser
app, API and collaboration socket on the same origin.

From PowerShell on the university network or VPN, run this from the local AstroSeg
directory:

```powershell
.\Start-AstroSegPilot.ps1
```

The launcher starts a local SSH tunnel and opens the browser. It uses the
pilot owner's SSH access to sign in as the existing app owner. To go directly to
the human astrocyte slide, run:

```powershell
.\Start-AstroSegPilot.ps1 -OpenPath '/stacks/0d9141d0-4fe0-428d-8429-902f137ab1d7/cascade'
```

The slide is also listed under **Lab SVS pilot**. The available real slide is a
single plane. The synthetic software test projects
let you try the focal plane slider, cross-plane editing, snapshots, and dataset
export. Their labels are software test fixtures. For actual training, prepare
reviewed snapshots from independent donors, verify the acquisition metadata,
and select the resulting dataset on the Jobs page.

## Add your lab colleague

Sign in to the cluster using an interactive SSH terminal, then run:

```bash
cd /ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform
export ANNOTATOR_CONFIG="$PWD/.pilot/config.yaml"
current/venv/bin/python current/platform/scripts/add_pilot_member.py lab-user --project "Lab SVS pilot"
```

Use their app username in place of `lab-user`. The command prompts for the
initial password and grants editor access to the specified project. Repeat
`--project` to grant access to other projects. They can tunnel through their own
login-server account to the same running compute node:

```bash
ssh -N -L 127.0.0.1:18780:COMPUTE_NODE:18780 YOUR_CLUSTER_LOGIN
```

The cluster owner can find `COMPUTE_NODE` with
`squeue -j "$(cat .pilot/service.job)" -o "%i %T %N"` from the project directory.

## Roles and administrators

Editors annotate: boxes, masks, completing tiles and cells, grades and proposal
review. Project owners and admins can also change project settings, add stacks,
import cell folders, freeze datasets, and start or cancel training, prediction
and detector jobs. Pass `--role admin` to `add_pilot_member.py` to grant this.

Site administrators manage every project, and they alone can browse cluster
folders, create projects and create accounts. The bootstrap `admin` account is
always one. Add the others to `.pilot/config.yaml`, using their app usernames:

```yaml
auth:
  site_admins: [segev.munitz, tal.kupferman]
```

They receive the admin role in every project when the service starts, when a
project is created, and when `add_pilot_member.py` runs.

The service refuses to start while `app.secret_key` or the first-run
`auth.bootstrap_admin_password` is still `change-me`. For a throwaway local test
only, set `ANNOTATOR_ALLOW_INSECURE_DEFAULTS=1`.

## Releasing a new version

Each version lives in its own `.releases/NAME` folder and `current` links to the
live one, so a new version never overwrites the previous one.

1. Unpack the new version into `.releases/NAME` with LF line endings (on Windows,
   `git -c core.autocrlf=false archive`), and make `platform/scripts/*.sh`
   executable. Copy the previous release's `venv/bin/python` wrapper and change
   its `PYTHONPATH` to `.releases/NAME`; it runs the shared interpreter in
   `.releases/2026-11-12-r1/venv`.
2. Back up the database, which is safe even while the service runs:
   `current/venv/bin/python -c "import sqlite3; sqlite3.connect('.pilot/annotator.db').backup(sqlite3.connect('.pilot/backups/annotator-DATE.db'))"`
3. Try it on a copy first. Create `.pilot-staging` with copies of `config.yaml`,
   `bind-host` if present, and the database backup. In that `config.yaml`:
   - point `database.url` at the copied database and `storage.root` at an empty
     or copied folder, so staging edits never reach live data;
   - point `app.frontend_dist` at `.releases/NAME`;
   - add `auth.site_admins`.

   `scheduler.python_env` and `astroseg.package_path` choose the code that
   training and prediction jobs run, which can be a different release; change
   them only when the new version changes the models.
   Write a free port such as `18781` into `.pilot-staging/port`, then submit it:
   `PILOT_STATE=.pilot-staging .releases/NAME/platform/scripts/start_pilot.sh`.
   Tunnel to that port, test, then `scancel "$(cat .pilot-staging/service.job)"`
   and close the tunnel.
4. Go live: back up `.pilot/config.yaml`, make the same changes in it, run
   `scancel "$(cat .pilot/service.job)"` and `ln -sfn "$PWD/.releases/NAME" current`,
   then start the pilot as usual.
5. To roll back, stop the job, restore the `.pilot/config.yaml` backup, link
   `current` to the previous release, and start again. The database schema is
   unchanged, so the previous release reads it as is.

### How people pick up a new version (PixCell.exe)

Everyone who has the app open at the same time shares one node, so they all run
the same release. Each running `PixCell.exe` keeps a small lease file in
`.pilot/clients/` (touched every two minutes); a lease counts as "open" for 30
minutes after its last touch.

- A click while someone else has the app open joins the running node, whatever
  `current` points to. Reconnects after a network drop or sleep never replace a node.
- A click when nobody else has the app open stops the running node and starts a
  new one from `current`, so a newly linked release is picked up by the next
  click. The same happens when the last person closes the app.
- A node is stopped by writing its job id into `.pilot/stop-requested`. The
  watchdog in `serve_pilot.sh` (checked every 10 seconds) sees it and stops the
  server, so the job ends even when the person who clicked is not the job owner.
  A node started from a release that predates the watchdog ignores the flag; the
  launcher then tries `scancel`, and after about 2.5 minutes joins the old node
  with a warning.
- The queued successor job runs the same release as the running node and ends
  immediately if nobody has the app open when it starts, so a handover at the
  time limit never switches versions under people who are working.

So to publish: unpack the release, link `current`, and tell people to close and
reopen the app. If you need to move everyone sooner, do step 4 above.
Releases must include the current `serve_pilot.sh`, or nodes cannot be stopped
remotely.

## Pilot operation

The launcher reuses the CPU allocation or submits a new eight-hour one
when it has ended. If the previous SSH tunnel still holds the local port after a
node change, launch with a different port, such as `-Port 18781`. The node accepts
connections from localhost and the lab SSH gateway. Closing the browser or
tunnel leaves the annotation data on the cluster.

Check the Jobs page for export and model job results. Export uses `elscn.q`,
and training and prediction use an A100 on `gpu.q`. Slurm accounting and worker
logs provide job status and errors. The pilot service log is
`.pilot/service-JOB_ID.log`. This deployment uses an SSH tunnel during testing.
A shared browser URL needs the lab's HTTPS proxy and an approved service host.
