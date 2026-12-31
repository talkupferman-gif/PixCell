# Handoff — 2026-12-31 — UI — Left/Right Previous and Next

Status: approved for Development preview
From: UI session
To: human preview on cluster Development
Related issue / PR: none
Read revision: GitHub `development` `adfd34a` before this branch
Commit(s): this branch, after QA

## Objective and boundaries

Let Left and Right arrow keys move to the previous or next item, matching the existing Previous / Next buttons and the number-key shortcut style. Part 1 is Annotate Boxes tiles. Part 2 is Annotate Morphology cells. The user asked to put this on Development directly. Live `main/` stays unchanged. No backend, model, GitHub `main`, or live `data/` writes.

## Accepted decisions / new proposals

- `ArrowLeft` calls Previous. `ArrowRight` calls Next.
- Navigation uses the same lock as the buttons: busy save, or the tile/crop not ready.
- While a tile or cell is open, Left/Right are captured so OpenSeadragon does not also pan.
- Help / Shortcuts text names the arrow keys.
- Mouse left/right clicks are unchanged so box drawing and closed-loop tracing keep working.

## Deliverables and locations

- Branch: `ui/arrow-prev-next` from `adfd34a`
- Tile arrows: `platform/frontend/src/pages/BoxTilesPage.tsx`
- Cell arrows: `platform/frontend/src/pages/MorphologyPage.tsx`
- Capture-phase editor keys: `platform/frontend/src/components/EditorTools.tsx`
- Production `platform/frontend/dist/` rebuilt after typecheck (gitignored; uploaded to cluster `development/` after GitHub pull)

## Interface changes and dependencies

No API or schema changes.

## Tests and evidence (commands, results, limitations)

- `cd platform/frontend && npx tsc --noEmit` — passed
- `cd platform/frontend && npm run build` — passed
- Local isolated fixture on `127.0.0.1:18080` with Vite `127.0.0.1:5173`
- Morphology: Right moved cell 1/2 to 2/2; Right on the last cell stayed on 2/2; Left returned to 1/2; quality key `4` still highlighted
- Annotate Boxes local fixture has one tile: Previous and Next stayed disabled; Left/Right stayed on tile 1/1; Shortcuts listed the arrow help
- Playwright e2e not run: no committed `playwright.config` and no committed `.e2e/fixture.json`
- QA verdict before Development: PASS WITH WARNINGS (Playwright skipped; Part 1 multi-tile walk not available on the local fixture)
- Live `main/` unchanged

## Open questions and risks

- Open UI issues #4 and #10 were not part of this change
- Open HUMAN items #2, #6, and #8 do not block this UI work
- Fragment coverage, D013, #13, and #14 remain parked
- Live `main/` promote still needs a later explicit approval

## Requested action / next owner

Human asked to put Left/Right Previous / Next on GitHub `development` and cluster `development/`. Live `main/` stays unchanged.
