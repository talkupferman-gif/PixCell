# Handoff — 2026-12-31 — UI / DATA — tile board spacing and viewer quality

Status: ready for review
From: UI / DATA session
To: RELEASE after human approval
Related issue / PR: none yet
Read revision: GitHub `development` `3c36640`
Commit(s): this branch, after QA

## Objective and boundaries

Show about 15 Box tiles per row so each board cell has room for its label. Keep the project tile size and overlap unchanged. Improve annotator image sharpness by serving higher-quality JPEG tiles and avoiding extra encode/decode/resize work. Repair of the live Lab SVS pilot paths is a catalog change already applied on cluster `data/` and is not part of this code branch.

## Accepted decisions / new proposals

- Box tiles board wraps in reading order at 15 columns. Tile `col,row` labels stay on each cell.
- Display tiles use JPEG quality 92 with 4:4:4 chroma (`subsampling=0`).
- Pyramid serving reads RGB crops directly and encodes JPEG once.
- Viewer sharpness comes from the higher-quality pyramid tiles; OpenSeadragon already follows the display pixel density.

## Deliverables and locations

- `platform/frontend/src/pages/BoxTilesPage.tsx`
- `platform/frontend/src/styles.css`
- `platform/backend/annotator_platform/services/slides.py`
- `platform/backend/annotator_platform/api/routes.py`

## Interface changes and dependencies

HTTP tile routes still return `image/jpeg`. Coordinates and pyramid levels are unchanged.

## Tests and evidence (commands, results, limitations)

- `npx tsc --noEmit` — PASS
- `npx vite build` — PASS
- `pytest platform/tests/test_stage1_wsi.py platform/tests/test_correctness.py` — 9 passed
- `platform/tests/test_lif_stacks.py` was not collected on Windows (`resource` is Unix-only)

## Open questions and risks

- Live Lab SVS pilot catalog paths were updated separately after a verified SQLite backup.
- JPEG quality 92 increases tile payload size versus quality 85.

## Requested action / next owner

RELEASE: after explicit approval, land on GitHub `development`, sync cluster Development, then merge to `main` and promote.
