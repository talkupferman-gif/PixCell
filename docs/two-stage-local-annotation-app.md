# Two-stage local annotation app

**Who this is for:** developers exercising the cascade (two-stage) detector +
segmenter and its browser UI from this PixCell monorepo, without touching the
cluster.

The cascade models live in `astroseg/src/astroseg/cascade/`. The browser app and
API live in `platform/`. This extends the cluster-oriented annotator; older
desktop tools are out of scope here. Existing single-stage models and the
ordinary annotation workspace remain available.

No real trained biological weights ship with this guide. See
[research decisions](two-stage-research-decisions.md) for architecture and
limits, [validation record](two-stage-validation-record.md) for synthetic
checks, and [code/UI review](two-stage-code-and-ui-review.md) for measured
local improvements.

## Layout in this repo

| Piece | Path |
|---|---|
| Cascade package | `astroseg/src/astroseg/cascade/` |
| Cascade CLI | `python -m astroseg.cascade …` |
| Platform API | `platform/backend/annotator_platform/api/cascade.py` (+ `cascade_review.py`) |
| Cascade worker | `platform/backend/annotator_platform/workers/cascade_worker.py` |
| UI | `platform/frontend/src/pages/CascadePage.tsx` (and related box/tile pages) |
| Tests | `astroseg/tests/test_cascade.py`, `platform/tests/test_cascade_api.py` |
| Example config | `platform/configs/config.example.yaml` |
| Small image stand-ins | `platform/data/fixtures/` — see [local-dev-fixtures.md](local-dev-fixtures.md) |

## Run the platform locally

From a workstation clone of PixCell (PowerShell or bash). Use a virtualenv you
control.

1. **Install packages (editable):**

```powershell
# from repo root
python -m pip install -e "./astroseg[dev]"
python -m pip install -e "./platform/backend[dev]"
```

Adjust extras to match the package metadata in each tree if your environment
differs.

2. **Build the frontend:**

```powershell
Set-Location platform/frontend
npm.cmd ci
npm.cmd run build
Set-Location ../..
```

3. **Config:** copy `platform/configs/config.example.yaml` to
   `platform/configs/config.yaml`. Set a real `app.secret_key` and
   `auth.bootstrap_admin_password` (not `change-me`), or for a throwaway machine
   only export `ANNOTATOR_ALLOW_INSECURE_DEFAULTS=1`. Point
   `astroseg.package_path` at this repo’s `astroseg` folder, keep
   `scheduler.adapter: local`, and keep `source.permitted_roots` including
   `./data/fixtures` (paths are relative to the config’s working directory—
   usually `platform/` when you start the app there).

4. **Start the API** (serves the built frontend when `frontend_dist` / static
   wiring matches your config):

```powershell
$env:ANNOTATOR_CONFIG = (Resolve-Path platform/configs/config.yaml).Path
$env:PYTHONPATH = (Resolve-Path platform/backend).Path + ";" + (Resolve-Path astroseg/src).Path
Set-Location platform
python -m annotator_platform --host 127.0.0.1 --port 8080
```

Open **http://127.0.0.1:8080** and sign in with the bootstrap admin user from
your config. Stop with Ctrl+C. Data lands under the `storage.root` and database
URL you set (defaults in the example use `./var/…` under `platform/`).

### Throwaway browser-test server

For an isolated temp DB and synthetic planes (no lasting lab data):

```powershell
$env:PYTHONPATH = (Resolve-Path platform/backend).Path + ";" + (Resolve-Path astroseg/src).Path
Set-Location platform
python scripts/e2e_server.py --info frontend/.e2e/fixture.json --port 18080
```

See the script docstring for the fixture JSON it writes.

### Real local SVS files

Add the folder to `source.permitted_roots`, register stacks in the UI, and keep
lab slides **outside** the git tree. Windows SVS reading needs the OpenSlide
native library (`pip install openslide-bin` is one supported option). Original
files are read without rewriting them.

On a project page, open **Two-stage annotation & training** beside a stack.
Confirm plane order, set donor ID and split, leave spacing unknown if unknown,
and mark alignment reviewed only after you have verified or prealigned the
images. The browser does not register images for you.

## Annotation workflow

1. **WSI boxes:** choose a plane, draw a rectangle (two opposite corners), then
   mark the target cell/soma inside it. Rectangles may overlap. A new target
   creates an empty persistent cell identity. Choose an existing cell in “New
   box belongs to” when annotating that cell on another plane.
2. Mark regions that are fully annotated, known background, or uncertain.
   Unmarked tissue stays unlabeled. Grades use the established 1–5 meanings.
3. **Three-plane masks:** select a target box. Previous, center, and next planes
   show the same native field. Draw/erase, trace branches, or annotate the soma.
   Large boxes offer linked native-resolution crops.
4. Mark “Target fully annotated on this plane” only after reviewing all parts of
   that target. “Target absent” means reviewed absence. Shape edits invalidate
   earlier completeness. The ordinary workspace remains available for
   merge/split, uncertainty, and recovery.
5. Freeze a dataset from selected stacks. Use different real donors for train
   and validation. Test donors stay separate.
6. Select Model 1 or Model 2, a frozen dataset, train-from-scratch or a
   compatible parent checkpoint, and settings. Local config uses local
   subprocesses (`scheduler.adapter: local`).
7. Run either or both models. Review proposals (orange overlays) before they
   become labels. Acceptance does not certify whole-plane completeness.

Box edits use per-item optimistic versions; mask edits use the existing
operation/history system and a draft queue that retries after reconnect.

## Cascade CLI (models)

From an environment where `astroseg` is importable:

```powershell
python -m astroseg.cascade train-detector DATASET.json OUT_DIR --config configs/cascade_detector.json
python -m astroseg.cascade train-segmenter DATASET.json OUT_DIR --config configs/cascade_segmenter.json
python -m astroseg.cascade predict-stack DETECTOR.pt SEGMENTER.pt STACK.json OUT_DIR
python -m astroseg.cascade evaluate SEGMENTER.pt DATASET.json METRICS.json
```

Independent steps:

```text
python -m astroseg.cascade detect DETECTOR.pt STACK.json DETECTION_DIR
python -m astroseg.cascade extract STACK.json DETECTION_DIR/boxes.jsonl TRIPLET_DIR --size 512
python -m astroseg.cascade segment SEGMENTER.pt STACK.json DETECTION_DIR/boxes.jsonl SEGMENTATION_DIR
python -m astroseg.cascade reconcile SEGMENTATION_DIR --link-threshold VALIDATION_SELECTED_THRESHOLD
```

Without a validation-selected link threshold, associations stay review
proposals. Use `--init-from CHECKPOINT` to fine-tune; `--resume` with the same
output directory continues an interrupted run at an epoch boundary.

These commands are for software and pipeline exercise. Meaningful biology needs
exports from independently annotated real donors.

## Source map

- `astroseg/.../cascade/models.py` — detector and single-target volume network
- `io.py`, `data.py` — manifests, native crops, missing-plane validity, sampling
- `train.py`, `evaluate.py` — training, fine-tune, resume, pilot crop metrics
- `predict.py`, `export.py` — tiled detection, triplets, associations, masks
- `platform/.../api/cascade*.py` — datasets, jobs, proposal review
- `platform/frontend/src/pages/CascadePage.tsx` — annotation / training modes
- Tests listed in the layout table above

Cascade tables are created on app init; existing tables are not removed. Deploy
to the cluster only through the normal
[release guide](run-pilot-and-publish-releases.md) after you validate locally.
