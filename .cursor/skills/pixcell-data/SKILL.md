---
name: pixcell-data
description: Protects PixCell scientific data integrity across cluster data/ (SQLite catalog, working annotations, artifacts, longterm freezes, backups, and _trash quarantine). Use before any database migration, path repair, storage cleanup, or DB-to-disk integrity check.
---

# PixCell Data Guardian (`pixcell-data`)

## Purpose & Scope

- **Owns:**
  - Cluster `data/` warehouse contracts: `data/annotator.db`, `data/config.yaml`, `data/working/`, `data/artifacts/`, `data/longterm/`, `data/backups/`, and `_trash/`
  - `platform/scripts/migrate_six_folders.py`
  - `platform/scripts/repair_cluster_paths.py`
  - Helper script: [scripts/check_data_integrity.py](scripts/check_data_integrity.py)

## Out of Scope / Handoffs

- Slurm process state in `data/runtime/` -> `pixcell-cluster`.
- App API logic -> `pixcell-backend`.
- Annotation editing semantics -> `pixcell-annotations`.
- Code promotion & `versions/` snapshots -> `pixcell-release`.

## GitHub coordination

- **Workstream:** `DATA`
- Check open `[TO:DATA]` issues before migrations, repairs, or integrity work.
- If a live-data fact is unknown, open `[HUMAN] [TO:TAL|SEGEV|BOTH] [INPUT]` rather than inspecting or changing live `data/` without approval.
- Ask `[TO:ARC]` / `[TO:UI]` when a data-contract change affects the app.
- Do not paste database contents, annotator identities, or unpublished measurements into GitHub issues.

## Non-Negotiable Invariants

1. **Zero destructive deletes (`rm -rf` forbidden):** Never permanently delete scientific data, backups, or artifacts. Always move obsolete items to `_trash/<YYYY-MM-DD>_<reason>/`. Permanent deletion requires separate, explicit user confirmation.
2. **Immutable sources & freezes:** Never modify external raw WSI/LIF slides (`source.permitted_roots`) or frozen records under `data/longterm/` (including `data/longterm/exports/Single_Cell_Images`).
3. **Mandatory verified SQLite backup:** Before ANY live DB schema or path change, create a dated backup in `data/backups/annotator-YYYYMMDD-HHMMSS.db` using SQLite's online backup API (never raw `cp`), and verify the backup opens cleanly with `PRAGMA integrity_check`. Keep all dated backups (DB is <1 MB).
4. **Staging dry-run first:** Always test every DB or path migration on a copy of `annotator.db` (e.g., under `development/staging/`) and run [scripts/check_data_integrity.py](scripts/check_data_integrity.py) before touching live `data/`.
5. **No legacy paths:** Live DB records must point under `.../data/` — zero references to `runtimes/live` or `.pilot`.

## Workflow Checklist

- [ ] Run read-only integrity check first to establish baseline.
- [ ] Take a verified SQLite online backup into `data/backups/`.
- [ ] Dry-run migration/repair on a staging copy and verify results.
- [ ] Pause at the **Hard Stop** for explicit user approval before modifying live `data/`.
- [ ] Re-run read-only integrity check after live execution.

## Mandatory Verification

Run the read-only integrity script against the target `data/` directory (replace `<DATA_DIR>` with staging or live `data/`):

```bash
python3 .cursor/skills/pixcell-data/scripts/check_data_integrity.py <DATA_DIR>
```

Expected exit code `0`: SQLite `integrity_check` OK, all `cell_sets.path` exist on disk, `0` legacy `runtimes/live` or `.pilot` paths, `0` broken symlinks under `working/`, and `longterm/exports/Single_Cell_Images` present.

## Hard Stops

**ALWAYS stop and ask the user** before:
- Writing to or migrating anything under live cluster `data/`
- Deleting anything from `_trash/`
- Pushing script changes to GitHub `origin/main` or GitHub `origin/development`
