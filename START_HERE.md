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
