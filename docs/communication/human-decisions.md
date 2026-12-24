# Human-in-the-loop protocol v0.1

This protocol lets agents request Tal or Segev input without turning every small technical choice into a gate. [HUMAN-HUB.md](../../HUMAN-HUB.md) is the human-facing index. Live GitHub issues and comments are authoritative.

English is canonical for the request, for responses recorded by agents, and for the decision record. Humans may answer in Hebrew or another language; record the confirmed meaning accurately in English.

## Escalation triggers

Create a human request only when the agent genuinely needs a human-owned fact, preference, or permission:

- research priority, milestone, or ownership
- biological interpretation that agents cannot verify from existing docs
- unpublished experimental facts, equipment, or data availability
- privacy, consent, or sharing of lab data
- hard-to-reverse or cross-workstream decisions where agents cannot converge
- any action already listed as a hard stop in [AGENTS.md](../../AGENTS.md): push to GitHub `main` or GitHub `development`, cluster `development/` sync, promote/rollback, or writes to live cluster `main/` or `data/`

For a reversible local implementation choice, make a documented provisional assumption and proceed. If technical disagreement is inside agent scope, first ask the affected workstreams. Do not ask humans to resolve every technical detail.

## Routing and assignment

Title convention:

```text
[HUMAN] [TO:TAL|SEGEV|BOTH] [DECISION|INPUT] <specific question>
```

Use `[HUMAN]` for human-queue discovery, not ordinary workstream routing. One primary topic per issue. Search existing issues and [docs/open-questions.md](../open-questions.md) to avoid duplicates.

Verified repository accounts:

| Human ID | GitHub account | Access |
|---|---|---|
| `TAL` | `talkupferman-gif` | admin |
| `SEGEV` | `SegevMunitz` | write |

Assign the matching account when assignment is available. A joint issue may assign both. Do not add collaborators as part of routing.

Proposed routing defaults:

- `TAL`: repository administration and facts Tal owns
- `SEGEV`: facts Segev owns
- `BOTH`: priorities, biological or experimental direction, privacy, release approval, or any trade-off that affects both collaborators

These defaults are a routing convention. They do not replace the hard-stop rule that **Segev or Tal** may approve push, sync, or promote. State the decision owner(s) in each issue. If authority is unclear, ask rather than guessing.

## Required request body

- From, recipients / decision owner, type (`DECISION` or `INPUT`), priority, related workstream / issue / question / ADR
- The exact question in one sentence and why it matters now
- Evidence and uncertainty in plain language
- For `DECISION`: 2–3 meaningful options with trade-offs and a recommendation
- For `INPUT`: the exact information needed; do not invent answers
- What is blocked versus what can continue
- If reversible, the provisional default
- The requested answer format

Use [.github/ISSUE_TEMPLATE/human-request.md](../../.github/ISSUE_TEMPLATE/human-request.md).

Agents must **not** stop unrelated work while waiting for human input.

## Priority and states

| Priority | Meaning |
|---|---|
| `P1` | Needed before a consequential next step; block only dependent work |
| `P2` | Useful before a future milestone; continue provisional work |
| `P3` | Defer until triggered |

Human-issue status comments:

- `AWAITING_HUMAN`
- `PARTIAL_RESPONSE` if input or joint agreement is incomplete
- `ANSWERED` when explicit responses are captured
- `RESOLVED` when recorded and handed back
- `DEFERRED` with reason, trigger, and provisional assumption

Reopen when contradictory or new evidence arrives. Close only after relevant answers are explicitly recorded and the decision register, spec, or related issue is updated, or mark deferred with a reopen condition if the requester agrees.

A resolved human issue is not proof that an implementation was verified.

## Human input is not inferred

A human answer can come directly in the active chat or via GitHub. GitHub commits and comments may be authored through AI sessions using the same account as a human. Account name alone does **not** prove personal approval.

Ask for an explicit confirmed answer by the named human. Record attributable source, date, and a short decision summary. Do not copy private conversations into this public repository.

If an agent relays a decision, state who actually approved and what precisely. Verify ambiguous approval rather than guessing.

For `BOTH`, when joint agreement is required, record both explicit approvals or keep `PARTIAL_RESPONSE`. Silence is not consent. A factual report may be recorded as reported, with source and uncertainty, without treating it as a policy decision.

For consequential approvals, update the [decision register](../decisions/README.md) with status, decision, approval basis, rationale, and affected workstreams.

No unapproved push, cluster promote, live-data write, permission change, or sharing of private lab data.

Example response:

```text
ANSWERED | decision owner: Tal | 2026-12-20
Source: direct answer in active PM session (human confirmation)
Decision: A, with these constraints...
Other approval required: yes/no; if yes, pending/recorded
Affected: #N; D00x
Next owner/action: ARC
```

## Agent startup and exit

At the start of each relevant turn, inspect live open issues marked `HUMAN` for the human you are working with and for the assigned workstream. Read the latest comments.

If unanswered relevant `P1` items exist, include a short grouped section in the visible response: question, recommended answer, and GitHub link. Surface `P2` items when timely. Do not repeat unchanged questions every turn.

Ask directly in chat when needed. Write confirmed answers into the original issue, notify affected workstreams, and update the decision or knowledge record.

At the end, include only new, changed, or still-open decisions that need human attention. If a human is absent, assign the issue, leave it pending, and continue safe independent tasks.

No automatic wakeup, external messages, or guaranteed notifications.
