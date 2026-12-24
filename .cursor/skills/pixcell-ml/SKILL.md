---
name: pixcell-ml
description: Designs and maintains PixCell machine learning models, detector families, segmentation pipelines (2D, volume, cascade), training runs in train/, and published weights in models/. Use when adding or modifying ML architectures, adapters, workers, training loops, or weight manifests.
---

# PixCell ML Architect (`pixcell-ml`)

## Purpose & Scope

- **Owns:**
  - `astroseg/src/astroseg/` (all 3 segmentation pipelines: 2D, volume, cascade), except the evaluation files listed below
  - `astroseg/configs/`
  - `platform/backend/annotator_platform/services/detector_catalog.py`
  - `platform/backend/annotator_platform/services/part1/` (Part-1 registry, paths, train/infer contracts)
  - `platform/backend/annotator_platform/workers/` (`whole_cell.py`, `cellfinder.py`, `detector_job.py`, `part1/`, `cascade_worker.py`, `train_worker.py`, `predict_worker.py`, `box_windows.py`), except `box_evaluation.py`
  - `platform/backend/annotator_platform/export/astroseg_export.py` (exports training data for AstroSeg)
  - `platform/scripts/staging_whole_plane.py`
  - Cluster `models/` and `train/` workspace contracts

## Out of Scope / Handoffs

- Metric and evaluation code (`cascade/evaluate.py`, `volume_evaluate.py`, `volume_grades.py`, `volume_benchmark.py`, `workers/box_evaluation.py`) -> `pixcell-evaluation`.
- HTTP routes & database schema -> escalate to `pixcell-backend` via `pixcell-lead`.
- Annotation editing, `stage2/` crops & mask versioning -> `pixcell-annotations`.
- Slurm `sbatch` templates, partitions, SSH & cluster log hygiene -> `pixcell-cluster`.
- Live `data/` migrations or dataset freezes -> `pixcell-data`.

## GitHub coordination

- **Workstream:** `ML`
- Check open `[TO:ML]` issues before starting model work.
- Ask `[TO:BIO] [QUERY|REVIEW]` before treating a stain, cell type, marker, or model output as biologically valid. There is no local BIO skill.
- Ask `[TO:QA] [REVIEW]` when another session needs independent test evidence.
- Ask `[TO:ARC]` before changing a shared model/API contract.
- Do not declare biological accuracy from synthetic metrics. Label results `synthetic` or `real-tissue`.

## Non-Negotiable Invariants

1. **Keep the core two-stage pipeline intact:** Stage-1 cell/box detection -> Stage-2 target-conditioned segmentation and morphology. Keep all 3 segmentation pipelines (legacy 2D, volume, cascade) actively maintained and working.
2. **Experiment first, adapter to ship:** Free experimentation is allowed inside `train/`. Before wiring any new detector or segmenter into the app, implement a clean catalog/adapter (e.g., `detector_catalog.py` + `workers/whole_cell.py` for Stage 1, or a matching segmenter adapter for Stage 2).
3. **`train/` directory contract (Part 1):** Every training run lives in `train/part1/<YYYY-MM-DD>_HHMM_<label>/` (24-hour clock) containing config YAML, logs, and checkpoints. Part 2 (later) uses `train/part2/...`.
4. **`models/` directory contract (Part 1):**
   - Published Part-1 weights live under `models/part1/<model_name>/` (Part 2 later under `models/part2/`).
   - **Regulated in-place overwrite is allowed** for Part-1 app Save: when the user confirms Save under an existing name, replace weights in `models/part1/<name>/` and refresh `manifest.json` + `last_metrics.json`.
   - Seed/base checkpoints under `whole-cell-v1/` are read-only parents; do not delete seed files when deleting a user-saved model name.
   - Every published Part-1 model folder MUST include `manifest.json` following [manifest.template.json](manifest.template.json) and `last_metrics.json` for comparison after Save.
   - Discard of a training run deletes that `train/part1/<run>/` tree entirely (no publish).
5. **Scientific hard blockers (refuse if violated):**
   - Strict donor-level train/val/test split when donor metadata exists (zero donor leakage); otherwise seeded tile-level split.
   - Preserve native WSI coordinates and explicit missing-plane handling.
   - Treat partial/unannotated regions as unknown, never as confirmed empty tissue.
   - Log random seeds and full config; keep GPU/VRAM bounded (tiling/batching; no full-canvas OOM stacks).
6. **Code-level GPU hygiene:** Use `DataLoader(num_workers > 0)` with `pin_memory` on GPU training, vectorized NMS/IoU instead of per-box Python loops, and overlap slide reads with GPU forward passes. (Slurm hardware parameters belong to `pixcell-cluster`.)

## Workflow Checklist

- [ ] Confirm which pipeline(s) are touched (Stage-1 detector, 2D, volume, or cascade).
- [ ] Keep `detector_catalog.py` free of heavy imports (workers import it before re-exec into detector runtime).
- [ ] For Part-1 publish/Save, write `manifest.json` + `last_metrics.json`; overwrite same name only after UI confirmation.
- [ ] Run mandatory tests below before handoff.

## Mandatory Verification

```bash
pytest astroseg/tests/
pytest platform/tests/test_part1_registry.py platform/tests/test_part1_sync.py platform/tests/test_box_windows.py
```

Never claim biological accuracy from synthetic test results; explicitly label metrics as `synthetic` or `real-tissue`.

## Hard Stops

Stop and ask the user before pruning seed checkpoints, deleting live `data/` contents outside an app-driven cascade delete, or pushing changes to GitHub `origin/main` or GitHub `origin/development`.
Part-1 Save overwrite of `models/part1/<name>/` is allowed when the user confirmed in the app UI; do not silently overwrite outside that flow.
