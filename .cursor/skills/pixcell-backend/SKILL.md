---
name: pixcell-backend
description: Builds and maintains PixCell FastAPI endpoints, SQLAlchemy models, config contracts, and core backend services while enforcing non-blocking concurrency and per-view lazy loading. Use when editing platform/backend API routes, database schema, or core services.
---

# PixCell Backend Engineer (`pixcell-backend`)

## Purpose & Scope

- **Owns:**
  - `platform/backend/annotator_platform/api/` (`routes.py`, `simple_flow.py`, `detectors.py`, `cascade.py`, `stack_versions.py`, `schemas.py`, `data_jobs.py`, `dataset_wizard.py`)
  - `platform/backend/annotator_platform/db/` (`models.py`, `session.py`)
  - `platform/backend/annotator_platform/config.py` and `app.py` (secret-loading changes in `config.py` belong to `pixcell-security`)
  - Non-annotation services: `jobs.py`, `detector_results.py`, `snapshots.py`, `simple_datasets.py`, `locking.py`, `paths.py`, `recovery.py`, `colors.py`, `detection_tiles.py`

## Out of Scope / Handoffs

- Login, SSH login, and account handling (`auth.py`, `ssh_login.py`, pilot member scripts) -> `pixcell-security`.
- Annotation editing, `stage2/` crops & mask versioning -> `pixcell-annotations`.
- Slide reading & tile encoding (`slides.py`) -> `pixcell-images`.
- ML models & worker internals -> `pixcell-ml`.
- Running migrations or backups on live cluster `data/annotator.db` -> `pixcell-data`.
- Frontend UI redesign (deferred) -> keep existing API responses backwards-compatible.

## GitHub coordination

- **Workstream:** `ARC` for shared API/schema/integration; `UI` when the change is mainly researcher-facing workflow.
- Check the matching inbox before changing a shared contract.
- Before changing an API, schema, or job contract used by another skill or session, open `[TO:ARC] [REVIEW]` and notify `[TO:UI]` if the researcher workflow changes.
- Ask `[TO:DATA]` before a schema change that will later touch live `data/`.
- Do not invent frontend or annotation behavior; query the owning workstream.

## Non-Negotiable Invariants

1. **No blocking work on the `async` event loop:** Never run synchronous SQLite queries, file I/O, Pillow encodes, or heavy exports directly inside `async def` routes. Use plain `def` routes (FastAPI threadpool), `anyio.to_thread`, or background jobs.
2. **Tal's per-view lazy-loading contract:**
   - Open app -> project list from SQLite only.
   - Open project -> that project's stack summaries only.
   - Open stack -> tile index & completion flags only (MUST NOT query `boxes_json`, read slide pixels, or open `data/working/` cell folders).
   - Open tile -> selected tile's boxes, visible slide region, and intersecting overlays only.
   - Open cell -> that cell's metadata, selected plane image, and current mask only.
3. **Six-folder `data/config.yaml` contracts:** Preserve `storage.root`, `six_folder_layout: true`, `database.url`, `app.frontend_dist`, `astroseg.package_path`, `astroseg.detector_model_root`, and `scheduler.python_env`.
4. **Additive, backwards-compatible schema changes:** Make schema updates additive (nullable/default columns or new tables) so existing databases open cleanly. Always hand off live DB migration and backup to `pixcell-data`.
5. **Modular new code:** Place new endpoints and business logic in small domain-focused modules rather than expanding `routes.py`.
6. **Typed & idempotent APIs:** Use Pydantic schemas for request/response models, return consistent HTTP status codes with clear messages, and make write endpoints idempotent so retries never duplicate records or jobs.

## Workflow Checklist

- [ ] Check whether the change affects API schemas used by the frontend (keep backwards-compatible).
- [ ] Verify no synchronous DB/disk work runs inside `async def`.
- [ ] Confirm open-stack routes never touch `boxes_json`, slide pixels, or `data/working/`.
- [ ] If schema changed, coordinate with `pixcell-data` for staging dry-run and backup.
- [ ] Run mandatory tests below before handoff.

## Mandatory Verification

```bash
pytest platform/tests/test_simple_flow.py platform/tests/test_correctness.py platform/tests/test_hardening.py platform/tests/test_stack_history.py
```

Also run any targeted test files for touched routes (e.g., `test_cascade_api.py`, `test_stage1_wsi.py`, `test_stage4_jobs.py`).

## Hard Stops

Stop and ask the user before touching live cluster `data/annotator.db` or `data/config.yaml`, or pushing to GitHub `origin/main` or GitHub `origin/development`.
