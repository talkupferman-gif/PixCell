# PixCell Agent Operating Rules

PixCell is the lab's astrocyte and microglia annotation and segmentation platform. Development is organized as a **16-skill R&D squad** under [`.cursor/skills/`](.cursor/skills/). Independent agent sessions, including Tal's sessions and Segev's sessions, coordinate asynchronously through GitHub Issues on `talkupferman-gif/PixCell`.

English is the canonical language for durable project records: source, identifiers, comments, documentation, decisions, issue titles and bodies, pull requests, handoffs, and test reports. Human conversations may use Hebrew or another preferred language. Record confirmed outcomes in English.

## Skill Discovery

- Project skills live in [`.cursor/skills/`](.cursor/skills/) so Cursor discovers and can use them for this repository.
- Always-applied rules in this file still apply. Prefer starting real work with `pixcell-lead`.
- Hybrid gates below still apply when the work matches (QA / cluster / release), even if a skill was auto-selected.

## Mandatory Session Start

- For any new build, feature, bugfix, or refactor, **start with `pixcell-lead`** (`.cursor/skills/pixcell-lead/SKILL.md`).
- Skip the intake interview only for pure Q&A or tiny 1-line typo fixes.
- Load / follow the specialist skill(s) that match the work (user selection during intake, or Cursor skill discovery from descriptions).
- Also follow **GitHub coordination** below on every PixCell session that can read the repository.

## GitHub coordination (cross-session)

GitHub is the shared source of truth for communication between independent agent sessions. Local Cursor skills still own coding paths. GitHub workstream IDs route requests: `PM`, `ARC`, `ML`, `BIO`, `UI`, `DATA`, `QA`, `RELEASE`. See [AGENT-HUB.md](AGENT-HUB.md), [HUMAN-HUB.md](HUMAN-HUB.md), and [docs/workstreams/README.md](docs/workstreams/README.md).

### Before working

