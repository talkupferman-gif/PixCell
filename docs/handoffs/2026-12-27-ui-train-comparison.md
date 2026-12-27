# Handoff — 2026-12-27 — UI — train comparison and model history

Status: ready for review
From: UI session (local)
To: human preview
Related issue / PR: none
Read revision: `2886b81` on `development`
Commit(s): none yet (local branch `ui/train-comparison`)

## Objective and boundaries

Replace the Part 1 Train page JSON dump with a parent-vs-child comparison. Keep the full training record for later trains and model history. Change the default random seed from 42 to 27.

## Accepted decisions / new proposals

- Proposed: show parent vs child validation scores, epoch history, hyperparameters, and a collapsed full record after training.
- Proposed: append immutable Save history under `models/part1/<name>/history/` while still replacing `last_metrics.json` on in-place Save.
- Default seed 27 is a local implementation choice requested in this session.

## Deliverables and locations

- `platform/frontend/src/components/TrainComparison.tsx`
- `platform/frontend/src/pages/TrainPage.tsx`
- `platform/frontend/src/pages/ModelsPage.tsx`
- `platform/backend/annotator_platform/services/part1/registry.py`
- `platform/backend/annotator_platform/api/part1_models.py` (`GET /api/models/part1/{id}/history`)
- `platform/backend/annotator_platform/services/part1/hyperparams.py` (seed default 27)
- `platform/tests/test_part1_registry.py`

## Interface changes and dependencies

- Additive train-status fields: `parent_id`, `parent_name`.
- Additive models history route. Existing list/save/discard contracts stay in place.
- `summary.json` / `result.json` remain on disk after Save. Discard still deletes the unpublished train folder.

## Tests and evidence (commands, results, limitations)

- `pytest platform/tests/test_part1_registry.py platform/tests/test_part1_sync.py` — 11 passed
- `npx tsc --noEmit` and `npm run build` — PASS
- Local fixture: Train page seed default is 27. Models page showed latest scores and two Save history comparisons, including collapsed full record.
- Limitation: fixture has no complete tiles, so a live GPU train was not run in this session. Scores shown in the browser were synthetic fixture values.

## Open questions and risks

- Existing published models saved before this change have `last_metrics.json` but no `history/` files until the next Save.
- Dataset labels remain whatever the worker stored (`synthetic` today).

## Requested action / next owner

Human preview on Development after explicit approval to push/sync. Do not promote to live `main` unless later requested.
