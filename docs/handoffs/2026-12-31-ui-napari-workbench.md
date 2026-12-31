# Handoff — 2026-12-31 — UI — napari-like PixCell workbench

Status: approved for Development preview
From: UI session
To: human preview on cluster Development
Related issue / PR: none
Read revision: `483573d` on `main`
Commit(s): this branch, after QA

## Objective and boundaries

Restyle the whole PixCell web app as a napari-like gray scientific workbench named PixCell. Keep APIs, annotation meaning, and hand-annotation behavior. Do not push, sync, or promote.

## Accepted decisions / new proposals

- Napari-like dark scientific workbench, black canvas, compact system UI type. After visual review that the first pass was too flat, contrast tokens were retuned: background `#16191e`, panel `#2a313b`, control `#3f4a59`, text `#f2f4f6`, selection `#1a8ad4`, links `#6ec2f5`, borders `#4d5968`.
- Visible brand is PixCell.
- Whole-app visual pass, including viewers.
- Hand annotation stays the same: drawing, edit, undo/redo, complete/reopen, pan/zoom, save/conflict, overlay meaning.

## Deliverables and locations

- Tokens and workbench CSS: `platform/frontend/src/styles.css`
- Brand and menu bar: `platform/frontend/src/App.tsx`, `platform/frontend/index.html`, `platform/frontend/src/pages/LoginPage.tsx`
- Catalog and flow pages: Gallery, Project, Instance workflow, Train, Models, Jobs, Help
- Viewer chrome: box tiles, cascade, workspace, morphology, instance stack, StackHistory, AnnotationCanvas label font
- README notes the browser title PixCell
- Production `platform/frontend/dist/` rebuilt after typecheck

## Interface changes and dependencies

No API or schema changes. Backend `/api/health` service name remains `AstroSeg Annotator` until a backend change is requested.

## Tests and evidence (commands, results, limitations)

- `cd platform/frontend && npx tsc --noEmit` — passed
- `cd platform/frontend && npm run build` — passed (`dist/index.html` title PixCell; 67 modules; CSS `index-2ERmS56n.css`)
- Local isolated fixture on `127.0.0.1:18080` with Vite `127.0.0.1:5173`
- Browser: login Sign in / Username / Password; projects catalog; project home; train Starting model and Learning rate; models; jobs; help two-model copy
- Viewers: tile board and box annotator (right-click box, ruler, complete/export, reopen); cascade Draw box + target save; morphology picker and mask draw (2,195 px² saved); workspace z-slider Plane 2/3 and Version history; instance stack canvas and plane controls
- Contrast retune re-check: login card, projects catalog, project home workflow card, box-tile board, and box annotator chrome. Panels and controls read separately from the darker page field; nav and primary actions use the brighter blue; catalog names use the link blue.
- Narrow 390×844: projects, help, and tile annotator without horizontal overflow
- Playwright cascade/image e2e not run: no committed `.e2e/fixture.json`
- Docs checker `.cursor/skills/pixcell-docs/scripts/check_docs.py` is not in the repo; README/Help path-name grep was used instead
- Local e2e venv lacks `torch`, so `/api/instance/catalog` returned 500 on the instance home; the instance stack viewer itself loaded
- Cascade focal-plane label was returned to normal flow so it no longer overlaps Delete
- Cluster Development and live `main/` unchanged

## Open questions and risks

- Open UI issues #4 and #10 were not part of this redesign.
- Open HUMAN items #2, #6, and #8 do not block this visual work.
- Human visual review is moving from the local fixture to cluster Development.
- Playwright cascade/image e2e was not run because no committed `.e2e/fixture.json` is present.
- Help copy no longer mentions the classic workspace rollback links.

## Requested action / next owner

Human approved putting this redesign on GitHub `development` and syncing cluster `development/` for PixCellDevLauncher review. Live `main/` stays unchanged.
