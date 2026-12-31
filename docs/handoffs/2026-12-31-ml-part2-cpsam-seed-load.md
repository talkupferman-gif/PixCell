# Handoff — 2026-12-31 — ML — Part 2 seed loads real Cellpose-SAM weights

Status: in progress
From: ML / RELEASE session
To: Development testers
Related issue / PR: none
Read revision: GitHub `development` `585a93c`
Commit(s): pending on `ml/part2-cpsam-seed-load`

## Objective and boundaries

Make Annotate Morphology **Run this cell** produce a proposal mask from the crop image using the official Cellpose-SAM `cpsam` weights. No existing human mask and no training should be required. Live `main/` promote is out of scope.

## Accepted decisions / new proposals

- Root cause on Development: the `cpsam` seed checkpoint was the 22-byte placeholder `cpsam-seed-placeholder`. Cellpose then failed `torch.load(..., weights_only=True)`.
- The seed must use the official Cellpose-SAM weights file, not a placeholder and not a personal home-cache path when the project seed file is present.
- Human approval this turn: put the fix on GitHub `development` and cluster `development/`, and install the actual `cpsam` weights.

## Deliverables and locations

- Branch: `ml/part2-cpsam-seed-load` from `development` `585a93c`
- Adapter: `astroseg/src/astroseg/part2/cellpose_sam.py`
- Registry: `platform/backend/annotator_platform/services/part2/registry.py`
- Seed weights target: `models/part2/cpsam/cpsam` and Development `development/models/part2/cpsam/cpsam`
- Tests: `platform/tests/test_part2_cellpose_sam.py`, `platform/tests/test_part2_registry.py`

## Interface changes and dependencies

- No API route change. Seed run config prefers the installed project `cpsam` weights.

## Tests and evidence (commands, results, limitations)

- Review-venv pytest: `test_part2_cellpose_sam.py`, `test_part2_registry.py`, `test_part1_registry.py`, `test_npy_masks.py` — 19 passed
- QA verdict: PASS WITH WARNINGS
- Cluster GPU re-run pending after Development sync and weight install

## Open questions and risks

- Seed output is not biologically confirmed
- Open HUMAN items #2, #6, #8, and #14 do not block this branch

## Requested action / next owner

Finish GitHub `development` push, cluster `development/` sync, and official `cpsam` weight install. Then re-run **Run this cell** on Development.
