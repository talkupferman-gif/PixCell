# Cluster release and stack history operations

The cluster project is `/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`.
The Windows launcher opens the single lab service using `current` and
`runtimes/live`. The live database is `runtimes/live/annotator.db`. The
scientific files are under `runtimes/live/storage`, `models`, and the existing
source directories. Staging and preview use separate Slurm allocations and
SQLite databases.

## Baseline after the folder move

The release before the history rollout was `2026-12-03_173643-pixcell-0ba1871`.
The December 6 production rollout promoted `2026-12-06-pixcell-history-8e2318-qa1`.
GitHub revision `8e2318a635cb5b7780c760feca20d62546eac5ad` includes the cluster
launcher state path and nested LIF paths. The former installer embedded the old
`.pilot` path. Build and package the executable from the same launcher source
you intend users to run. Install the rebuilt ZIP on each workstation.

The path repair audits absolute catalog paths and structured operational payloads.
Run its default dry run first from the candidate release. Before applying, verify
the mappings and coordinate a window with the lab after the service and
data-writing workers have stopped. Use a fresh backup path.

```sh
release=/absolute/path/to/the/candidate
python3 "$release/platform/scripts/repair_cluster_paths.py" "$PWD"
python3 "$release/platform/scripts/repair_cluster_paths.py" "$PWD" --apply \
  --backup "$PWD/runtimes/live/backups/annotator-before-path-repair.db"
python3 "$release/platform/scripts/repair_cluster_paths.py" "$PWD"
```

A second dry run should report no changes. Existing training exports and snapshot
manifests have independent provenance. Inspect operational paths inside them
before reusing an archived export.

## Stage and activate a release

Prepare the release under `versions/RELEASE` with Linux line endings and the
built frontend. Reproduce the deployed virtual environment, including
`pyvenv.cfg` and its release-local `lib/python3.11/site-packages`. The wrapper
and its interpreter symlink alone omit packages the app needs. Copy the
environment on a Slurm compute node and verify the wrapper imports the
candidate source. Use a fresh
`runtimes/staging/RELEASE` directory and submit
`platform/scripts/verify_release_on_cluster.py PROJECT RELEASE_DIRECTORY STAGING_DIRECTORY`
with the candidate Python wrapper in Slurm. Review the job log before preparing
a `release.json` with the release name, Git commit, frontend digest, interpreter
identity, schema compatibility evidence and `"staging_verified": true`.

Install the versioned `release_control.py` at `runtimes/live/release-control.py`
with lab-group access under the service lock, then stage the candidate.

```sh
flock runtimes/live/service.lock python3 runtimes/live/release-control.py "$PWD" stage RELEASE
```

For the first managed deployment only, run the following after all clients and
live jobs have stopped. The older startup script predates the controller.

```sh
flock runtimes/live/service.lock python3 runtimes/live/release-control.py "$PWD" bootstrap
```

For subsequent updates, the next start after the old service and its clients
close selects the candidate.
The job checks its own release identity before adding the release to the list of
successful activations. If a trial job exits before readiness, the next startup
selects the last successful release. Inspect
`runtimes/live/release-history.json`, Slurm state, and the service log when a
candidate fails. Keep the previous code compatible with the live SQLite schema.

The ledger retains the last six successful releases. After auditing runtime,
worker and other dependency references, the operator can move retired releases
out of `versions` with the `retire` action under the same lock. It uses
`_trash/pixcell-retired` so recovery remains possible.

## Editor and preview workflows

**Save stack** and **Ctrl+S** checkpoint the shared stack. The latest save and
five previous saves are available under **Version history**. **Undo**, **Redo**,
**Ctrl+Z**, and **Ctrl+Y** use the current editor's ten recent actions. An explicit
save preserves this action history. Restoring an entire saved version refreshes
connected views and starts a fresh action history for the stack.

**PixCell Preview** requests an older release in a private runtime. Its data
capture is fixed when the allocation starts. The preview uses Bubblewrap on the
compute node and blocks state-changing HTTP requests. If Bubblewrap cannot start
or the historical app cannot open the captured catalog, inspect the preview log
and leave the live service running.

From the launcher folder, the optional packaging utility can preserve the
installer scripts and add the preview shortcut.

```powershell
python package_installer.py PixCell-Installer.zip dist/PixCell.exe PixCell-Installer-New.zip cluster-history-preview-20261206-healthfix
```
