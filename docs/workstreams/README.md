# Workstreams and dependencies

GitHub workstreams are the cross-session routing IDs for PixCell. They are **not** a replacement for the 16 local Cursor skills in [AGENTS.md](../../AGENTS.md). Skills still own local coding paths. Workstreams own asynchronous requests between independent agent sessions, including Tal's sessions and Segev's sessions.

Last baseline: 2026-12-20.

## Registry

| ID | Workstream | Responsibility | Status |
|---|---|---|---|
| PM | Project management | Goals, milestones, prioritization, human routing, coordination bootstrap | Active for coordination setup |
| ARC | Architecture and integration | Shared architecture, contracts, cross-skill integration | Awaiting context capture |
| ML | Machine learning | AstroSeg, detectors, training, evaluation methodology | Awaiting context capture |
| BIO | Biology | Biological validity of stains, cell types, and annotation meaning | Awaiting context capture |
| UI | User interface | Annotation platform interface and researcher workflow | Awaiting context capture |
| DATA | Data and reproducibility | LIF/stack conversion, cluster `data/`, provenance, reproducibility | Awaiting context capture |
| QA | Quality assurance | Independent review and test evidence | Awaiting context capture |
| RELEASE | Release and cluster deploy | GitHub `development` for Development sync, GitHub `main` for the live version, promote/rollback ceremony | Awaiting context capture |

A missing `docs/context/<ID>.md` means that workstream has not captured context yet. Do not invent its contents.

## Local skill mapping

A coding session still loads the owning Cursor skill. For GitHub routing, map that work to one primary workstream:

| Local skill | Primary GitHub workstream |
|---|---|
| `pixcell-lead` | PM, or ARC when the task is architecture/integration |
| `pixcell-docs` | PM for coordination docs; otherwise the workstream whose behavior changed |
| `pixcell-ml` | ML |
| `pixcell-evaluation` | ML |
| `pixcell-frontend` | UI |
| `pixcell-launcher` | UI |
| `pixcell-backend` | ARC for shared API/integration; UI when the change is researcher-facing workflow |
| `pixcell-annotations` | UI, with BIO review when annotation meaning changes |
| `pixcell-images` | DATA |
| `pixcell-data` | DATA |
| `pixcell-cluster` | DATA for runtime/data jobs; RELEASE when the work is deploy/promote |
| `pixcell-release` | RELEASE |
| `pixcell-environment` | RELEASE for deploy runtime; ARC when the change is a shared dependency contract |
| `pixcell-security` | ARC, with human escalation for access/privacy |
| `pixcell-performance` | QA for measurement evidence; ARC when speed budgets change shared design |
| `pixcell-qa-review` | QA |

If mapping is ambiguous, ask the human which workstream is assigned. Do not claim two primary recipients on one issue.

## Boundaries

- PM coordinates sequencing. PM does not silently approve architecture, biology, or release.
- ARC mediates shared interfaces. ARC does not own biological claims or live-data writes.
- ML defines computational methods and measured model behavior. ML does not declare biological validity.
- BIO evaluates biological assumptions. BIO does not implement application code.
- UI owns researcher-facing workflow. UI does not change model contracts without ML/ARC review.
- DATA owns conversion, provenance, and cluster data handling. DATA does not promote releases.
- QA reviews evidence. QA does not implement the change under review.
- RELEASE executes the GitHub-to-cluster ceremony only after explicit Segev or Tal approval.

## Integration dependencies

- UI and ML changes that alter annotation meaning need BIO review when the scientific interpretation is affected.
- Shared API, schema, or model-contract changes need ARC review.
- DATA conversion or cluster-data changes that affect the app need ARC/UI awareness.
- QA review is required before proposing a normal feature commit or push, per [AGENTS.md](../../AGENTS.md).
- RELEASE actions remain blocked on explicit human approval even if a GitHub issue is `READY`.

## Report format

Update via a focused PR or issue comment: owner, status (`planned` / `in progress` / `blocked` / `ready for review` / `integrated`), scope, latest commit or issue, dependencies, known risk, next step. Link concrete evidence. Do not self-certify production readiness, biological validation, or cluster promotion.
