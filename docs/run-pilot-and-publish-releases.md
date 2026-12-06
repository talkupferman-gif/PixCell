# Run the app and publish releases

**Who this is for:** lab admins who manage users, staging, and go-live on the
ELSC cluster.

How the live app runs, who can use it, and how people pick up a new code
release. To open the app from Windows, prefer
[open-app-with-pixcell-launcher.md](open-app-with-pixcell-launcher.md). To sync
source before a release, see
[edit-and-sync-source-on-cluster.md](edit-and-sync-source-on-cluster.md).

Managed staging, verification, activation, and stack history are documented in
[cluster-release-and-stack-history.md](cluster-release-and-stack-history.md).

## Overview

| Path | Role |
|---|---|
| `…/Project_Annotation_Platform/current` | Symlink to the live code under `versions/` |
| `…/runtimes/live/` | Database, config, uploads, leases, service logs |
| `…/models/` | Detector / model weights (`detector_model_root`) |

A single CPU Slurm allocation serves the browser app, API, and collaboration
socket on the same origin (port **18780** by default).

The slide listed under **Lab SVS pilot** is a single plane. Synthetic software
test projects let you try the focal plane slider, cross-plane editing,
snapshots, and dataset export. Their labels are software test fixtures. For
real training, prepare reviewed snapshots from independent donors, verify
acquisition metadata, and select the dataset on the Jobs page.

## Members and roles

### Add a colleague

Sign in to the cluster with an interactive SSH session:

```bash
cd /ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform
export ANNOTATOR_CONFIG="$PWD/runtimes/live/config.yaml"
current/venv/bin/python current/platform/scripts/add_pilot_member.py lab-user --project "Lab SVS pilot"
```

Replace `lab-user` with their app username. The command prompts for an initial
password and grants editor access. Repeat `--project` for more projects. Pass
`--role admin` for project-admin powers.

Normal users should open the app with **PixCell.exe**. Manual tunnel (fallback
only):

```bash
ssh -N -L 127.0.0.1:18780:COMPUTE_NODE:18780 YOUR_CLUSTER_LOGIN
```

Find `COMPUTE_NODE` with:

```bash
squeue -j "$(cat runtimes/live/service.job)" -o "%i %T %N"
```

### Roles

- **Editors** — boxes, masks, completing tiles and cells, grades, proposal review.
- **Project owners / admins** — also project settings, stacks, cell-folder import,
  freeze datasets, start/cancel training, prediction, and detector jobs.
- **Site administrators** — every project; browse cluster folders; create
  projects and accounts. The bootstrap `admin` account is always one. Add others
  in `runtimes/live/config.yaml`:

```yaml
auth:
  site_admins: [segev.munitz, tal.kupferman]
```

They receive the admin role in every project when the service starts, when a
project is created, and when `add_pilot_member.py` runs.

The service refuses to start while `app.secret_key` or
`auth.bootstrap_admin_password` is still `change-me`. For a throwaway **local**
test only, set `ANNOTATOR_ALLOW_INSECURE_DEFAULTS=1`.

## Day-to-day node

Prefer PixCell.exe: it reuses the running CPU allocation or submits a new one,
opens the tunnel, and manages leases. Closing the last launcher stops the node;
annotation data stays under `runtimes/live/`.

Service log: `runtimes/live/service-JOB_ID.log`. Export jobs use `elscn.q`;
training and prediction use an A100 on `gpu.q`. Check the Jobs page and Slurm
accounting for status.

## Releasing a new version

Each release lives in `versions/NAME` and `current` points to the live release.
A staged release becomes current when the old service has stopped and a new
live session starts. The backend and frontend use the same release for the
lifetime of that service allocation.

To prepare a candidate, verify it on Slurm, queue activation, and work with
stack history, follow
[Cluster release and stack history operations](cluster-release-and-stack-history.md).

## How people pick up a new version

Everyone with the app open shares one node, so they all run the same release.
Each `PixCell.exe` keeps a lease in `runtimes/live/clients/` (touched every two
minutes); a lease counts as open for 30 minutes after its last touch.

- Click while someone else is open → join their node (whatever `current` was when
  that node started). Reconnects never replace a node.
- Click when nobody else is open → stop the old node and start from `current`.
  Same when the last person closes.
- Stop uses `runtimes/live/stop-requested`; `serve_pilot.sh` watchdog (every
  10 s) shuts the server down even if the clicker does not own the Slurm job.
  Releases must include that watchdog script, or remote stop will not work.
- The queued successor runs the **same** release as the running node and exits
  if nobody is open when it starts, so a time-limit handover does not switch
  versions under people who are working.

After activation, tell people to close and reopen PixCell so a cold start picks
up the new `current`.

## HTTPS note

This deployment uses an SSH tunnel for access. A shared browser URL needs the
lab’s HTTPS proxy and an approved service host.
