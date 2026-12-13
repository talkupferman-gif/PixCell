# PixCell Agent Operating Rules

PixCell is the lab's astrocyte and microglia annotation and segmentation platform. Development is organized as a **16-skill R&D squad** under [`.cursor/skills/`](.cursor/skills/).

## Skill Discovery

- Project skills live in [`.cursor/skills/`](.cursor/skills/) so Cursor discovers and can use them for this repository.
- Always-applied rules in this file still apply. Prefer starting real work with `pixcell-lead`.
- Hybrid gates below still apply when the work matches (QA / cluster / release), even if a skill was auto-selected.

## Mandatory Session Start

- For any new build, feature, bugfix, or refactor, **start with `pixcell-lead`** (`.cursor/skills/pixcell-lead/SKILL.md`).
- Skip the intake interview only for pure Q&A or tiny 1-line typo fixes.
- Load / follow the specialist skill(s) that match the work (user selection during intake, or Cursor skill discovery from descriptions).

## Mandatory Skill Gates (Hybrid)

These gates are mandatory when the work matches:

- **Before any commit proposal or `git push origin main`:** load and run `pixcell-qa-review` (targeted tests for the diff — not a full-suite promote gate).
- **Any ELSC / Slurm / live-path / SSH cluster work:** load `pixcell-cluster` and follow user-skill `submit-job-cluster` SSH safety (batch SSH, never kill mid-call, **always** end with `cluster_ssh_check.ps1 -Clean` — Cursor agents otherwise leave stale `@notty` sessions that fill the 160-process login cap).
- **Any upload/sync into cluster `development/` or official promote/rollback:** load `pixcell-release`.

## Official Code-to-Cluster Workflow (GitHub-First)

1. Edit and test locally in this repository.
2. For normal feature work before push: run `pixcell-qa-review` on the `git diff` and **targeted** tests. For a **routine version update** (user already assessed Development and asks to ship), skip Independent Reviewer / heavy tests.
3. **Hard stop:** get explicit approval from **Segev or Tal** before writing to GitHub `main`, cluster `development/`, or live `main/`. One approval for “update the version” / push+sync+promote covers all three steps in that turn — do not re-ask between them. Never auto-push or auto-promote without that wording.
4. **Upload / sync** (building copy only): pull GitHub `main` into cluster `development/` for **app trees only** (`platform/`, `astroseg/`, `tools/`, `docs/`, plus app root files such as `README.md` / `LAYOUT.md`). Do **not** treat `.cursor/skills/`, `AGENTS.md`, or `launcher/` as part of upload (`launcher/` ships only via `main/launcher/PixCell-Installer.zip`). Configure sparse-checkout **only on the cluster** (`git sparse-checkout set --no-cone …`); never rewrite `.git/info/sparse-checkout` from Windows (literal-`n` corruption empties `platform/scripts/` and breaks Dev Open with exit 127). After sync, require `development/platform/scripts/start_pilot.sh` on disk.
5. Seconds-only gate: `platform/scripts/promote_to_main.py check` (six roots, `current` → `main`, `development/platform/frontend/dist/index.html`). Do **not** re-run hundreds of pytest cases or block on `verify_six_folders.py` for routine promotes.
6. **Official version update:** run `platform/scripts/promote_to_main.py promote <label>` on a **compute node** via `sbatch` / `submit_job.py` (never a long loop on LoginServer). Script **force-promotes** (no idle-client wait), swaps `main/platform`, restarts pilot, and finishes the `versions/` snapshot **in the background** after main is already live. Target ceremony **2–5 minutes**. Owned by `pixcell-release` + `pixcell-cluster` (`habib-lab` perms).
7. No mandatory post-promote health wait. Optional `/api/health` or read-only SQLite check only if the user asks.

**Cluster agent rules (version-independent):** On ELSC, live `AGENTS.md` + a `skills/` mirror sit at the **project root** next to the six folders (synced from GitHub `.cursor/skills/`). Edits and syncs for agent rules go **only** there — never into `development/skills/` or `development/AGENTS.md`. Keep the `development/` checkout sparse so `skills/`, `AGENTS.md`, `launcher/`, and `.cursor/` stay absent from the building tree (skills remain in GitHub under `.cursor/skills/`; the Windows zip is updated under `main/launcher/` only).

## Six-Folder Cluster Contract (`LAYOUT.md`)

Project root on ELSC: `/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`

