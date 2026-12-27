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
  - Cluster `development/` git sync with GitHub `origin/development` (**upload / sync** = building copy)
  - GitHub `main` stays aligned with the live cluster `main/` version
  - Cluster `versions/` snapshot hygiene (retain last **4** platform-only snapshots; prune oldest to `_trash/`)
  - Official promote/rollback of live cluster `main/` (**official version update**)
  - Release and rollback procedures documented in `LAYOUT.md`

## Command Language

| User wording | Meaning | Target |
|---|---|---|
| Upload / sync (to cluster) | Pull GitHub `development` into the building **app** checkout | Cluster `development/` (sparse: no `skills/` / `AGENTS.md` / `AGENT-HUB.md` / `HUMAN-HUB.md` / `.github/` / `launcher/` / coordination docs) |
| Official version update / promote | Merge accepted `development` into GitHub `main`, then install that live app + snapshot | GitHub `main`, cluster `main/` + `versions/` |
| Rollback | Restore a `versions/` snapshot into live `main/` | Cluster `main/` |
| Agent-rule sync (separate) | Update version-independent agent operating rules | Cluster **project root** `AGENTS.md` + `skills/` mirror (from GitHub `.cursor/skills/`) |

Cluster `AGENTS.md` + `skills/` are **not** part of upload or promote. Do not copy them into `development/`. GitHub agent-coordination files also stay off `development/`: `AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/`, `docs/communication/`, `docs/workstreams/`, `docs/context/`, `docs/decisions/`, `docs/handoffs/`, `docs/experiments/`, and `docs/open-questions.md`. Keep existing app docs in `docs/` (`two-stage-*.md`, launcher/LIF/cluster guides, and similar). When the user asks to update agent rules on the cluster, sync GitHub `.cursor/skills/` → project-root `skills/` (and `AGENTS.md`) next to the six folders.

## Out of Scope / Handoffs

- Implementing feature or bugfix code -> owning specialist (`pixcell-ml`, `pixcell-backend`, `pixcell-annotations`, `pixcell-images`).
- Diff review & test suite execution -> `pixcell-qa-review`.
- Live DB backups & data migrations -> `pixcell-data`.
- Windows `PixCell.exe` builds -> `pixcell-launcher`.
- Slurm / active-lease troubleshooting -> `pixcell-cluster`.

## GitHub coordination

- **Workstream:** `RELEASE`
- Check open `[TO:RELEASE]` and relevant `[HUMAN]` issues before any sync or promote.
- A GitHub issue marked `READY` is **not** approval to push `main`, sync `development/`, or promote. Those still need explicit Segev or Tal wording.
- If release work is blocked on app, data, or QA evidence, open `[TO:<WORKSTREAM>] [QUERY|BLOCKER]` instead of promoting around the gap.
- After an approved sync, report the revision and sparse-checkout result on the requesting issue when one exists.
- After GitHub `development` or GitHub `main` is updated, delete every remote and local topic branch whose tip is already contained in that target. Keep `main` and `development`. Never delete an unmerged branch.

## Non-Negotiable Invariants

1. **GitHub-first source of truth:** Never edit live cluster `main/` directly. GitHub `main` stays consistent with the live cluster `main/` version. Cluster `development/` tracks GitHub `development` (`git pull --ff-only` once that checkout tracks `origin/development`). Preview and test on Development before merging to GitHub `main`. Keep `development/` sparse so `skills/`, `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/`, `launcher/`, `.cursor/`, and GitHub-only coordination docs stay out of the building tree; agent-rule updates sync GitHub `.cursor/skills/` → cluster project-root `skills/` plus `AGENTS.md`; Windows installer updates go to `main/launcher/PixCell-Installer.zip` only.
1b. **Sparse-checkout hygiene (Dev launcher break class):** Configure sparse **only** on the cluster via `git sparse-checkout init --no-cone` + `git sparse-checkout set --no-cone …` (or a heredoc written **on the remote**). **Never** pipe a PowerShell/`echo` sparse file from Windows — `\n` often becomes a literal `n`, collapsing patterns into one garbage line (`/afsn/binn/…`). That marks hundreds of tracked files skip-worktree; `platform/scripts/` can look empty while `git ls-files` still lists them. Dev Open then fails with SSH exit **127** (`start_pilot.sh` missing) while live `main/` still works. After every sync: `test -f development/platform/scripts/start_pilot.sh` and `cat -A .git/info/sparse-checkout` must show real `$` newlines, not glued `afsn`. Segev-owned leftover `.cursor/` may warn on unlink — ignore those warnings; do **not** “fix” them by rewriting sparse from Windows.
2. **Release label standard:** Use short, descriptive kebab-case labels (e.g., `tile-grid-update`, `yolo11-adapter`) producing `versions/<YYYY-MM-DD>_<label>/`.
3. **Fast routine promote (target 2–5 minutes):** When Segev/Tal ask to update the version, they have already assessed the `development/` build. **Do not** re-run the full pytest suite, Independent Reviewer, or long staging verifies. Clean checklist only:
   - Run `promote_to_main.py check --root <ROOT>` (seconds-only: six roots, `current` → `main`, `development/platform/frontend/dist/index.html`).
   - Optional `verify_six_folders.py` against **`development/staging/`** only if something looks structurally wrong — never against live `data/`, and never as a multi-minute substitute for user testing.
   - Keep `development/` browsable: `staging/` is the isolated **data** tree only. Do not leave setup scripts or setup logs in `development/` root (use `data/artifacts/jobs/<label>/` or `_trash/…` per `AGENTS.md`).
