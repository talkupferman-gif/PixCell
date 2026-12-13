---
name: pixcell-release
description: Orchestrates the PixCell GitHub-first release cycle, cluster development/ synchronization, staging verification, promotion to live main/ with versions/ snapshots, and rollback. Use when preparing, promoting, verifying, or rolling back a PixCell release.
---

# PixCell Release Engineer (`pixcell-release`)

## Purpose & Scope

- **Owns:**
  - `platform/scripts/promote_to_main.py`
  - `platform/scripts/release_control.py`
  - `platform/scripts/verify_release_on_cluster.py`, `platform/scripts/verify_stage1_release.py`, `platform/scripts/open_stage1_staging.ps1`
  - Cluster `development/` git sync with GitHub `origin/main` (**upload / sync** = building copy)
  - Cluster `versions/` snapshot hygiene (retain last **4** platform-only snapshots; prune oldest to `_trash/`)
  - Official promote/rollback of live cluster `main/` (**official version update**)
  - Release and rollback procedures documented in `LAYOUT.md`

## Command Language

| User wording | Meaning | Target |
|---|---|---|
| Upload / sync (to cluster) | Pull GitHub `main` into the building **app** checkout | Cluster `development/` (sparse: no `skills/` / `AGENTS.md` / `launcher/`) |
| Official version update / promote | Install accepted build as live app + snapshot | Cluster `main/` + `versions/` |
| Rollback | Restore a `versions/` snapshot into live `main/` | Cluster `main/` |
| Agent-rule sync (separate) | Update version-independent agent operating rules | Cluster **project root** `AGENTS.md` + `skills/` mirror (from GitHub `.cursor/skills/`) |

Cluster `AGENTS.md` + `skills/` are **not** part of upload or promote. Do not copy them into `development/`. When the user asks to update agent rules on the cluster, sync GitHub `.cursor/skills/` → project-root `skills/` (and `AGENTS.md`) next to the six folders.

## Out of Scope / Handoffs

- Implementing feature or bugfix code -> owning specialist (`pixcell-ml`, `pixcell-backend`, `pixcell-annotations`, `pixcell-images`).
- Diff review & test suite execution -> `pixcell-qa-review`.
- Live DB backups & data migrations -> `pixcell-data`.
- Windows `PixCell.exe` builds -> `pixcell-launcher`.
- Slurm / active-lease troubleshooting -> `pixcell-cluster`.

## Non-Negotiable Invariants

1. **GitHub-first source of truth:** Never edit live cluster `main/` directly. Every promoted change must be committed and pushed to GitHub `main` first, then pulled into cluster `development/` (`git pull --ff-only` once `development/` tracks `origin/main`). Keep `development/` sparse so `skills/`, `AGENTS.md`, `launcher/`, and `.cursor/` stay out of the building tree; agent-rule updates sync GitHub `.cursor/skills/` → cluster project-root `skills/` plus `AGENTS.md`; Windows installer updates go to `main/launcher/PixCell-Installer.zip` only.
2. **Release label standard:** Use short, descriptive kebab-case labels (e.g., `tile-grid-update`, `yolo11-adapter`) producing `versions/<YYYY-MM-DD>_<label>/`.
3. **Promote assumes Development was already tested:** When Segev/Tal ask to promote, they have already assessed the `development/` build. **Do not** re-run the full pytest suite or block on hundreds of tests. Clean promote checklist only:
   - Confirm `development/` matches the intended GitHub commit and `platform/frontend/dist/index.html` exists (group-readable per `pixcell-cluster`).
   - Optional fast `verify_six_folders.py` against **`development/staging/`** only if something looks structurally wrong — never against live `data/`, and never as a multi-minute substitute for user testing.
   - Keep `development/` browsable: `staging/` is the isolated **data** tree only. Do not leave setup scripts or setup logs in `development/` root (use `data/artifacts/jobs/<label>/` or `_trash/…` per `AGENTS.md`).
4. **Live verification AFTER promote (strictly read-only):**
   - Confirm `/api/health` responds cleanly on the running pilot job.
   - Run a read-only SQLite check confirming the project list loads from `data/annotator.db`.
5. **Manifest & rollback integrity:** Target `versions/<YYYY-MM-DD>_<label>/release.json` contract records `git_commit`, `label`, timestamp, and checksums; verify checksums before restoring a snapshot on rollback. Retain 4 snapshots in `versions/` and move excess oldest snapshots to `_trash/`.
6. **`astroseg/` change handling:** `versions/` snapshots contain `platform/` only. Whenever a release also modifies `astroseg/`, explicitly sync `development/astroseg/` -> `main/astroseg/`, log the `astroseg` git commit, and warn the user that `promote_to_main.py rollback` only reverts `platform/`.

## Workflow Checklist

- [ ] **Hard stop:** obtain explicit approval before `git push origin main` (QA targeted tests belong there, not at promote time).
- [ ] **Upload:** pull GitHub `main` into cluster `development/` (only when the user asked to upload/sync; keep sparse excludes for `skills/` + `AGENTS.md` + `launcher/`). Confirm `platform/frontend/dist/index.html` is built; user may open `development/` to inspect app changes vs live.
- [ ] Check active leases (`pixcell-cluster`) and wait for an idle window (or clear only the requester's lease when they explicitly asked to promote now).
- [ ] **Hard stop (official version update):** obtain explicit approval from **Segev or Tal** before running `promote_to_main.py promote <label>` (or `rollback <snapshot>`). Skip full pytest re-runs.
- [ ] **Run promote on a compute node via `sbatch` / `submit_job.py`** (`elscn.q`, log under `data/artifacts/jobs/<label>/`). **Never** leave a multi-minute promote/health loop on LoginServer — ELSC shares that node. `promote_to_main.py` probes pilot health with `srun --jobid <pilot> --overlap` after clearing `SLURM_*` so the check works from the outer promote job. Stop the live pilot first if the script reports wait-for-pilot (it refuses while `service.job` / clients are active). After success, enforce `habib-lab` group perms on `main/platform` and `versions/<snapshot>/` (`pixcell-cluster`).
- [ ] Run read-only post-promote health + SQLite project-list check (short SSH only).

## Mandatory Verification

After promote (read-only live check):
- Verify `/api/health` on the pilot node and read-only `SELECT count(*) FROM projects` on `data/annotator.db`.

## Hard Stops

**ALWAYS stop and ask** (approver for promote/rollback: **Segev or Tal**) before:
- Running `git push origin main`
- Syncing / uploading into cluster `development/`
- Writing to cluster `main/` (including syncing `astroseg/`)
- Running `python3 main/platform/scripts/promote_to_main.py promote ...` or `rollback ...`
