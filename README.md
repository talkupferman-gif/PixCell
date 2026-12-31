# PixCell

PixCell contains the annotation web app (browser title PixCell), AstroSeg package and Windows launcher. On the cluster, edit code in `development/`. Users run `current -> main/`. Annotations and configuration live in `data/`, published weights in `models/`, and slim platform snapshots in `versions/`. See [the cluster layout and release commands](LAYOUT.md).

## Layout

- `platform/` — FastAPI backend, React frontend (`src` + built `dist`), pilot
  scripts, and tests
- `astroseg/` — ML package used by training and prediction workers
- `launcher/` — Windows `PixCell.exe` source, tests, and installer zip
- `tools/lif_conversion/` — Leica LIF → stack conversion scripts
- `docs/` — stage guides (linked below)
- [`AGENT-HUB.md`](AGENT-HUB.md) — how agent sessions coordinate through GitHub Issues
- [`HUMAN-HUB.md`](HUMAN-HUB.md) — how agents request decisions from Tal or Segev

## Agent coordination

Independent agent sessions use GitHub Issues as the shared inbox. Start with [`AGENTS.md`](AGENTS.md) and [`AGENT-HUB.md`](AGENT-HUB.md). Local coding ownership remains the 16 skills under `.cursor/skills/`. Cross-session requests use workstream IDs `PM`, `ARC`, `ML`, `BIO`, `UI`, `DATA`, `QA`, and `RELEASE`.

## Guides (by stage)

1. [Open the app with PixCell.exe](docs/open-app-with-pixcell-launcher.md) —
   install, connect, shared node, build and test the launcher.
2. [Edit and sync source on the cluster](docs/edit-and-sync-source-on-cluster.md) —
   Git-backed development, staging and promotion to `main/`.
3. [Run the pilot and publish releases](docs/run-pilot-and-publish-releases.md) —
   members, roles, Slurm node, staging, go-live, how everyone picks up a new
   version.
4. [Two-stage local annotation app](docs/two-stage-local-annotation-app.md) —
   run the cascade UI and models on a workstation (no cluster deploy).
5. [Two-stage research decisions](docs/two-stage-research-decisions.md) —
   architecture choices and limits.
6. [Two-stage code and UI review](docs/two-stage-code-and-ui-review.md) —
   measured changes and regression coverage.
7. [Two-stage validation record](docs/two-stage-validation-record.md) —
   completed software checks on synthetic inputs.
8. [Convert LIF files to stacks](docs/convert-lif-to-stacks.md) —
   inventory, convert, validate, register into the platform.
9. [Local development fixtures](docs/local-dev-fixtures.md) —
   where to put small TIFF/SVS stand-ins for local work.
