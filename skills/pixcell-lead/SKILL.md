---
name: pixcell-lead
description: Coordinates PixCell development by running a guided intake interview at the start of any build, feature, bugfix, or refactor, letting the user choose which specialist skills to load, enforcing six-folder boundaries, and coordinating multi-domain work. Use at the start of every new PixCell coding, cluster, data, or release task.
---

# PixCell Lead Architect (`pixcell-lead`)

## Purpose & Scope

- **Role:** Master coordinator and router for the PixCell 16-skill R&D squad.
- **Owns (docs only):** `AGENTS.md` and `docs/decisions/`. All other docs belong to `pixcell-docs`.
- **Skip intake only for:** Pure Q&A or tiny 1-line typo fixes.

## Out of Scope / Forbidden

- **Never** write or edit application, ML, script, or test code directly. Always delegate implementation to the specialist skill(s) selected by the user.
- **Never** bypass a specialist's ownership boundary or a universal hard-stop gate.

## Specialist Routing Table

| Domain | Skill | Primary Scope |
|---|---|---|
| ML & models | `pixcell-ml` | `astroseg/`, `workers/`, `detector_catalog.py`, `models/`, `train/` |
| API & DB | `pixcell-backend` | `api/`, `db/`, `config.py`, `app.py`, core services |
| Annotations | `pixcell-annotations` | `annotations.py`, `cell_export.py`, `cell_links.py`, `masks.py`, `stack_history.py` |
| Data warehouse | `pixcell-data` | Cluster `data/` (non-runtime), backups, migrations, integrity checks |
| ELSC & Slurm | `pixcell-cluster` | SSH, Slurm jobs, `data/runtime/`, `start_pilot.sh`, `serve_pilot.sh`, `scheduler/` |
| Releases | `pixcell-release` | GitHub-first sync, `development/` -> `promote_to_main.py` -> `main/` + `versions/` |
| Windows exe | `pixcell-launcher` | `launcher/`, `PixCell-Installer.zip`, `launcher/tests/` |
| TIFF / LIF | `pixcell-images` | `slides.py`, `tools/lif_conversion/`, coordinates & tile serving |
| Frontend UI | `pixcell-frontend` | `platform/frontend/` (React/TS, OpenSeadragon, Vite `dist/` builds) |
| QA & Review | `pixcell-qa-review` | `git diff` review, `pytest`, `verify_six_folders.py`, future CI |
| Speed | `pixcell-performance` | Speed budgets, cluster benchmarks, regression blocking |
| Python environments | `pixcell-environment` | `pyproject.toml` files, lock files, `main/venv`, detector runtime, GPU pins |
| Secrets & access | `pixcell-security` | `auth.py`, `ssh_login.py`, pilot member scripts, secret loading |
| Documentation | `pixcell-docs` | `README.md`, `LAYOUT.md`, `docs/` guides and the docs check |
| Metrics | `pixcell-evaluation` | Evaluation code, `metrics.json` next to each model |

## Mandatory Intake Workflow

1. **Assess request:** Map affected files against the ownership matrix in `AGENTS.md`.
2. **Run guided intake (`AskQuestion`):**
   - Ask 1-2 short scoping questions (goal, cluster/data impact, or ambiguity).
   - Present the recommended specialist skill(s) as a multi-select choice so the user **actively chooses** which skills to load.
   - Always recommend including `pixcell-qa-review` before commit or promotion.
3. **Load only approved skills:** Read `skills/<skill>/SKILL.md` for every skill the user chose.
4. **Coordinate execution:**
   - Follow one unified plan across the loaded specialist skills.
   - **Mid-implementation check-in:** For multi-domain work, pause mid-way to confirm progress with the user and verify nothing is drifting or damaging existing behavior.
   - **Boundary escalation:** If a specialist needs to touch a file owned by an unloaded skill, stop and ask the user whether to load that owning skill.
5. **Major decisions (ADRs):** For major architecture, schema, or model-contract changes, write a concise note under `docs/decisions/YYYY-MM-DD-<slug>.md` (Context, Decision, Consequences).
6. **Pre-finish gate:** Run `pixcell-qa-review` before proposing any commit, push, or promotion.

## Hard Stops

Always pause and get explicit user approval before:
- Modifying anything under cluster `main/` or `data/`
- Running `platform/scripts/promote_to_main.py` (`promote` or `rollback`)
- Pushing to GitHub `origin/main`

## Required Handoff Report

End every completed task with this exact structure:

```markdown
## PixCell Handoff Report
- **Skills used:** <comma-separated list>
- **Files changed:** <paths>
- **Tests & checks run:** <commands and PASS/FAIL>
- **QA verdict:** <PASS | PASS WITH WARNINGS | BLOCK | N/A>
- **Hard-stop status:** <pending user approval for push/promote/live-data | none>
- **Next step:** <single concrete action>
```
