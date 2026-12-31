# Decision register

Accepted status means explicit human approval, not a suggestion. Proposed decisions can be discussed or tried in a reversible prototype, but must not be represented as final architecture, biology, or release policy.

| ID | Status | Decision | Basis |
|---|---|---|---|
| D001 | SUPERSEDED | Official code-to-cluster workflow is GitHub-first: edit locally, then sync cluster `development/` from GitHub `main` | Superseded by D012 on 2026-12-24 |
| D002 | ACCEPTED | Segev or Tal must explicitly approve writes to GitHub `main`, GitHub `development`, cluster `development/`, or live cluster `main/`. One approval may cover merge-to-main + promote only when that combined scope is requested in the same turn | [AGENTS.md](../../AGENTS.md) hard stops |
| D012 | ACCEPTED | GitHub `main` stays consistent with the live cluster `main/` version. Cluster `development/` tracks GitHub `development`. Feature work is previewed on Development before merge to `main` | Active human instruction, 2026-12-24 |
| D003 | ACCEPTED | Cluster project uses the six-folder contract: `main/`, `development/`, `versions/`, `data/`, `models/`, `train/`, plus `_trash/` | [AGENTS.md](../../AGENTS.md) and [LAYOUT.md](../../LAYOUT.md) |
| D004 | ACCEPTED | Durable project records are written in English | Existing PixCell docs practice and this coordination system |
| D005 | ACCEPTED | GitHub Issues on `talkupferman-gif/PixCell` are the asynchronous coordination channel between independent agent sessions | Coordination-system plan approval 2026-12-20 |
| D006 | ACCEPTED | Cross-session workstream IDs are PM, ARC, ML, BIO, UI, DATA, QA, and RELEASE. Local coding ownership remains the 16 Cursor skills | Coordination-system plan approval 2026-12-20 |
| D007 | ACCEPTED | Human issues route to TAL (`talkupferman-gif`), SEGEV (`SegevMunitz`), or BOTH. GitHub account name alone is not proof of personal approval | Coordination-system plan approval 2026-12-20 |
| D008 | ACCEPTED | PixCell remains a public repository for this coordination system. Do not publish raw slides, credentials, unpublished measurements, annotator identities beyond what is already public, or private chat dumps | Coordination-system plan approval 2026-12-20 |
| D009 | ACCEPTED | Dashboards, notification bots, and automated agent orchestration are out of scope until the basic issue workflow is in use and a human requests them | Coordination-system plan approval 2026-12-20 |
| D010 | OPEN | Whether later workstreams such as STAT should be added | Not requested in the 2026-12-20 workstream decision |
| D011 | OPEN | Biological validation status of current models and annotation rules | Not established by this coordination bootstrap; see existing research notes without treating them as newly accepted decisions |
| D013 | PROPOSED | Inside the existing two-model workflow, treat whole cells and fragments as separate classes. A frozen proposer suggests both classes; humans grade proposals 0-5; trainable Model 1 boxes and classifies; Model 2 masks and measures by class. Report whole-cell count, fragment inventory, and stained-area coverage separately. Do not add fragment counts to the cell count. Quality 5 never changes class. | Human method discussion 2026-12-31; not ACCEPTED. Needs BIO review and explicit Segev/Tal approval |

Record consequential decisions as separate ADR files named `ADR-<id>-<slug>.md`. Include status, date, proposer, approval basis, problem, alternatives, rationale, cost/risk, affected workstreams, migration/verification, and supersedes. Keep this register as the index. Do not delete superseded history.

Research notes already in the repository, including [docs/two-stage-research-decisions.md](../two-stage-research-decisions.md), remain source documents. Their presence does not automatically make every statement an `ACCEPTED` decision in this register.
