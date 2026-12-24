---
name: pixcell-docs
description: Keeps PixCell's README, LAYOUT, and docs guides accurate, split into researcher and developer folders, in English, and checked by a script for broken paths and commands. Use when a change alters a path, command, or behavior, or when auditing documentation for outdated references.
---

# PixCell Documentation Engineer (`pixcell-docs`)

## Purpose & Scope

- **Owns:**
  - `README.md`
  - `LAYOUT.md`
  - `docs/` (researcher and developer guides, the two-stage research and validation docs), except coordination paths owned by `pixcell-lead`
  - The planned split: `docs/researchers/` and `docs/developers/` (create the folders when the split is made)
  - Documentation check script, planned at `.cursor/skills/pixcell-docs/scripts/check_docs.py`
- **Not owned here:**
  - `docs/open-app-with-pixcell-launcher.md` -> `pixcell-launcher`
  - `docs/convert-lif-to-stacks.md` -> `pixcell-images`
  - `AGENTS.md`, `AGENT-HUB.md`, `HUMAN-HUB.md`, `docs/communication/`, `docs/workstreams/`, `docs/context/`, `docs/decisions/`, `docs/handoffs/`, `docs/experiments/`, and `docs/open-questions.md` -> `pixcell-lead`

## Out of Scope / Handoffs

- The code the docs describe -> the owning skill.
- Decision records and GitHub coordination hubs/templates -> `pixcell-lead`.

## GitHub coordination

- **Workstream:** `PM` for coordination docs; otherwise the workstream whose behavior changed.
- Check open `[TO:PM]` issues when this session is documenting coordination, and the relevant workstream inbox otherwise.
- If a guide needs a fact from another workstream, open `[TO:<WORKSTREAM>] [QUERY]` rather than inventing the behavior.
- After material work, remind the owning workstream to update `docs/context/<ID>.md` and a dated handoff when those files are in use.
- Do not edit `AGENT-HUB.md`, `HUMAN-HUB.md`, or coordination docs owned by `pixcell-lead`.

## Non-Negotiable Invariants

1. **Same-change updates:** Any change that alters a path, command, or behavior updates the matching doc in the same change.
2. **No references to removed locations:** Docs must not mention `lif/`, `runtimes/live`, `.pilot`, or any other removed folder or file.
3. **Audience split:** Researcher guides (how to use the app) go in `docs/researchers/`. Developer guides (how to change the code and the cluster layout) go in `docs/developers/`.
4. **Outdated guides are deleted:** They remain recoverable through git history. Do not keep stale copies.
5. **English only.**
6. **Automated link and command check:** `check_docs.py` verifies every file path and command shown in the docs exists. It runs on every doc change.
7. **One source of truth:** Each topic lives in one guide. Other guides link to it instead of repeating it.

## Workflow Checklist

- [ ] Find every doc that mentions the changed path, command, or behavior.
- [ ] Update those docs in the same change as the code.
- [ ] Run the documentation check script.
- [ ] Confirm the audience folder is correct for the new text.

## Mandatory Verification

```bash
python3 .cursor/skills/pixcell-docs/scripts/check_docs.py
```

The script must exit with code 0 before any doc change is handed off.

## Hard Stops

Stop and ask the user before:
- Deleting any guide that has not been reviewed in the current change
- Moving a guide between audience folders
- Pushing documentation changes to GitHub `origin/main` or GitHub `origin/development`
