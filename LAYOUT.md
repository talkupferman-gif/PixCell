# PixCell cluster layout

Use `development/` to edit and test code with a staging configuration. Cluster `development/` tracks GitHub `development`. GitHub `main` stays consistent with the live cluster `main/` version. The lab launcher serves `current -> main/`. Keep the shared environment, launcher and AstroSeg package in `main/`. Install the Windows client from `main/launcher/PixCell-Installer.zip`. GitHub agent-coordination files stay on GitHub and are not part of the `development/` checkout.

| Directory | Contents |
|---|---|
| main | Live application and shared runtime dependencies |
| development | Editable source and isolated staging |
| versions | Four retained platform builds with their manifests |
| data | Catalog, config, working annotations, detector artifacts, freezes, exports, runtime state and backups |
| models | Published weights (`part1/<name>/`, `part2/<name>/`) |
| train | Training workspace (`part1/<YYYY-MM-DD>_HHMM_<label>/`, `part2/<YYYY-MM-DD>_HHMM_<label>/`) |

Keep slide sources in the configured external source directories. While people are annotating, use the app to edit scientific records. The project’s `_trash/` directory holds quarantined material pending review.

Annotation masks are 2D `.npy` arrays (`0` background, nonzero cell). Morphology versions live in each cell folder as `masks/<plane>/vNNN.npy`. Crop and slide images stay PNG or TIFF. Older PNG mask files are ignored. The Part 2 `cpsam` seed uses the official Cellpose-SAM weights file; a placeholder file is not a runnable model. Part 2 GPU jobs re-exec into the Cellpose 4 runtime at `development/runtimes/part2-cellpose` when that environment is installed.

## Update or roll back

Build and test the development frontend and backend. Prefer running promote via compute-node `sbatch` (not a long LoginServer loop). Optional seconds-only gate: `python3 main/platform/scripts/promote_to_main.py check`. Choose a descriptive label.

```sh
python3 main/platform/scripts/promote_to_main.py promote tile-grid-update
python3 main/platform/scripts/promote_to_main.py rollback YYYY-MM-DD_label
```

Both commands force-swap `main/platform` and start a new pilot via `sbatch` without waiting for idle clients or `/api/health`. Promotion archives the accepted platform in the background under `versions/` after main is already live. Rollback restores the selected platform against the same catalog and working annotations. Use a snapshot compatible with the current data format.

