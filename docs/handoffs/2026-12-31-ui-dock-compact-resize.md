# Handoff — 2026-12-31 — UI — compact resizable viewer dock

Status: approved for Development preview
From: UI session
To: human preview on cluster Development
Related issue / PR: none
Read revision: GitHub `main` / `development` `6796874` before this branch
Commit(s): this branch, after QA

## Objective and boundaries

Compact the image-first left dock, allow drag-resize like an IDE sidebar, and move Annotate Boxes Models into a separate bottom block. Fragment-coverage work stays parked on `ml/fragment-coverage-pilot`. No backend, model, GitHub `main`, or live `main/` writes.

The user asked to move this layout to Development. Live `main/` stays unchanged.

## Accepted decisions / new proposals

- Dock buttons are smaller and use a two-column grid on desktop.
- The dock width is drag-resizable from 180 px to 420 px and stored in `localStorage`.
- Annotate Boxes order is nav, tools, Models block, then Shortcuts.
- Morphology crop and Cascade keep their control order, with the same compact grid and resize handle.
- Below 640 px the dock stays stacked and full width.

## Deliverables and locations

- Branch: `ui/dock-compact-resize` from `6796874`
- Resize dock: `platform/frontend/src/components/ViewerDock.tsx`
- Compact grid and blocks: `platform/frontend/src/styles.css`
- Annotate Boxes order: `platform/frontend/src/pages/BoxTilesPage.tsx`
- Shortcuts split: `platform/frontend/src/components/EditorTools.tsx`
- Models block: `platform/frontend/src/components/Part1TileModels.tsx`
- Production `platform/frontend/dist/` rebuilt after typecheck (gitignored; uploaded to cluster `development/` after GitHub pull)

## Interface changes and dependencies

No API or schema changes. Existing labels such as `Ruler`, `Mark complete`, and `Draw box` are unchanged.

## Tests and evidence (commands, results, limitations)

- `cd platform/frontend && npx tsc --noEmit` — passed
- `cd platform/frontend && npm run build` — passed
- Local isolated fixture on `127.0.0.1:18080` with Vite `127.0.0.1:5173`
- Desktop 1440×900: Annotate Boxes Previous/Next share a line; Models is a bottom block; Shortcuts sits under Models; dock drag changed width and the canvas refilled the remaining space
- Morphology crop and Cascade docks used the same compact grid and resize handle
- Mobile 390×844: dock stacked above the image with full-width buttons
- Playwright e2e not run: no committed `playwright.config` and no committed `.e2e/fixture.json`
- QA verdict before Development: PASS WITH WARNINGS (Playwright skipped)
- Live `main/` unchanged

## Open questions and risks

- Open UI issues #4 and #10 were not part of this dock change
- Open HUMAN items #2, #6, and #8 do not block this UI work
- Fragment coverage, D013, #13, and #14 remain parked
- Human visual review moves to cluster Development
- Live `main/` promote still needs a later explicit approval

## Requested action / next owner

Human asked to put this compact dock on GitHub `development` and cluster `development/` for Development review. Live `main/` stays unchanged.
