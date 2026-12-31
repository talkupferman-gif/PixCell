# Handoff — 2026-12-31 — ML — Part 2 NumPy masks and Models

Status: ready for review
From: ML / UI / annotations session
To: human review on branch `ml/part2-npy-models`
Related issue / PR: none
Read revision: GitHub `main` `55cbfde`
Commit(s): uncommitted on `ml/part2-npy-models`

## Objective and boundaries

Store every PixCell mask as `.npy` with no PNG fallback, paint those arrays in Part 2 and the other viewers, and add a Part-1-style Models / train / test / run loop on Annotate Morphology using fine-tunable Cellpose-SAM `cpsam`. Crop and slide images stay PNG or TIFF. Older PNG masks do not load. Live cluster `data/` PNG leftovers were not converted or deleted. GitHub `development` / `main` and cluster promote were not requested.

## Accepted decisions / new proposals

- Mask contract: 2D array, `0` background, nonzero cell. Morphology versions are `masks/<plane>/vNNN.npy`.
- API mask responses use `application/x-npy`. Undo snapshots are base64 `.npy`.
- Seed model is Cellpose-SAM `cpsam`. Inference keeps the instance that overlaps the crop center.
- Part 2 train runs live in `train/part2/<YYYY-MM-DD>_HHMM_<label>/`. Published weights live in `models/part2/<name>/` with `manifest.json` and `last_metrics.json`.
- Proposals stay separate from the human mask until Accept. Metrics are labeled `real-tissue`.
- Local GPU-less tests use a stub when Cellpose is missing or `PIXCELL_PART2_STUB=1`.

## Deliverables and locations

- Branch: `ml/part2-npy-models` from `55cbfde`
- Shared npy I/O: `platform/backend/annotator_platform/services/masks.py`
- Overlay parser: `platform/frontend/src/lib/npyMask.ts`
- Part 2 adapter: `astroseg/src/astroseg/part2/cellpose_sam.py`
- Part 2 registry / train / runs: `platform/backend/annotator_platform/services/part2/`
- Worker: `platform/backend/annotator_platform/workers/part2_job.py`
- API: `platform/backend/annotator_platform/api/part2_models.py`
- Morphology Models dock: `platform/frontend/src/components/Part2CellModels.tsx`
- Train / Models pages: `platform/frontend/src/pages/TrainPage.tsx`, `ModelsPage.tsx`
- Layout note: `LAYOUT.md`

## Interface changes and dependencies

- Mask files, `/api/masks/file`, morphology mask GET, proposal masks, and undo snapshots are `.npy` only.
- New routes cover Part 2 train, Save, Discard, cell/project runs, proposal overlay, Accept, and Reject.
- `/api/models?stage=part2` lists the `cpsam` seed and saved Part 2 models.
- Cellpose-SAM needs a GPU runtime on the cluster. The app environment still does not install Cellpose.

## Tests and evidence (commands, results, limitations)

- Review-venv `pytest` covering npy, Part 2 stub train/run/Save/Discard, Part 1 registry, morphology, workspace masks, cascade, recovery, and hardening: 67 passed. Four torch-dependent cases failed because this venv has no `torch`: `test_finishing.py::test_guided_dataset_exports_valid_native_manifests`, `test_stage5_export.py::test_real_export_and_loader`, `test_instance_workflow_api.py::test_lif_project_defaults_to_instance_workflow`, `test_instance_workflow_api.py::test_instance_run_writes_proposal_overlay`.
- Re-run of npy, Part 2, Part 1 registry, finishing, and instance tests that do not need torch: 25 passed.
- `npx tsc --noEmit` and `npm run build` — passed
- Local isolated fixture `127.0.0.1:18081` with Vite `127.0.0.1:15173`: Morphology painted the human `.npy` overlay, Models ran `cpsam` stub, proposal overlay stayed separate, Train showed IoU/Dice `real-tissue` then Save listed `cpsam-ft`
- Workspace overlay loaded `/api/masks/file` as `.npy` and painted 1,190 overlay pixels
- Playwright e2e not run: no committed Playwright config or fixture
- Real Cellpose-SAM GPU inference was not run on this workstation
- `pixcell-docs` check script is not present
- QA verdict: PASS WITH WARNINGS. No commit was requested.

## Open questions and risks

- Live cluster `data/` still holds leftover PNG masks until a later approved cleanup
- Seed output is not biologically confirmed. Issues #13 and #14 remain out of scope
- Open HUMAN items #2, #6, #8, and #14 do not block this branch
- GitHub `development` / `main` push, cluster `development/` sync, and live promote still need explicit Segev or Tal approval

## Requested action / next owner

Human review of `ml/part2-npy-models`. Do not push, sync, or promote until Segev or Tal explicitly approve that step.
