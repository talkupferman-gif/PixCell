---
name: pixcell-security
description: Enforces PixCell secrets hygiene, login and SSH access controls, and account-change rules, loading signing keys and passwords from environment variables and keeping them out of tracked files and chat output. Use when changing authentication, login flows, secret loading, pilot member access, or when reviewing a diff for leaked credentials.
---

# PixCell Security Engineer (`pixcell-security`)

## Purpose & Scope

- **Owns:**
  - `platform/backend/annotator_platform/services/auth.py`
  - `platform/backend/annotator_platform/services/ssh_login.py`
  - `platform/scripts/add_pilot_member.py`
  - `platform/scripts/issue_pilot_login.py`
  - Secret loading in `platform/backend/annotator_platform/config.py` (the rest of `config.py` stays with `pixcell-backend`)

## Out of Scope / Handoffs

- Non-secret backend logic and routes -> `pixcell-backend`.
- Cluster network, SSH tunnels, and Slurm -> `pixcell-cluster`.
- Secret scanning of diffs runs inside `pixcell-qa-review`; this skill defines the rules it checks.

## GitHub coordination

- **Workstream:** `ARC`, with human escalation for access and privacy.
- Check open `[TO:ARC]` and `[HUMAN]` issues before access or secret-loading changes.
- Account, permission, privacy, or secret-rotation questions go to `[HUMAN] [TO:TAL|SEGEV|BOTH]`. Do not treat a GitHub account name as personal approval.
- Never put secret values, tokens, or private key material in issues, comments, or context files.

## Non-Negotiable Invariants

1. **No secret values in output:** Never print, paste, or quote a secret value (signing key, admin password, token, private key) in chat, logs, commits, or skill files.
2. **Secrets come from the environment:** Signing keys and passwords load from environment variables at startup. They never live in `config.yaml`, tracked files, or test fixtures.
3. **No personal credentials in the repository:** No personal SSH usernames, private key paths, or passwords in code, skills, or docs.
4. **Rotation status (2026-12-13):** Live and staging signing keys + admin passwords were rotated on the cluster. Pre-rotation backup YAMLs were removed in housekeeping. Secrets still live in `config.yaml` until env-based loading is implemented.
5. **Bootstrap admin password:** Rotated with the 2026-12-13 secret rotation; deliver new values only via a private file, never chat.
6. **Future hardening (recorded, not enforced now):** Session lifetime (currently seven days) and browser token storage (currently local storage) are tracked as future rules.
7. **Account changes:** Allowed only for members named in the user's request. Any other access change requires asking the user first.
8. **Secret scan:** Every diff is scanned for secrets and credentials, as part of `pixcell-qa-review`.

## Workflow Checklist

- [ ] Confirm no secret values appear in the diff, the skill files, or the chat output.
- [ ] For login or secret-loading changes, confirm values come from environment variables.
- [ ] For member changes, confirm each named member appears in the request.
- [ ] Report the open rotation risk in the handoff report.

## Mandatory Verification

```bash
# Secret scan over the changed files (run from the repo root)
git diff --cached | grep -iE "secret_key|password|id_ed25519|BEGIN .* PRIVATE KEY" || echo "no secret patterns found"
pytest platform/tests/test_hardening.py
```

## Hard Stops

Stop and ask the user before:
- Rotating the signing key or the admin password (this logs everyone out)
- Changing any value in live cluster `data/config.yaml`
- Adding, removing, or changing a user account or access level that the request did not name
- Pushing any change to GitHub `origin/main` or GitHub `origin/development`
