---
name: pixcell-cluster
description: Manages ELSC HUJI cluster operations, Slurm CPU/GPU job scheduling, shared compute-node leases in data/runtime/, log hygiene, and SSH cleanup. Use when submitting or debugging Slurm jobs, inspecting cluster runtime state, or modifying pilot scripts and scheduler code.
disable-model-invocation: true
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
   - Anything taking longer than ~1 minute MUST run via `sbatch` with an explicit log file.
   - If you ever see `fork: Resource temporarily unavailable`, stop immediately and clean up before doing anything else.
3. **Strict Slurm log & resource hygiene (no stray `slurm-*.out` files):**
   - Every `sbatch` MUST specify explicit partition (`elscn.q` for CPU, `gpu.q` for GPU), `--gres` (e.g., `gpu:a100:1`), CPUs, memory, time limit, AND `-o` log path inside its proper home:
     - Pilot service -> `data/runtime/service-%j.log`
     - Worker / detector jobs -> `data/artifacts/jobs/<job_id>/`
     - Training runs -> `train/<YYYY-MM-DD>_HHMM_<label>/`
   - Never submit `sbatch` without `-o`, and never leave `slurm-*.out` files in project root, `main/`, or `models/`.
4. **Group permissions (`habib-lab`):** Enforce group-writable permissions (`umask 002`; verify `drwxrws---` with `ls -ld`) on any file or folder created under `/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform` so lab members never lock each other out.
5. **Active-user lease check:** Before stopping or restarting the pilot (`data/runtime/service.job`), ALWAYS check `data/runtime/clients/` leases and active Slurm worker jobs (`squeue`). Stop and ask the user if anyone is actively connected.
6. **Mandatory SSH cleanup:** Always tear down every `ssh` and `ssh -N` tunnel you start and verify cleanup at the end of any cluster session.

## Workflow Checklist

- [ ] Check active leases in `data/runtime/clients/` and `squeue` before touching the pilot.
- [ ] Verify `umask 002` / `habib-lab` group-write permissions on any created files.
- [ ] Confirm every `sbatch` command specifies partition, resources, time limit, and `-o` in the right log folder.
- [ ] Run SSH cleanup verification at the end of cluster work.

## Mandatory Verification

Run the built-in cleanup check:

```powershell
& "skills/pixcell-cluster/scripts/ssh_cleanup_check.ps1" -SshAlias elsc
```

Expected: zero leftover local `ssh` processes and login-node process count well under the 160-process cap.

## Hard Stops

Stop and ask the user before restarting the pilot when users have active leases, writing to cluster `main/` or `data/`, or pushing to GitHub `origin/main`.