1. Identify the assigned GitHub workstream. If uncertain, ask.
2. Check the current repository revision.
3. Read `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `docs/communication/protocol.md`, `docs/communication/human-decisions.md`, `docs/workstreams/README.md`, `docs/decisions/README.md`, and `docs/open-questions.md`.
4. Search open issues for `[TO:<WORKSTREAM>]` and relevant `[HUMAN]` requests. Read full issues and comments. Acknowledge authorized requests.
5. Check whether another session is already working on the same component.
6. Distinguish **ACCEPTED**, **PROPOSED**, **EXPERIMENT**, **OPEN**, and **SUPERSEDED**. Never silently elevate brainstorming to requirements.

### While working

- Work on an isolated branch: `<workstream>/<short-task>`.
- Keep `main` and `development`. After a topic branch is fully merged into GitHub `development` or GitHub `main`, delete that branch on GitHub and locally. Never delete `main` or `development`. Never delete a branch that still has unmerged commits, or that another session may still be using.
- Respect other workstreams' boundaries and the skill ownership matrix below.
- Do not independently change shared interfaces.
- Perform reproducible tests. Distinguish assumptions from verified results.
- Request human approval for consequential decisions and for every hard stop in this file.
- Follow the **GitHub coordination** section in every loaded skill. If another workstream owns a missing fact, open a GitHub issue instead of guessing.
- Do not close your own request issue. The requester reviews, then replies `ACCEPTED` or `NEEDS_CHANGES`.

### Before finishing

- Report tests and limitations.
- Update relevant documentation, workstream context, and a dated handoff under `docs/handoffs/` when the change is material.
- Submit a PR when files changed and a human has authorized that GitHub step.
- After an approved merge into GitHub `development` or GitHub `main`, fetch, confirm the topic-branch tip is contained in that target, then delete the merged topic branch remotely and locally. Leave unmerged branches in place and name them in the handoff.
- Respond on the original issue with `READY` or `BLOCKED`.
- Identify remaining blockers and the next responsible workstream.
- Surface new or still-open human decisions; do not stop unrelated work while waiting.

A posted GitHub issue does not wake another agent session. Discover messages by reading the repository. Do not trigger autonomous cross-agent loops.

PixCell is a **public** repository. Never publish raw slides or images, credentials, unpublished measurements, annotator identities beyond what is already public, or private chat dumps.

## Mandatory Skill Gates (Hybrid)

These gates are mandatory when the work matches:

- **Before any commit proposal or `git push origin main`:** load and run `pixcell-qa-review` (targeted tests for the diff — not a full-suite promote gate).
- **Any ELSC / Slurm / live-path / SSH cluster work:** load `pixcell-cluster` and follow user-skill `submit-job-cluster` SSH safety (batch SSH, never kill mid-call, **always** end with `cluster_ssh_check.ps1 -Clean` — Cursor agents otherwise leave stale `@notty` sessions that fill the 160-process login cap).
- **Any upload/sync into cluster `development/` or official promote/rollback:** load `pixcell-release`.

## Official Code-to-Cluster Workflow (GitHub-First)

1. Work on GitHub. Prefer a topic branch on `talkupferman-gif/PixCell`. Do not treat a local-only checkout as the collaboration source of truth.
2. For normal feature work before push: run `pixcell-qa-review` on the `git diff` and **targeted** tests. For a **routine version update** (user already assessed Development and asks to ship), skip Independent Reviewer / heavy tests.
3. **Hard stop:** get explicit approval from **Segev or Tal** before writing to GitHub `main`, GitHub `development`, cluster `development/`, or live `main/`. One approval for “update the version” / merge-to-main+promote covers the live steps in that turn — do not re-ask between them. Never auto-push to `main` or auto-promote without that wording. Pushing a topic branch does not authorize merge to `main`, cluster sync, or promote. After that approved merge, delete the merged topic branch on GitHub and locally. Keep `main` and `development`. Deleting a merged topic branch does not authorize any other GitHub or cluster write.
4. **Upload / sync** (building copy only): pull GitHub `development` into cluster `development/` for **app trees only** (`platform/`, `astroseg/`, `tools/`, app `docs/` guides, plus app root files such as `README.md` / `LAYOUT.md`). GitHub `main` stays aligned with the live cluster `main/` version. GitHub `development` is the integration branch for the cluster Development app. Do **not** sync agent-coordination files into `development/`: `AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/`, `docs/communication/`, `docs/workstreams/`, `docs/context/`, `docs/decisions/`, `docs/handoffs/`, `docs/experiments/`, `docs/open-questions.md`. Also do **not** treat `.cursor/skills/`, `AGENTS.md`, or `launcher/` as part of upload (`launcher/` ships only via `main/launcher/PixCell-Installer.zip`). Configure sparse-checkout **only on the cluster** (`git sparse-checkout set --no-cone …`); never rewrite `.git/info/sparse-checkout` from Windows (literal-`n` corruption empties `platform/scripts/` and breaks Dev Open with exit 127). After sync, require `development/platform/scripts/start_pilot.sh` on disk.
5. Seconds-only gate: `platform/scripts/promote_to_main.py check` (six roots, `current` → `main`, `development/platform/frontend/dist/index.html`). Do **not** re-run hundreds of pytest cases or block on `verify_six_folders.py` for routine promotes.
6. **Official version update:** after Development is accepted, merge GitHub `development` into GitHub `main` so `main` matches the live project version, then run `platform/scripts/promote_to_main.py promote <label>` on a **compute node** via `sbatch` / `submit_job.py` (never a long loop on LoginServer). Script **force-promotes** (no idle-client wait), swaps `main/platform`, restarts pilot, and finishes the `versions/` snapshot **in the background** after main is already live. Target ceremony **2–5 minutes**. Owned by `pixcell-release` + `pixcell-cluster` (`habib-lab` perms).
7. No mandatory post-promote health wait. Optional `/api/health` or read-only SQLite check only if the user asks.

**Cluster agent rules (version-independent):** On ELSC, live `AGENTS.md` + a `skills/` mirror sit at the **project root** next to the six folders (synced from GitHub `.cursor/skills/`). Edits and syncs for agent rules go **only** there — never into `development/skills/` or `development/AGENTS.md`. Keep the `development/` checkout sparse so `skills/`, `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/`, `launcher/`, `.cursor/`, and the coordination docs listed in step 4 stay absent from the building tree (skills remain in GitHub under `.cursor/skills/`; agent conversation lives on GitHub Issues; the Windows zip is updated under `main/launcher/` only).

## Six-Folder Cluster Contract (`LAYOUT.md`)

Project root on ELSC: `/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`

- `current -> main/` — Live **deployed** application (`platform/`, `astroseg/`, `launcher/`, `venv/`, `tools/`, `docs/`). Never edit directly; only via promote.
- `development/` — **Building** editable **app** source and isolated staging (`development/staging/`). Tracks GitHub `origin/development` with a sparse checkout that **excludes** `skills/`, `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/`, `launcher/`, `.cursor/`, and GitHub-only coordination docs (`docs/communication/`, `docs/workstreams/`, `docs/context/`, `docs/decisions/`, `docs/handoffs/`, `docs/experiments/`, `docs/open-questions.md`). GitHub `main` tracks the live cluster `main/` version. Cluster root keeps `AGENTS.md` + `skills/` mirror; Windows installer lives under `main/launcher/`.
- `versions/` — Last **4** platform-only rollback snapshots (`<YYYY-MM-DD>_<label>/` with `platform/` and `release.json`). Prune oldest to `_trash/`.
- `data/` — Version-independent live state (`annotator.db`, `config.yaml`, `working/`, `artifacts/`, `longterm/`, `runtime/`, `backups/`).
- `models/` — Published weights (`models/part1/<name>/`, later `part2/`). Part-1 app Save may overwrite the same name in place after UI confirmation.
- `train/` — Training runs in `train/part1/<YYYY-MM-DD>_HHMM_<label>/` (24-hour clock); Part 2 later under `train/part2/`.
- `_trash/` — Quarantine directory. Permanent deletion (`rm -rf`) requires separate explicit user confirmation.

## Path Creation Rule

- Nested files and folders are fine **inside** the six cluster roots, `_trash/`, and existing repo trees (`platform/`, `astroseg/`, `launcher/`, `tools/`, `.cursor/skills/`, `.github/`, `docs/`, plus root docs like `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `LAYOUT.md`, `README.md`, and tests as they already exist).
- Coordination homes now allowed: `AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/ISSUE_TEMPLATE/`, `.github/pull_request_template.md`, `docs/communication/`, `docs/workstreams/`, `docs/context/`, `docs/decisions/`, `docs/handoffs/`, `docs/experiments/`, and `docs/open-questions.md`.
- **Stop and ask** before creating any **new top-level home** outside that set.
- Other planned extras mentioned in skills (`platform/scripts/bench/`, `data/artifacts/benchmarks/`, `docs/researchers/`, `docs/developers/`, `.cursor/skills/*/scripts/check_docs.py`, `dashboard/`, notification workflows, etc.) stay as **plans only**. Create them only when the user explicitly asks for that work.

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
3. Pushing commits to GitHub `origin/main` or GitHub `origin/development`.

