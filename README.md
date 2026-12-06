# PixCell

PixCell is the lab’s app for **astrocyte and microglia** annotation and
segmentation: a FastAPI + React web app, the `astroseg` ML package, and a
Windows one-click launcher (`PixCell.exe`).

**GitHub `main` is the source of truth for code.** You edit and push here, then
deploy a dated copy onto the ELSC cluster. Live annotation data never lives in
this repo.

## Cluster mental model

Project root on the cluster:

`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`

```text
versions/NAME/     code snapshots (platform, astroseg, scripts)
current → …        which snapshot the live app runs
runtimes/live/     database, config, uploads, leases, service logs
runtimes/staging*/ throwaway copies for testing a release
models/            downloaded detector / model weights
lif/               LIF conversion env, sandbox, and converted stacks
```

Everyone who has the app open shares one Slurm CPU node. Closing the last
launcher stops that node; the next open starts again from whatever `current`
points to.

## Who starts where

| You want to… | Start here |
|---|---|
| Open the live app from Windows | [Guide 1 — PixCell.exe](docs/open-app-with-pixcell-launcher.md) |
| Change code and get it onto the cluster | [Guide 2 — edit and sync](docs/edit-and-sync-source-on-cluster.md) |
| Add users, day-to-day ops, how versions roll out | [Guide 3 — run and publish](docs/run-pilot-and-publish-releases.md) |
| Managed staging / activate / stack history | [Cluster release ops](docs/cluster-release-and-stack-history.md) |
| Run / understand two-stage cascade locally | [Guides 5–8](docs/two-stage-local-annotation-app.md) |
| Convert Leica LIF files to stacks | [Guide 9](docs/convert-lif-to-stacks.md) |
| Drop small TIFF/SVS stand-ins for local work | [Guide 10](docs/local-dev-fixtures.md) |

## Repo layout

- `platform/` — FastAPI backend, React frontend (`frontend/src` + built `dist`),
  cluster scripts, and tests
- `astroseg/` — ML package used by training and prediction workers (including
  `astroseg.cascade`)
- `launcher/` — Windows `PixCell.exe` source, tests, and installer packaging
- `tools/lif_conversion/` — Leica LIF → stack conversion scripts
- `docs/` — the stage guides below

## Guides

1. [Open the app with PixCell.exe](docs/open-app-with-pixcell-launcher.md) —
   install the launcher, connect over SSH, share one node safely; build and test
   if you maintain the exe.
2. [Edit and sync source on the cluster](docs/edit-and-sync-source-on-cluster.md) —
   pull/push on GitHub, deploy a copy under `versions/`, point `current`.
3. [Run the app and publish releases](docs/run-pilot-and-publish-releases.md) —
   members and roles, day-to-day node, how everyone picks up a new version.
4. [Cluster release and stack history](docs/cluster-release-and-stack-history.md) —
   prepare, verify on Slurm, activate a release, path repair, stack history.
5. [Two-stage local annotation app](docs/two-stage-local-annotation-app.md) —
   run the cascade UI and models from this monorepo on a workstation.
6. [Two-stage research decisions](docs/two-stage-research-decisions.md) —
   architecture choices and scientific limits.
7. [Two-stage code and UI review](docs/two-stage-code-and-ui-review.md) —
   measured changes and regression coverage (Nov 2026).
8. [Two-stage validation record](docs/two-stage-validation-record.md) —
   completed software checks on synthetic inputs (not biological accuracy).
9. [Convert LIF files to stacks](docs/convert-lif-to-stacks.md) —
   inventory, convert, validate, register into the platform (`lif/` on cluster).
10. [Local development fixtures](docs/local-dev-fixtures.md) —
    where small TIFF/SVS stand-ins go and how `permitted_roots` works.