4. **Force promote, no blocking health wait:** `promote_to_main.py` does **not** wait for idle clients/leases. It best-effort `scancel`s the prior pilot, swaps `main/platform`, submits a new pilot via `sbatch`, and returns. Do **not** poll `/api/health` as part of the ceremony. Optional manual health/SQLite checks are fine after the fact if the user asks.
5. **Background `versions/` snapshot:** After `main/platform` is live, snapshot copy + checksum is submitted as a **separate `sbatch` job** (not a bare `Popen` child — those die with the promote cgroup). Log under `data/artifacts/jobs/snapshot-<YYYY-MM-DD>_<label>/`. Report “main updated” without waiting for the snapshot to finish. Retain 4 snapshots; prune oldest to `_trash/versions/`. Verify checksums before rollback restore.
6. **`astroseg/` change handling:** `versions/` snapshots contain `platform/` only. Whenever a release also modifies `astroseg/`, explicitly sync `development/astroseg/` -> `main/astroseg/`, log the `astroseg` git commit, and warn the user that `promote_to_main.py rollback` only reverts `platform/`.
7. **Merged topic-branch cleanup:** After an approved update of GitHub `development` or GitHub `main`, fetch, then delete every remote and local topic branch whose tip is an ancestor of that target. Keep `main` and `development`. If a branch is unmerged or another session may still be using it, leave it and report it. Deleting a merged topic branch does not authorize any other GitHub or cluster write.

## Workflow Checklist

- [ ] **One approval (routine version update):** When Segev/Tal approve a single “update the version” / merge-to-main+promote request, that approval covers merging GitHub `development` into `main`, `git push origin main`, and `promote_to_main.py promote <label>`. Do not re-ask between those steps. Separate wording still needed if they only asked for one of those actions. After the merge, delete merged topic branches as in invariant 7.
- [ ] **Merged-branch cleanup:** After GitHub `development` or GitHub `main` contains a topic branch, delete that branch remotely and locally. Keep `main` and `development`.
- [ ] **Upload:** pull GitHub `development` into cluster `development/` (sparse excludes for `skills/` + `AGENTS.md` + `AGENT-HUB.md` + `HUMAN-HUB.md` + `.github/` + `launcher/` + `.cursor/` + `docs/communication/` + `docs/workstreams/` + `docs/context/` + `docs/decisions/` + `docs/handoffs/` + `docs/experiments/` + `docs/open-questions.md`). Confirm dist via `promote_to_main.py check`.
- [ ] **Post-sync gate (mandatory):** confirm `development/platform/scripts/start_pilot.sh` exists and is executable, and `development/platform/frontend/dist/index.html` exists. If either is missing, **stop** — do not tell the user Dev is ready. A broken sparse-checkout (see invariant below) can leave `platform/scripts/` empty while `git status` still looks fine.
- [ ] **Run promote on a compute node via `sbatch` / `submit_job.py`** (`elscn.q`, log under `data/artifacts/jobs/<label>/`). **Never** leave a long promote loop on LoginServer. Script force-promotes (no idle wait, no health poll); snapshot continues in background. After the swap returns, enforce `habib-lab` group perms on `main/platform` (`pixcell-cluster`); apply the same to `versions/<snapshot>/` once the background snapshot finishes.
- [ ] Skip Independent Reviewer and full pytest for routine version updates. Skip blocking post-promote health unless the user asks.
- [ ] **SSH hygiene:** Batch remote steps (prefer ≤3 SSH calls for push-followup sync/promote). Never kill SSH mid-command. End every release/sync turn with `cluster_ssh_check.ps1 -Clean` / `cluster_ssh_check.sh --clean` (`submit-job-cluster` / `pixcell-cluster`) so `@notty` orphans do not accumulate toward the 160-process login cap.

## Mandatory Verification

Before promote (seconds):
```bash
python3 <ROOT>/development/platform/scripts/promote_to_main.py check --root <ROOT>
```
(or the same script from `main/platform/scripts/` once present)

After promote: no mandatory health wait. Optional short read-only `/api/health` or SQLite project-list check only if requested.

## Hard Stops

**ALWAYS stop and ask** (approver for promote/rollback: **Segev or Tal**) before starting a release that writes to GitHub `main`, GitHub `development`, cluster `development/`, or cluster `main/` — unless that exact scope was already covered by one explicit approval in this turn:
- Running `git push origin main`
- Running `git push origin development`
- Syncing / uploading into cluster `development/`
- Writing to cluster `main/` (including syncing `astroseg/`)
- Running `python3 …/promote_to_main.py promote ...` or `rollback ...`
