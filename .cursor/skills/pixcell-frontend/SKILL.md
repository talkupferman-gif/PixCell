---
name: pixcell-frontend
description: Maintains the PixCell React/TypeScript frontend, OpenSeadragon viewer, API client bindings, E2E specs, and Vite production dist/ builds while enforcing strict TypeScript typing and client-side lazy loading. Use when wiring API changes to the UI, fixing frontend bugs, or rebuilding platform/frontend/dist/.
---

# PixCell Frontend Engineer (`pixcell-frontend`)

## Purpose & Scope

- **Owns:**
  - `platform/frontend/src/` (React/TypeScript pages, components, `lib/api.ts`, `lib/draftQueue.ts`, styles)
  - `platform/frontend/package.json`, `vite.config.ts`, `tsconfig.json`
  - `platform/frontend/e2e/` (Playwright specs)
  - Building `platform/frontend/dist/` (`dist/index.html` required before cluster promotion)

## Out of Scope / Handoffs

- FastAPI endpoints & Pydantic schemas -> `pixcell-backend`.
- Server-side annotation & mask rules -> `pixcell-annotations`.
- Cluster promotion & `versions/` snapshots -> `pixcell-release`.
- Diff review & full release verification -> `pixcell-qa-review`.

## GitHub coordination

- **Workstream:** `UI`
- Check open `[TO:UI]` issues before changing researcher-facing workflow.
- If the UI change depends on an API or schema fact, open `[TO:ARC] [QUERY]` or ask `pixcell-backend` in this session.
- If the UI changes what a box, mask, stain, or cell type means, open `[TO:BIO] [REVIEW]`.
- Do not change model contracts from the frontend without `[TO:ML]` / `[TO:ARC]` review.

## Non-Negotiable Invariants

1. **Surgical scope for now:** Focus on bugfixes, wiring new backend/ML features, and clean production `dist/` builds. Do not perform unrequested visual redesigns until a dedicated UI phase is scheduled.
2. **TypeScript & component modularity:**
   - **No new `any` types** in TypeScript code; type API payloads explicitly in `platform/frontend/src/lib/api.ts`.
   - Place new UI panels, state logic, and helpers in small, focused components or hooks rather than expanding `CascadePage.tsx` (~1,600 lines) or `AnnotationCanvas.tsx`.
3. **Client-side lazy loading & performance:**
   - Match Tal's per-view load rules on the browser side: opening a stack fetches tile summaries only (never prefetches all tile images, box arrays, or cell folders).
   - Keep concurrent mask requests bounded, preserve the offline draft queue (`draftQueue.ts`) and OpenSeadragon smoothness, and keep the initial Vite JS bundle lean.
4. **Clean git tree:** Never commit `node_modules/` or `tsconfig.tsbuildinfo`.

## Workflow Checklist

- [ ] Confirm API contract matches `platform/backend/annotator_platform/api/`.
- [ ] Verify zero new `any` types and no unnecessary growth of `CascadePage.tsx`.
- [ ] Run TypeScript typecheck and Vite production build below.
- [ ] Confirm `platform/frontend/dist/index.html` is freshly built when preparing a release.

## Mandatory Verification

```bash
cd platform/frontend
npx tsc --noEmit
npm run build
```

When touching core annotation or cascade workflows, also run Playwright E2E specs under `platform/frontend/e2e/`.

## Hard Stops

Stop and ask the user before pushing to GitHub `origin/main` or GitHub `origin/development`, or deploying a built frontend to cluster `main/`.
