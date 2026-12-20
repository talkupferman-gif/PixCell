# Edit and sync PixCell

Use the Git checkout under `development/` or edit on GitHub and sync the tested commit to that checkout. `development/` is a sparse app checkout: it keeps `platform/`, `astroseg/`, `tools/`, and app docs, and it excludes GitHub-only agent coordination files (`AGENT-HUB.md`, `HUMAN-HUB.md`, `.github/`, and the coordination folders under `docs/`). Test with a staging config and database. Build the frontend in `development/platform/frontend/` before promoting.

The project-root [layout guide](../LAYOUT.md) contains the promotion and rollback commands. The launcher's production entry point is `current -> main/`.