- `current -> main/` — Live **deployed** application (`platform/`, `astroseg/`, `launcher/`, `venv/`, `tools/`, `docs/`). Never edit directly; only via promote.
- `development/` — **Building** editable **app** source and isolated staging (`development/staging/`). Tracks GitHub `origin/main` with a sparse checkout that **excludes** `skills/`, `AGENTS.md`, `launcher/`, and `.cursor/` (cluster root keeps `AGENTS.md` + `skills/` mirror; Windows installer lives under `main/launcher/`).
- `versions/` — Last **4** platform-only rollback snapshots (`<YYYY-MM-DD>_<label>/` with `platform/` and `release.json`). Prune oldest to `_trash/`.
- `data/` — Version-independent live state (`annotator.db`, `config.yaml`, `working/`, `artifacts/`, `longterm/`, `runtime/`, `backups/`).
- `models/` — Published weights (`models/part1/<name>/`, later `part2/`). Part-1 app Save may overwrite the same name in place after UI confirmation.
- `train/` — Training runs in `train/part1/<YYYY-MM-DD>_HHMM_<label>/` (24-hour clock); Part 2 later under `train/part2/`.
- `_trash/` — Quarantine directory. Permanent deletion (`rm -rf`) requires separate explicit user confirmation.

## Path Creation Rule

- Nested files and folders are fine **inside** the six cluster roots, `_trash/`, and existing repo trees (`platform/`, `astroseg/`, `launcher/`, `tools/`, `.cursor/skills/`, `docs/`, plus root docs like `AGENTS.md`, `LAYOUT.md`, `README.md`, and tests as they already exist).
- **Stop and ask** before creating any **new top-level home** outside that set.
- Planned extras mentioned in skills (`docs/decisions/`, `platform/scripts/bench/`, `data/artifacts/benchmarks/`, `docs/researchers/`, `docs/developers/`, `.cursor/skills/*/scripts/check_docs.py`, etc.) stay as **plans only**. Create them only when the user explicitly asks for that work.

## Visible Tree Cleanliness (No Leftover Helpers/Logs)

Keep browsable trees tidy. Agents must **not** leave helper scripts, one-off installers, or job logs where people browse the project.

- **Forbidden drop zones** for temp helpers/logs: project root, `development/` root, `main/` root, `models/`, `train/` root, and next to `AGENTS.md` / `LAYOUT.md` / `README.md`.
- **Allowed homes for ephemeral cluster work:**
  - Slurm / one-off job logs and helper scripts → `data/artifacts/jobs/<job_id_or_label>/` (create the folder first), **or** `_trash/<YYYY-MM-DD>_<label>/` if the artifact is disposable
  - Pilot service logs → `data/runtime/service-%j.log` only
  - Training run logs → under that run’s `train/<YYYY-MM-DD>_HHMM_<label>/`
- After a one-off finishes, **remove or quarantine** uploaded helper scripts from any visible tree (prefer move to `_trash/…`). Do not leave `_setup_*.sh`, `*-setup*.log`, or similar beside `development/staging/` or source folders.
- `development/staging/` holds the **staging data tree only** (`config.yaml`, `annotator.db`, `working/`, `artifacts/`, …) — not setup scripts or setup logs.

## Universal Hard-Stop Gates

Always **stop and ask the user** before:
1. Writing to or modifying anything under cluster `main/` or `data/`.
2. Running `platform/scripts/promote_to_main.py` (`promote` or `rollback`). Approver may be **Segev or Tal**.
3. Pushing commits to GitHub `origin/main`.

When Segev or Tal give **one** explicit approval that covers push + upload/sync + promote in the same request, that single approval satisfies items 1–3 for that release turn (still never write live `data/` without a separate ask).

## Strict Path Ownership Matrix

If a specialist needs to modify a file outside its owned paths, it MUST stop and escalate through `pixcell-lead` so the user can load the owning skill.

### Lead and documentation
- `AGENTS.md`, `.cursor/skills/` (skill definitions), `docs/decisions/` -> **`pixcell-lead`** for `AGENTS.md` / decisions; each skill folder is owned by that named skill (lead never edits application code)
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
- Speed budgets (`.cursor/skills/pixcell-performance/budgets.md`), benchmark harness (`platform/scripts/bench/`), `data/artifacts/benchmarks/` -> **`pixcell-performance`**

### QA
- `platform/tests/`, `astroseg/tests/`, `tools/lif_conversion/tests/`, `platform/scripts/verify_six_folders.py`, `platform/scripts/e2e_server.py`, future `.github/workflows/` -> **`pixcell-qa-review`** (strictly read-only during diff review)

## Privacy & Deferred Areas

- **Never** hardcode personal SSH usernames, passwords, tokens, or private key paths in repository files or skills.
- Frontend redesign, broad security hardening, and biological benchmark studies are deferred unless explicitly requested; preserve existing API contracts, auth checks, and scientific invariants.
