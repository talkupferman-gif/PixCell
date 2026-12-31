# Handoff — 2026-12-31 — UI — morphology quality shortcuts

Status: approved for Development preview
From: UI session
To: human preview on cluster Development
Related issue / PR: none
Read revision: GitHub `development` `94ed591` before this branch
Commit(s): this branch, after QA

## Objective and boundaries

Let number keys 0-5 set the morphology mask quality rating. Annotate Boxes has no quality rating, so this shortcut is Morphology only. The user asked to put it on Development. Live `main/` stays unchanged.

## Accepted decisions / new proposals

- Keys `0` through `5` call the existing morphology quality API.
- Guests and in-progress saves ignore the shortcut.
- The Quality buttons remain clickable.
- Annotate Boxes is unchanged.

## Deliverables and locations

- Branch: `ui/morph-quality-shortcuts` from `94ed591`
- Shortcut and help text: `platform/frontend/src/pages/MorphologyPage.tsx`
- Production `platform/frontend/dist/` rebuilt after typecheck

## Interface changes and dependencies

No API or schema changes. The existing `/api/cell-sets/{id}/quality` endpoint is reused.

## Tests and evidence (commands, results, limitations)

- `cd platform/frontend && npx tsc --noEmit` — passed
- `cd platform/frontend && npm run build` — passed
- Local isolated fixture: pressing `4` then `0` set quality, highlighted the matching button, and persisted on the cell record
- Playwright e2e not run: no committed `playwright.config` and no committed `.e2e/fixture.json`
- QA verdict before Development: PASS WITH WARNINGS (Playwright skipped)
- Live `main/` unchanged

## Open questions and risks

- Open UI issues #4 and #10 were not part of this change
- Open HUMAN items #2, #6, and #8 do not block this UI work
- Live `main/` promote still needs a later explicit approval

## Requested action / next owner

Human asked to put the morphology quality shortcut on GitHub `development` and cluster `development/`. Live `main/` stays unchanged.
