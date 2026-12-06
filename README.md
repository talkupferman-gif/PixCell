# PixCell

Source of truth for the AstroSeg annotation pilot: web app, ML package, and
Windows one-click launcher. Deploy copies of this tree to the ELSC cluster under
`Project_Annotation_Platform/.releases/`; the live app is whatever `current`
points at there. Runtime data (database, uploads, models in use) stays in
`.pilot` on the cluster and is not in this repo.

## Layout

- `platform/` — FastAPI backend, React frontend (`src` + built `dist`), pilot
  scripts, and tests
- `astroseg/` — ML package used by training and prediction workers
- `launcher/` — Windows `PixCell.exe` source, tests, and installer zip
- `docs/`, `START_HERE.md`, `TWO_STAGE.md` — cluster and product docs

## Cluster

The cluster project directory is
`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`. Inside it,
`main/` is the shared checkout and `platform.git/` is the Git remote. The
`current/` link selects the production release. Check its target before
deploying. See [START_HERE.md](START_HERE.md) for releasing a new version and
how open launchers share one node. The launcher README is in
[launcher/README.md](launcher/README.md).

### Edit and synchronize

From your workstation, substitute your ELSC username and clone once.

```bash
git clone YOUR_ELSC_USERNAME@loginserver.elsc.huji.ac.il:/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/platform.git
```

Use your own clone for edits. Pull with `git pull --ff-only`, commit your changes and push to `main`. From the cluster project directory, run `git -C main pull --ff-only` to update the shared checkout. If it reports local changes or divergent commits, reconcile them before deploying.

If Git reports “dubious ownership” for the lab repository, verify its path and group first. Then run these commands under your own account on the cluster, from the cluster project directory. They trust only the two shared repositories.

```bash
git config --global --add safe.directory "$(realpath platform.git)"
git config --global --add safe.directory "$(realpath main)"
```

### Open the running pilot

In the cluster project directory, read the job and compute node:

```bash
squeue -j "$(cat .pilot/service.job)" -h -o '%T %N'
```

For a running job, substitute its node and your ELSC username below. Keep this terminal open on your workstation and open http://127.0.0.1:18780/login in your browser. Use your own application account.

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18780:COMPUTE_NODE:18780 YOUR_ELSC_USERNAME@loginserver.elsc.huji.ac.il
```

The production launcher is `bash current/platform/scripts/start_pilot.sh` in the cluster project directory. The scripts named `open_stage1_staging` and `staging_whole_plane` target the separate bulk-detector staging instance. Or use the Windows `PixCell.exe` from `launcher/`.

### Earlier versions and runtime dependencies

The cluster folder `other_versions/` indexes earlier release and development directories using symbolic links. Their original locations still serve existing jobs and runtime dependencies. In particular, the shared checkout uses the Python environment in `.releases/2026-11-12-r1`; the frontend build uses the Node installation in `.releases/stage1-detectors-20261129-r1/validation`. Keep both available. The live configuration, database and annotation storage are under `.pilot/`. Git synchronizes source. It does not transfer those records.
