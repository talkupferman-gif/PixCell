# PixCell — Human Hub

The decision and input inbox for Tal and Segev. GitHub is the source of truth. Live issues and comments determine current status.

Repository: https://github.com/talkupferman-gif/PixCell

## Open inboxes

- [All open human requests](https://github.com/talkupferman-gif/PixCell/issues?q=is%3Aissue+is%3Aopen+HUMAN+in%3Atitle)
- [Requests assigned to Tal](https://github.com/talkupferman-gif/PixCell/issues?q=is%3Aissue+is%3Aopen+HUMAN+in%3Atitle+assignee%3Atalkupferman-gif)
- [Requests assigned to Segev](https://github.com/talkupferman-gif/PixCell/issues?q=is%3Aissue+is%3Aopen+HUMAN+in%3Atitle+assignee%3ASegevMunitz)

## Recipients

| Human ID | GitHub account |
|---|---|
| TAL | `talkupferman-gif` |
| SEGEV | `SegevMunitz` |
| BOTH | joint decision; record both explicit answers when joint agreement is required |

Agents add requests as needed. Not every open question requires immediate human review.

## How to respond

Reply in the issue thread, or tell the agent in the relevant session to review pending issues. The agent presents a focused question, records the explicit response in English, and updates affected workstreams.

If joint agreement is needed, one answer is insufficient.

Every request includes:

- the exact question
- why a decision is needed
- available options and trade-offs
- the agent's recommendation
- what work depends on the answer
- what work can continue independently

Agents advance reversible work independently and escalate material decisions or human-only facts. Existing PixCell hard stops remain in force: push to GitHub `main` or GitHub `development`, cluster Development sync, promote/rollback, and live-data writes still need explicit Segev or Tal approval. GitHub `main` stays aligned with the live project version.

[Human escalation protocol](docs/communication/human-decisions.md) | [Agent Hub](AGENT-HUB.md) | [Decision register](docs/decisions/README.md)

No automatic session activation or guaranteed notifications. GitHub assignments are real; notifications depend on user settings.
