---
name: pixcell-cluster
description: Manages ELSC HUJI cluster operations, Slurm CPU/GPU job scheduling, shared compute-node leases in data/runtime/, log hygiene, and SSH cleanup. Use when submitting or debugging Slurm jobs, inspecting cluster runtime state, or modifying pilot scripts and scheduler code.
---

# PixCell ELSC Cluster Engineer (`pixcell-cluster`)

## Purpose & Scope

- **Owns:**
  - Cluster `data/runtime/` (`service.job`, `clients/`, `locks/`, `port`, `service-*.log`)
  - `platform/scripts/start_pilot.sh`, `platform/scripts/serve_pilot.sh`, `platform/scripts/cluster_pilot.py`, `platform/scripts/preview_runtime.py`
  - `platform/backend/annotator_platform/scheduler/`
  - Helper script: [scripts/ssh_cleanup_check.ps1](scripts/ssh_cleanup_check.ps1)

## Out of Scope / Handoffs

- ML model code & PyTorch DataLoader efficiency -> `pixcell-ml`.
- Code promotion & `versions/` rollback -> `pixcell-release`.
- Database backups & `data/` migrations -> `pixcell-data`.
- Windows `PixCell.exe` launcher packaging -> `pixcell-launcher`.

## GitHub coordination

- **Workstream:** `DATA` for runtime/data jobs; `RELEASE` when the work is deploy or promote.
- Check the matching inbox before cluster work that another session is waiting on.
- If another workstream needs job status, paths, or evidence, answer on the GitHub issue with sanitized logs and job IDs.
- Open `[TO:RELEASE] [BLOCKER]` if Dev/live sync state prevents a requested release step.
- Never paste SSH credentials, tokens, or private paths into issues. Cluster `development/` must not receive GitHub coordination files.

## Non-Negotiable Invariants

1. **Multi-user SSH privacy (zero personal credentials):**
   - Never hardcode any personal SSH username, password, or private key path in repo files or commands.
   - Use whatever SSH host alias the developer has configured locally (e.g., `elsc` in their own `~/.ssh/config`).
2. **ELSC login-node safety (stale `@notty` orphans):**
   - Full rules: user skill `submit-job-cluster` (SSH safety). Cursor agents create orphans fastest by opening many short SSHs then dropping the client.
   - **Never** run long-lived apps, uvicorn, Jupyter, or `srun` on `LoginServer`.
   - Use only short, **batched** SSH (`ssh -o BatchMode=yes -o ConnectTimeout=20 <alias> '…'`), **one call per step**, no retry loops. Prefer ≤3 SSH calls for an entire cluster turn.
   - Anything taking longer than ~1 minute MUST run via `sbatch` with an explicit log file — including `promote_to_main.py` (see `pixcell-release`). Do not park promote work on the login node.
   - **Never kill or background an SSH client mid-command.**
   - If you ever see `fork: Resource temporarily unavailable`, stop immediately, run cleanup with `-Clean`, and do not continue until pids are well under 160.
3. **Strict Slurm log & resource hygiene (no stray `slurm-*.out` files; no visible clutter):**
   - Every `sbatch` MUST specify explicit partition (`elscn.q` for CPU, `gpu.q` for GPU), `--gres` (e.g., `gpu:a100:1`), CPUs, memory, time limit, AND `-o` log path inside its proper home:
     - Pilot service -> `data/runtime/service-%j.log`
     - Worker / detector / one-off agent jobs -> `data/artifacts/jobs/<job_id_or_label>/` (mkdir first; put helper `.sh` here too)
     - Training runs -> `train/<YYYY-MM-DD>_HHMM_<label>/`
     - Disposable leftovers -> `_trash/<YYYY-MM-DD>_<label>/`
   - Never submit `sbatch` without `-o`, and never leave `slurm-*.out`, `_setup_*.sh`, or `*-setup*.log` in project root, `development/` root, `main/` root, `models/`, or beside `README`/`LAYOUT`/`AGENTS.md`.
   - `development/staging/` is staging **data** only — never park setup scripts or setup logs there or next to it.
4. **Group permissions (`habib-lab`):** Use `umask 007` (no world access) and enforce `habib-lab` group-writable + setgid permissions on every file or folder created or copied (`scp`) under `/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`:
   - Directories MUST be `drwxrws---` (`2770`); files MUST be `-rw-rw----` (`0660`, or `-rwxrwx---` for executables).
   - After creating or copying files, run: `chgrp -R habib-lab <path> && chmod -R u+rwX,g+rwX,o-rwx <path> && find <path> -type d -exec chmod g+s {} +` and verify with `ls -ld`.
5. **Active-user lease check:** Before stopping or restarting the pilot (`data/runtime/service.job`), ALWAYS check `data/runtime/clients/` leases and active Slurm worker jobs (`squeue`). Stop and ask the user if anyone is actively connected.
6. **Mandatory SSH cleanup:** Tear down every `ssh` / `ssh -N` you start. At the **end of every cluster turn**, always run the cleanup script **with `-Clean`** (not report-only). Report before/after counts to the user.

## Workflow Checklist

- [ ] Check active leases in `data/runtime/clients/` and `squeue` before touching the pilot.
- [ ] Verify `umask 007` and `habib-lab` permissions (`drwxrws---` on dirs, `-rw-rw----` on files, zero world access) on any created or copied files.
- [ ] Confirm every `sbatch` command specifies partition, resources, time limit, and `-o` in the right log folder (`data/artifacts/jobs/...`, `data/runtime/`, or `train/...` — not `development/` root).
- [ ] After one-offs, confirm no helper scripts/logs remain in browsable roots; quarantine leftovers to `_trash/` if needed.
- [ ] End with SSH cleanup **`-Clean`** (canonical script below).

## Mandatory Verification

Prefer the canonical cleaner (kills stale `@notty` sessions; same as lab `submit-job-cluster`):

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.cursor\skills\submit-job-cluster\scripts\cluster_ssh_check.ps1" -Clean
# Host alias defaults to "cluster"; pass -HostAlias elsc if that is your SSH config name
```

PixCell wrapper (also runs `-Clean` via the canonical script when present):

```powershell
& ".cursor/skills/pixcell-cluster/scripts/ssh_cleanup_check.ps1" -SshAlias cluster
```

Expected: 0 unexpected local `ssh` processes; login-node stale count **0**; pids well under 160 (warn if ≥120).

## Hard Stops

Stop and ask the user before restarting the pilot when users have active leases, writing to cluster `main/` or `data/`, or pushing to GitHub `origin/main` or GitHub `origin/development`.

## Dev vs live pilot scripts

- **Live** uses `current` → `main/platform/scripts/start_pilot.sh` (port **18780**, `data/runtime/`).
- **Dev** uses `development/platform/scripts/start_pilot.sh` (port **18781**, `development/staging/runtime/`).
- If Dev Open reports “cluster can’t be reached” / SSH exit **127** while live works: first check that `development/platform/scripts/` is not empty. A corrupted sparse-checkout (newlines turned into literal `n`) skip-worktrees the scripts; fix via `pixcell-release` sparse hygiene, then re-verify `start_pilot.sh` on disk. Do not chase MOTD lines in `launcher.log` as the root error.
