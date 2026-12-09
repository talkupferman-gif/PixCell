# PixCell cluster layout

Use `development/` to edit and test code with a staging configuration. The lab launcher serves `current -> main/`. Keep the shared environment, launcher and AstroSeg package in `main/`. Install the Windows client from `main/launcher/PixCell-Installer.zip`.

| Directory | Contents |
|---|---|
| main | Live application and shared runtime dependencies |
| development | Editable source and isolated staging |
| versions | Four retained platform builds with their manifests |
| data | Catalog, config, working annotations, detector artifacts, freezes, exports, runtime state and backups |
| models | Published weights |
| train | Reserved training workspace |

Keep slide sources in the configured external source directories. While people are annotating, use the app to edit scientific records. The project’s `_trash/` directory holds quarantined material pending review.

## Update or roll back

Build and test the development frontend and backend. Run the following from the cluster project root in an idle window. Choose a descriptive label.

```sh
python3 main/platform/scripts/promote_to_main.py promote tile-grid-update
python3 main/platform/scripts/promote_to_main.py rollback YYYY-MM-DD_label
```

Both commands start the pilot and check its health. Promotion archives the accepted platform. Rollback restores the selected platform against the same catalog and working annotations. Use a snapshot compatible with the current data format.

