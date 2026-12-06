# Local development fixtures

**Who this is for:** developers who need small images on disk without copying
lab SVS/LIF trees into git.

## Where they go

Place small TIFF/SVS stand-ins under:

`platform/data/fixtures/`

The example config (`platform/configs/config.example.yaml`) lists that directory
in `source.permitted_roots`, so the browser may register folders only under
allowed roots (enforced server-side).

## How to use them

1. Copy `platform/configs/config.example.yaml` → `platform/configs/config.yaml`.
2. Keep `./data/fixtures` (or an absolute path to it) in `source.permitted_roots`.
3. Start the local app as in
   [two-stage-local-annotation-app.md](two-stage-local-annotation-app.md).
4. In the UI, register a project/stack whose source folder sits under that root.

## What not to do

- Do **not** commit giant slides or real donor data into this repo.
- On the cluster, set `source.permitted_roots` in `runtimes/live/config.yaml` (or
  staging) to the real data folders; leave fixtures for workstation work.
- LIF conversion output belongs under `lif/lif_converted/` on the cluster—see
  [convert-lif-to-stacks.md](convert-lif-to-stacks.md)—not under `fixtures/`.
