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

## Non-Negotiable Invariants

1. **Multi-user SSH privacy (zero personal credentials):**
   - Never hardcode any personal SSH username, password, or private key path in repo files or commands.
   - Use whatever SSH host alias the developer has configured locally (e.g., `elsc` in their own `~/.ssh/config`).
2. **ELSC login-node safety:**
   - **Never** run long-lived apps, uvicorn, Jupyter, or `srun` on `LoginServer`.
   - Use only short, batched SSH commands (`ssh -o BatchMode=yes -o ConnectTimeout=20 <alias> '...'`), one call per step, no retry loops.
   - Anything taking longer than ~1 minute MUST run via `sbatch` with an explicit log file — including `promote_to_main.py` (see `pixcell-release`). Do not park promote work on the login node. Routine promote no longer waits on idle leases or `/api/health`; snapshot hashing may continue in the background under `data/artifacts/jobs/snapshot-…/`.
   - If you ever see `fork: Resource temporarily unavailable`, stop immediately and clean up before doing anything else.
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
6. **Mandatory SSH cleanup:** Always tear down every `ssh` and `ssh -N` tunnel you start and verify cleanup at the end of any cluster session.

## Workflow Checklist

- [ ] Check active leases in `data/runtime/clients/` and `squeue` before touching the pilot.
- [ ] Verify `umask 007` and `habib-lab` permissions (`drwxrws---` on dirs, `-rw-rw----` on files, zero world access) on any created or copied files.
- [ ] Confirm every `sbatch` command specifies partition, resources, time limit, and `-o` in the right log folder (`data/artifacts/jobs/...`, `data/runtime/`, or `train/...` — not `development/` root).
- [ ] After one-offs, confirm no helper scripts/logs remain in browsable roots; quarantine leftovers to `_trash/` if needed.
- [ ] Run SSH cleanup verification at the end of cluster work.

## Mandatory Verification

Run the built-in cleanup check:

```powershell
& ".cursor/skills/pixcell-cluster/scripts/ssh_cleanup_check.ps1" -SshAlias elsc
```

Expected: zero leftover local `ssh` processes and login-node process count well under the 160-process cap.

## Hard Stops

Stop and ask the user before restarting the pilot when users have active leases, writing to cluster `main/` or `data/`, or pushing to GitHub `origin/main`.
