# PixCell Agent Operating Rules

PixCell is the lab's astrocyte and microglia annotation and segmentation platform. Development is organized as a **16-skill R&D squad** under `skills/`.

## Mandatory Session Start

- For any new build, feature, bugfix, or refactor, **start with `pixcell-lead`** (`skills/pixcell-lead/SKILL.md`).
- Skip the intake interview only for pure Q&A or tiny 1-line typo fixes.
- Specialist skills are explicit-only (`disable-model-invocation: true`). Load only the specialist skill(s) the user selects during `pixcell-lead` intake or names explicitly.

## Official Code-to-Cluster Workflow (GitHub-First)

1. Edit and test locally in this repository.
2. Run `pixcell-qa-review` on the `git diff` and required tests.
3. **Hard stop:** get explicit user approval before `git push origin main`.
4. Pull from GitHub `main` into cluster `development/`.
5. Stage and verify in `development/staging/` (including `platform/scripts/verify_six_folders.py`).
6. **Hard stop:** get explicit user approval before running `platform/scripts/promote_to_main.py`.
7. Verify live service health (`/api/health`) and read-only SQLite access after promotion.

## Six-Folder Cluster Contract (`LAYOUT.md`)

Project root on ELSC: `/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`

- `current -> main/` — Live application (`platform/`, `astroseg/`, `launcher/`, `venv/`, `tools/`, `docs/`). Never edit directly.
- `development/` — Editable source and isolated staging (`development/staging/`). Tracks GitHub `origin/main`.
- `versions/` — Last **4** platform-only rollback snapshots (`<YYYY-MM-DD>_<label>/` with `platform/` and `release.json`). Prune oldest to `_trash/`.
- `data/` — Version-independent live state (`annotator.db`, `config.yaml`, `working/`, `artifacts/`, `longterm/`, `runtime/`, `backups/`).
- `models/` — Published weights only (one folder per model version, retain last **5** per family).
- `train/` — Training runs in `train/<YYYY-MM-DD>_HHMM_<label>/` (24-hour clock).
- `_trash/` — Quarantine directory. Permanent deletion (`rm -rf`) requires separate explicit user confirmation.

## Universal Hard-Stop Gates

Always **stop and ask the user** before:
1. Writing to or modifying anything under cluster `main/` or `data/`.
2. Running `platform/scripts/promote_to_main.py` (`promote` or `rollback`).
3. Pushing commits to GitHub `origin/main`.

## Strict Path Ownership Matrix

If a specialist needs to modify a file outside its owned paths, it MUST stop and escalate through `pixcell-lead` so the user can load the owning skill.

### Lead and documentation
- `AGENTS.md`, `docs/decisions/` -> **`pixcell-lead`** (never edits code)
- `README.md`, `LAYOUT.md`, `docs/` (except the two guides listed below) -> **`pixcell-docs`**
- `docs/open-app-with-pixcell-launcher.md` -> **`pixcell-launcher`**
- `docs/convert-lif-to-stacks.md` -> **`pixcell-images`**

### Models, ML, and evaluation
- `astroseg/` (except the evaluation files below), `platform/backend/annotator_platform/workers/` (except `box_evaluation.py`), `platform/backend/annotator_platform/services/detector_catalog.py`, `platform/backend/annotator_platform/export/astroseg_export.py`, `platform/scripts/staging_whole_plane.py`, cluster `models/` & `train/` -> **`pixcell-ml`**
- `astroseg/src/astroseg/cascade/evaluate.py`, `astroseg/src/astroseg/volume_evaluate.py`, `astroseg/src/astroseg/volume_grades.py`, `astroseg/src/astroseg/volume_benchmark.py`, `platform/backend/annotator_platform/workers/box_evaluation.py`, `metrics.json` files in `models/` -> **`pixcell-evaluation`**

### Backend, security, and annotations
- `platform/backend/annotator_platform/api/`, `platform/backend/annotator_platform/db/`, `platform/backend/annotator_platform/config.py` (except secret loading), `platform/backend/annotator_platform/app.py`, non-annotation services (`jobs.py`, `detector_results.py`, `snapshots.py`, `simple_datasets.py`, `locking.py`, `paths.py`, `recovery.py`, `colors.py`, `detection_tiles.py`) -> **`pixcell-backend`**
- `platform/backend/annotator_platform/config.py` (secret loading only), `platform/backend/annotator_platform/services/auth.py`, `platform/backend/annotator_platform/services/ssh_login.py`, `platform/scripts/add_pilot_member.py`, `platform/scripts/issue_pilot_login.py` -> **`pixcell-security`**
- `platform/backend/annotator_platform/services/annotations.py`, `cell_export.py`, `cell_links.py`, `masks.py`, `stack_history.py`, `conflict_preview.py`, `platform/scripts/refresh_cell_crops.py` -> **`pixcell-annotations`**

### Data, cluster, and release
- Cluster `data/` (`annotator.db`, `config.yaml`, `working/`, `artifacts/`, `longterm/`, `backups/`, `_trash/`), `platform/scripts/migrate_six_folders.py`, `platform/scripts/repair_cluster_paths.py` -> **`pixcell-data`**
- Cluster `data/runtime/`, `platform/scripts/start_pilot.sh`, `platform/scripts/serve_pilot.sh`, `platform/scripts/cluster_pilot.py`, `platform/scripts/preview_runtime.py`, `platform/backend/annotator_platform/scheduler/` -> **`pixcell-cluster`**
- `platform/scripts/promote_to_main.py`, `platform/scripts/release_control.py`, `platform/scripts/verify_release_on_cluster.py`, `platform/scripts/verify_stage1_release.py`, `platform/scripts/open_stage1_staging.ps1`, cluster `versions/` & `development/` git sync -> **`pixcell-release`**
- Python dependency files (`platform/pyproject.toml`, `astroseg/pyproject.toml`, lock files), `tools/lif_conversion/setup_env.sh`, `main/venv` and `main/venv/detectors` descriptions -> **`pixcell-environment`**

### Apps, images, and performance
- `launcher/` (`pixcell_launcher.py`, `package_installer.py`, `PixCell-Installer.zip`, `launcher/tests/`) -> **`pixcell-launcher`**
- `platform/backend/annotator_platform/services/slides.py`, `tools/lif_conversion/` -> **`pixcell-images`**
- `platform/frontend/` (`src/`, `package.json`, `vite.config.ts`, `tsconfig.json`, `e2e/`, `dist/` builds) -> **`pixcell-frontend`**
- Speed budgets (`skills/pixcell-performance/budgets.md`), benchmark harness (`platform/scripts/bench/`), `data/artifacts/benchmarks/` -> **`pixcell-performance`**

### QA
- `platform/tests/`, `astroseg/tests/`, `tools/lif_conversion/tests/`, `platform/scripts/verify_six_folders.py`, `platform/scripts/e2e_server.py`, future `.github/workflows/` -> **`pixcell-qa-review`** (strictly read-only during diff review)

## Privacy & Deferred Areas

- **Never** hardcode personal SSH usernames, passwords, tokens, or private key paths in repository files or skills.
- Frontend redesign, broad security hardening, and biological benchmark studies are deferred unless explicitly requested; preserve existing API contracts, auth checks, and scientific invariants.
