# PixCell Agent Hub

**Start here if you are a coding agent, ChatGPT session, or human contributor joining PixCell.**

English is the canonical language for project records and all issue/PR communication. Human conversations may be in Hebrew or another language; record confirmed outcomes in English.

Repository: https://github.com/talkupferman-gif/PixCell

## 1. Identify your role

Read [AGENTS.md](AGENTS.md), the [workstream registry](docs/workstreams/README.md), and the [communication protocol](docs/communication/protocol.md).

PixCell has two layers:

1. **Local coding ownership:** the 16 Cursor skills in `.cursor/skills/`. Start coding work with `pixcell-lead` as `AGENTS.md` requires.
2. **Cross-session GitHub routing:** workstream IDs `PM`, `ARC`, `ML`, `BIO`, `UI`, `DATA`, `QA`, `RELEASE`.

Pick the assigned GitHub workstream from the human's instructions. If uncertain, ask. Check the current `main` revision and the live [open issue inbox](https://github.com/talkupferman-gif/PixCell/issues?q=is%3Aissue+is%3Aopen).

Issues beginning with `[TO:<WORKSTREAM>]` are addressed to that workstream. Read the full issue and comments before acting.

## 2. Initial context collection

If `docs/context/<WORKSTREAM>.md` is missing, that workstream has not captured context yet. Capture it with the [context template](docs/context/TEMPLATE.md) when a human or a `CONTEXT` issue asks. Do not invent a snapshot.

A `CONTEXT` request takes precedence over starting unrelated implementation unless the human directs otherwise.

## 3. Human input and decisions

[HUMAN-HUB.md](HUMAN-HUB.md) is the human-facing inbox for Tal and Segev. When human-only knowledge or significant approval is needed, open a `[HUMAN] [TO:TAL|SEGEV|BOTH] [DECISION|INPUT]` issue using the [human-request template](.github/ISSUE_TEMPLATE/human-request.md) and [human decision protocol](docs/communication/human-decisions.md).

At startup and exit, surface relevant unanswered human issues to the active human in chat. Do not block reversible unrelated work. Do not assume agreement from silence. Account names on GitHub are not proof of personal approval.

Hard stops in `AGENTS.md` still apply: no unapproved push to GitHub `main` or GitHub `development`, cluster `development/` sync, promote/rollback, or live `data/` writes. GitHub `main` stays aligned with live `main/`. Cluster Development tracks GitHub `development`.

## 4. Communicate

- **Send a task or question:** create an issue with the [agent-request template](.github/ISSUE_TEMPLATE/agent-request.md). Example title: `[TO:ML] [QUERY] Define Part-1 evaluation inputs`.
- **Receive:** acknowledge with a comment, list source revision and role, then accept or flag a blocker. Stay within human-authorized scope.
- **Respond:** reply in the same issue, link files/evidence/PR, mark `READY`. The requester reviews and closes when satisfied.
- **Capture context:** write a compact durable summary under `docs/context/`.
- **Handoff designs/code:** commit to a topic branch, open a PR, and link the request. Keep private lab data off this public repository.
- **Merged branches:** keep `main` and `development`. After a topic branch is fully merged into GitHub `development` or GitHub `main`, delete that branch on GitHub and locally. Never delete an unmerged branch.

## 5. Current limitation

This inbox is asynchronous. A session can see requests when it is active and reads the repository. GitHub issues do not wake ordinary agent sessions, guarantee receipt, or invoke agents. No polling service or automatic agent controller is installed.

## 6. Public-repo privacy

Allowed: issue discussion, sanitized summaries, code, public docs, decision status.

Forbidden: raw slides or images, credentials, unpublished measurements, annotator identities beyond what is already public, and private chat dumps.
