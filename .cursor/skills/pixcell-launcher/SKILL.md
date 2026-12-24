---
name: pixcell-launcher
description: Maintains the Windows PixCell.exe launcher, shared-node SSH lease protocol, installer packaging, and launcher tests. Use when editing launcher/ source, rebuilding PixCell-Installer.zip, or troubleshooting Windows client connectivity.
---

# PixCell Windows Launcher Engineer (`pixcell-launcher`)

## Purpose & Scope

- **Owns:**
  - `launcher/pixcell_launcher.py`
  - `launcher/package_installer.py`
  - `launcher/tests/` (including `launcher/tests/sim/`)
  - `launcher/PixCell-Installer.zip`
  - `docs/open-app-with-pixcell-launcher.md`

## Out of Scope / Handoffs

- Cluster `serve_pilot.sh` & Slurm job scripts -> `pixcell-cluster`.
- Platform backend & API routes -> `pixcell-backend`.
- Cluster `main/` promotion -> `pixcell-release`.

## GitHub coordination

- **Workstream:** `UI`
- Check open `[TO:UI]` issues before launcher workflow changes.
- If a connection, lease, or path contract is unclear, open `[TO:DATA]` or `[TO:RELEASE] [QUERY]`.
- Ask `[TO:QA] [REVIEW]` when another session needs installer or launcher test evidence.
- Do not copy `PixCell-Installer.zip` to live `main/launcher/` because an issue is `READY`.

## Non-Negotiable Invariants

1. **Six-folder cluster paths only:** Always resolve cluster code through `current/` and process state/leases through `data/runtime/`. Never reference legacy `.pilot` or `runtimes/live`.
2. **Shared-node lease protocol:** Preserve lease management under `data/runtime/clients/` — opening a client joins an active node safely; closing the last client stops the shared compute node.
3. **Rebuild only when needed:** Rebuild `PixCell.exe` and `launcher/PixCell-Installer.zip` **only** when files under `launcher/` or cluster connection contracts change. Normal platform/ML updates do not require rebuilding the Windows launcher.
4. **Distribution:** Keep `launcher/PixCell-Installer.zip` updated in the repository and synced to cluster `main/launcher/PixCell-Installer.zip` (with user approval).
5. **Incremental modularity:** Place new launcher features into small helper modules under `launcher/` while keeping `package_installer.py` / PyInstaller bundling intact, rather than endlessly expanding `pixcell_launcher.py`.
6. **No hardcoded personal credentials:** Never embed personal SSH usernames or private keys in launcher code, tests, or packaged zips.

## Workflow Checklist

- [ ] Confirm `STATE` / runtime paths point to `data/runtime` and code resolves via `current/`.
- [ ] Run full launcher test suite (`pytest launcher/tests/`).
- [ ] If `launcher/` changed, rebuild `PixCell-Installer.zip` via `launcher/package_installer.py`.
- [ ] Extract the built zip into a clean temp folder and run a `--status` smoke test before sharing with the lab.

## Mandatory Verification

```bash
pytest launcher/tests/
python launcher/pixcell_launcher.py --status
```

When packaging a new installer zip, verify clean extraction and confirm the packaged `.exe` launches cleanly (note Windows Defender may prompt on freshly built unsigned executables).

## Hard Stops

Stop and ask the user before copying `PixCell-Installer.zip` into live cluster `main/launcher/` or pushing to GitHub `origin/main` or GitHub `origin/development`.
