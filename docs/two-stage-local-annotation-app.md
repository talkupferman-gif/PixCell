# Two-stage AstroSeg — local development release

The new models live in `src/astroseg/cascade/`. The browser app lives in `offline_release/platform/`. This extends the cluster-oriented browser CellAnnotator, not the separate legacy desktop application in `CellAnnotater`. The previous models and annotation workspace remain available.

No cluster deployment is part of this update. No real trained model weights or biological accuracy are supplied. See [the research and design decisions](two-stage-research-decisions.md) for architecture choices and limitations, and [the validation record](two-stage-validation-record.md) for completed checks.

The latest [code, UI and runtime review](two-stage-code-and-ui-review.md) documents the measured export speedup, smaller initial browser bundle, cache limits and new regression coverage.

## Start the local application

From the AstroSeg project directory, using PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev,volume]' -e './offline_release/platform[dev]'
Set-Location offline_release/platform/frontend
npm.cmd ci
npm.cmd run build
Set-Location ../../..
.\Start-AstroSegCascadeLocal.ps1
```

Open **http://127.0.0.1:8085**. The terminal prints the local admin password. The first launch creates two synthetic demo projects; their images are for software testing only. Configuration, annotations and models persist in `runs/cascade_local/`. Stop the server with Ctrl+C.

For real local SVS files, use a distinct local data directory:

```powershell
.\.venv\Scripts\python.exe scripts/start_cascade_local.py --source-root 'D:/brain-stacks' --data-dir runs/real_local
```

Windows SVS reading also needs the OpenSlide native library; `pip install openslide-bin` is an option supported by OpenSlide. The original SVS files are read without rewriting them.

On a project page, choose **Two-stage annotation & training** beside a stack. Confirm the explicit plane order. Set donor ID and split. Leave spacing unknown if it is unknown. Check alignment reviewed only after verifying/prealigning the images. The browser does not perform image registration.

## Annotation workflow

1. **WSI boxes:** choose a plane, click Draw rectangle, right-click two opposite corners, then right-click the target cell/soma inside it. Rectangles may overlap. A new target creates an empty persistent cell identity, not an invented soma/mask. Choose an existing cell in “New box belongs to” when annotating that cell on another plane.
2. Mark rectangles where all target-cell boxes are annotated, known background and uncertain areas. Unmarked tissue remains unlabeled. Select, redraw or remove boxes; move their target points. Whole-cell quality grades use the established 1–5 meanings.
3. **Three-plane masks:** select a target box. The previous, center and next planes show the same native field. Draw/erase outlines, trace thin branches with adjustable radius, or annotate the soma. Every edit belongs to the selected persistent cell. Large boxes offer linked native-resolution crops. Missing neighbors remain unavailable.
4. Mark “Target fully annotated on this plane” only after reviewing all parts of that target, including other linked crops. “Target absent” means reviewed absence, not merely a plane you have not annotated. Shape edits invalidate earlier completeness review. The ordinary workspace remains available for merge/split, same-cell operations, uncertainty regions and recovery.
5. Freeze a dataset from selected stacks. Assign different real donors to training and validation before freezing. Test donors stay separate. The frozen export copies immutable masks, records source coordinates and versions, and preserves overlaps.
6. Select Model 1 or Model 2, a frozen dataset, train-from-scratch or a compatible parent checkpoint, and training settings. Jobs use the configured scheduler. Local startup uses local subprocesses; later cluster deployment uses the existing scheduler integration.
7. Run either model or both. Review proposals separately: orange overlays are predictions. Accept individual boxes or mask crops before they become labels. Accepted boxes start at grade 0; choose an appropriate grade after inspection. Accepted masks use the selected whole-cell grade and retain recovery history. Acceptance does not certify whole-plane completeness.

Box edits use per-item optimistic versions: independent edits can coexist, conflicting edits show current/proposed values. Failed box saves retain a retry draft locally. Mask edits use the established annotation operation/history system and a persistent, user/stack-scoped draft queue that retries after reconnection. Keep the original workspace available for its existing conflict/recovery tools.

## Model and pipeline commands

Existing `astroseg` commands are retained. New commands are available through `python -m astroseg.cascade` or the installed `astroseg-cascade` entry point.

```powershell
python scripts/cascade_fixture.py runs/cascade_fixture
python -m astroseg.cascade train-detector runs/cascade_fixture/dataset.json runs/cascade_detector --config configs/cascade_detector.json
python -m astroseg.cascade train-segmenter runs/cascade_fixture/dataset.json runs/cascade_segmenter --config configs/cascade_segmenter.json
python -m astroseg.cascade predict-stack runs/cascade_detector/best.pt runs/cascade_segmenter/best.pt runs/cascade_fixture/val/stack.json runs/cascade_prediction
python -m astroseg.cascade evaluate runs/cascade_segmenter/best.pt runs/cascade_fixture/dataset.json runs/cascade_metrics.json
```

These examples are synthetic and do not produce a usable biological model. Use exports from independently annotated real donors for meaningful training.

Independent prediction steps:

```text
python -m astroseg.cascade detect DETECTOR.pt STACK.json DETECTION_DIR
python -m astroseg.cascade extract STACK.json DETECTION_DIR/boxes.jsonl TRIPLET_DIR --size 512
python -m astroseg.cascade segment SEGMENTER.pt STACK.json DETECTION_DIR/boxes.jsonl SEGMENTATION_DIR
python -m astroseg.cascade reconcile SEGMENTATION_DIR --link-threshold VALIDATION_SELECTED_THRESHOLD
```

Without a validation-selected link threshold, associations remain review proposals. The local browser prediction defaults use this conservative behavior. Pixel masks and candidate links still export. Train with `--init-from CHECKPOINT` for fine-tuning; use `--resume` and the same output directory/config/data to continue an interrupted run at an epoch boundary. Raising the epoch limit is allowed on resume.

The independent `detect` command also exports fixed-size, native-resolution single-plane images under `cell_images/`. Use `extract` to build corresponding triplets before a segmentation checkpoint exists; this step needs reviewed alignment. Both commands preserve source coordinates and link subdivisions of oversized boxes to their original detection.

Output includes native RGB TIFF triplets, coordinate/validity metadata, sparse per-crop probabilities, target identities, unresolved links and fused per-cell mask chunks. Every tile/crop is bounded; no full-slide image or full-slide array per cell is allocated. Intermediate disk use can still be substantial. Physical morphology measurements remain unavailable in this new path until acquisition metadata and depth interpretation are verified.

## Source map

- `src/astroseg/cascade/models.py`: detector and single-target volume network.
- `io.py`, `data.py`: manifests, native crops, missing-plane validity, donor-safe grade-aware sampling.
- `train.py`, `evaluate.py`: independent training, compatible fine-tuning, resume and pilot crop metrics.
- `predict.py`, `export.py`: tiled detection, triplets, conservative associations and sparse fused masks.
- `offline_release/platform/backend/annotator_platform/api/cascade*.py`: annotation datasets, jobs and proposal review.
- `offline_release/platform/frontend/src/pages/CascadePage.tsx`: two annotation/training modes.
- `tests/test_cascade.py` and `offline_release/platform/tests/test_cascade_api.py`: synthetic regression tests.

The additional database tables are created by app initialization. Existing tables are not removed. The old ZIP release is not the new source release; deploy these sources only after separate cluster integration and validation.
