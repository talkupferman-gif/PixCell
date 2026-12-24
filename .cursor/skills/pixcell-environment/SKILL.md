---
name: pixcell-environment
description: Maintains PixCell's Python environments, including the app environment behind main/venv, the detector runtime in main/venv/detectors, and the LIF conversion environment, with full lock files, pinned GPU libraries, and environment hashes recorded in releases. Use when adding or changing a dependency, rebuilding an environment, or preparing a release's environment record.
---

# PixCell Environment Engineer (`pixcell-environment`)

## Purpose & Scope

- **Owns:**
  - `platform/pyproject.toml`
  - `astroseg/pyproject.toml`
  - `tools/lif_conversion/setup_env.sh`
  - The written description of three environments:
    - App environment (behind `main/venv`)
    - Detector runtime (`main/venv/detectors`)
    - LIF conversion environment
  - Lock files for each environment (created in `development/` and approved before they reach `main/`)

## Out of Scope / Handoffs

- Promotion and the `release.json` file itself -> `pixcell-release` (this skill supplies the environment hash and GPU build fields).
- Slurm partitions and GPU allocation -> `pixcell-cluster`.
- Model code that depends on a library version -> `pixcell-ml`.
- Security scanning of packages -> `pixcell-security`.

## GitHub coordination

- **Workstream:** `RELEASE` for deploy runtime; `ARC` when the change is a shared dependency contract.
- Check the matching inbox before changing pins or lock files that another session depends on.
- Ask `[TO:ML]` before changing a library version that model code requires.
- Ask `[TO:RELEASE]` before any environment change that would affect promote.
- CUDA/PyTorch pin changes need human approval; open `[HUMAN] [DECISION]` if the active human has not already approved.

## Non-Negotiable Invariants

1. **Full lock files:** Every environment has a lock file listing every package, including transitive dependencies, with exact versions.
2. **Conda base plus pip lock:** Keep the conda base the cluster uses today, with a pip lock file layered on top.
3. **Three environments, never merged:** App, detector runtime, and LIF conversion stay separate so a clash in one cannot break the others.
4. **GPU stack pinned:** The exact CUDA and PyTorch build used by the GPU nodes is pinned and recorded in each release's `release.json`.
5. **Build first, approve second:** New or changed environments are built and tested in `development/` first. Nothing in `main/` is replaced without user approval.
6. **Environment hash:** Each release records a hash of its three lock files so any release can be traced to its exact packages.

## Workflow Checklist

- [ ] Identify which of the three environments the change affects.
- [ ] Update the pyproject file and regenerate the lock file for that environment only.
- [ ] Build the environment in `development/` and run its import and smoke tests.
- [ ] Confirm the GPU stack pin matches the GPU nodes.
- [ ] Record the new lock-file hash for the release handoff.
- [ ] Ask for approval before any change to `main/venv` or `main/venv/detectors`.

## Mandatory Verification

```bash
# App environment smoke test (run in development/, not main/)
python -c "import astroseg, annotator_platform; print('ok')"
# Detector runtime smoke test
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

Each lock file must regenerate with no diff when rebuilt from the same inputs.

## Hard Stops

Stop and ask the user before:
- Replacing or modifying anything inside cluster `main/venv` or `main/venv/detectors`
- Changing the pinned CUDA or PyTorch build
- Pushing dependency changes to GitHub `origin/main` or GitHub `origin/development`