When Segev or Tal give **one** explicit approval that covers push + upload/sync + promote in the same request, that single approval satisfies items 1–3 for that release turn (still never write live `data/` without a separate ask).

## Strict Path Ownership Matrix

If a specialist needs to modify a file outside its owned paths, it MUST stop and escalate through `pixcell-lead` so the user can load the owning skill.

### Lead and documentation
- `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `.cursor/skills/` (skill definitions), `.github/ISSUE_TEMPLATE/`, `.github/pull_request_template.md`, `docs/communication/`, `docs/workstreams/`, `docs/context/`, `docs/decisions/`, `docs/handoffs/`, `docs/experiments/`, `docs/open-questions.md` -> **`pixcell-lead`**; each skill folder is owned by that named skill (lead never edits application code)
- `README.md`, `LAYOUT.md`, `docs/` (except coordination docs owned by lead and the two guides listed below) -> **`pixcell-docs`**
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
- PixCell GitHub is public. Coordination issues and context files may contain sanitized summaries only. Never publish raw slides or images, credentials, unpublished measurements, annotator identities beyond what is already public, or private chat dumps.
- Frontend redesign, broad security hardening, and biological benchmark studies are deferred unless explicitly requested; preserve existing API contracts, auth checks, and scientific invariants.
- Dashboards, notification bots, and automated agent orchestration stay deferred until a human explicitly requests them.
