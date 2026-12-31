# Handoff — 2026-12-31 — UI — viewer left dock

Status: approved for Development preview
From: UI session
To: human preview on cluster Development
Related issue / PR: none
Read revision: GitHub `development` `8f6a400`
Commit(s): this branch, after QA

## Objective and boundaries

Give the square microscopy canvas the full window height. Move viewer menus, tools, and settings that sat above the image into a left dock. Keep drawing, pan/zoom, undo/redo, complete/reopen, save/conflict, overlay meaning, and existing button labels.

The user asked to move this layout to Development. Live `main/` stays unchanged.

## Accepted decisions / new proposals

- Image-first viewers (`Annotate Boxes`, morphology crop, cascade) use a row layout: left dock (~248 px) plus a canvas that fills the remaining width and the full window height.
- Workspace tools moved into the existing left panel. Instance stack keeps the left panel and the plane slider under the canvas.
- Below ~640 px the dock stacks above the image so desktop still prefers the square.
- Annotation algorithms in `AnnotationCanvas.tsx` were not changed.

## Deliverables and locations

- Layout CSS: `platform/frontend/src/styles.css`
- Box tiles, morphology, cascade: `BoxTilesPage.tsx`, `MorphologyPage.tsx`, `CascadePage.tsx`
- Workspace tools: `WorkspacePage.tsx`
- Help copy: `HelpPage.tsx`
- Production `platform/frontend/dist/` rebuilt after typecheck (`dist/index.html`; CSS `index-BKzOS-9f.css`)

## Interface changes and dependencies

No API or schema changes. Playwright still finds `Ruler`, `Mark complete`, `Draw box`, and the other existing labels.

## Tests and evidence (commands, results, limitations)

- `cd platform/frontend && npx tsc --noEmit` — passed
- `cd platform/frontend && npm run build` — passed
- Local isolated fixture on `127.0.0.1:18080` with Vite `127.0.0.1:5173`
- Desktop viewport 1440×900:
  - Box tile annotator: dock 248×900, canvas 1192×900, OpenSeadragon host filled that canvas. Previous/Next (disabled on the one-tile fixture), Ruler, Shortcuts in the dock, Models drawer, right-click box draw, Undo, Redo, Mark complete & export, Reopen tile.
  - Cascade: WSI boxes and Three-plane masks tools in the dock; Draw box reachable; canvas full remaining height.
  - Morphology crop: Draw/Erase/quality/planes in the dock; plane `001` switched; canvas 1192×900.
  - Workspace: tools in the left panel; no top tool strip over the canvas; draw tool selectable.
  - Instance stack: left panel unchanged; plane slider stayed under the canvas; `] Next` advanced the plane.
- Help page states that viewer tools sit in the left panel.
- Playwright cascade/image e2e not run: no committed `.e2e/fixture.json`.
- Docs checker `.cursor/skills/pixcell-docs/scripts/check_docs.py` is not in the repo.
- QA verdict before Development: PASS WITH WARNINGS (Playwright skipped; no committed fixture).
- Live `main/` unchanged.

## Open questions and risks

- Open UI issues #4 and #10 were not part of this layout change.
- Open HUMAN items #2, #6, and #8 do not block this local layout work.
- Human visual review moves to cluster Development.
- Live `main/` promote still needs a later explicit approval.

## Requested action / next owner

Human approved moving this layout to GitHub `development` and cluster `development/` for PixCellDevLauncher review. Live `main/` stays unchanged.
