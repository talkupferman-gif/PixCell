# Handoff — 2026-12-31 — ML — fragment coverage in the two-model workflow

Status: committed on `ml/fragment-coverage-pilot`; not on GitHub `development` or cluster Development
From: ML / UI / backend session
To: human review on the topic branch
Related issue / PR: [#13](https://github.com/talkupferman-gif/PixCell/issues/13) BIO review; [#14](https://github.com/talkupferman-gif/PixCell/issues/14) HUMAN D013 decision
Read revision: GitHub `main` / `development` `6796874`
Commit(s): `9e423d7`

## Objective and boundaries

Keep the existing two-model workflow. Add fragments as a second class inside Model 1 and Model 2. A frozen stain proposer suggests both classes for human review. Whole-cell count, fragment inventory, and stained-area coverage stay separate.

The user asked to implement this on a new branch and not into `development`. Live `main/`, GitHub `development`, and cluster `development/` were not written.

## Accepted decisions / new proposals

- D013 remains **PROPOSED**. Implementation on this branch is a reversible prototype, not an accepted architecture decision.
- Model 1 boxes and classifies `whole_cell` and `fragment`. Model 1 does not mask.
- Model 2 masks the exported crop. Whole cells keep morphology. Fragments keep coverage/area.
- Frozen proposer output is an unreviewed proposal, not a confirmed annotation.
- Completing a tile means every whole cell and fragment on that tile was reviewed.
- Quality 0 skips that box in later Part-1 training snapshots. Quality 5 never changes class.
- One-class seed checkpoints still predict `whole_cell`. YOLO11/RT-DETR training tries a two-class head and falls back to one class if the parent cannot load.

## Deliverables and locations

- Branch: `ml/fragment-coverage-pilot`
- Class helpers: `platform/backend/annotator_platform/services/object_classes.py`
- Frozen proposer: `platform/backend/annotator_platform/services/stain_proposer.py`
- Box class, stain proposals, coverage API: `platform/backend/annotator_platform/api/simple_flow.py`
- Experiment note: `docs/experiments/2026-12-31-fragment-coverage-pilot.md`

## Interface changes and dependencies

- Box records may include `object_class`. Missing values mean `whole_cell`.
- `POST /api/detection-tiles/{id}/propose-stain` returns unreviewed proposals.
- `GET /api/projects/{id}/coverage` reports whole-cell count, fragment count, and mask areas separately.
- Detector proposal stores may include a `class` column. Older stores without that column still load as `whole_cell`.

## Tests and evidence (commands, results, limitations)

- `pytest platform/tests/test_fragment_coverage.py platform/tests/test_simple_flow.py platform/tests/test_box_windows.py platform/tests/test_part1_sync.py platform/tests/test_detector_bulk.py platform/tests/test_hardening.py` — 64 passed
- `npx tsc --noEmit` and `npm run build` — passed
- `pytest platform/tests/test_detector_families.py` — 29 passed, 1 skipped; 4 fine-tune cases failed in this Windows review venv because `openslide` is not installed for `box_evaluation.py`. That import is pre-existing. The fake detector accepted the new `classes` argument.
- Stain proposer tests used a synthetic brown-blob image, not real tissue
- QA before topic-branch push: PASS WITH WARNINGS
- No GitHub `development` push and no cluster Development sync

## Open questions and risks

- BIO review of vessel, process-only pieces, and soma-absent cells is still open on #13
- D013 is not ACCEPTED
- Human Quality 0-5 grading of the original private overlay was not done
- One-class published detectors will not emit fragment class until a two-class child is trained
- HUMAN #2, #6, and #8 remain open and do not block this branch work

## Requested action / next owner

Review the topic branch. Do not merge to GitHub `development` or sync cluster Development unless Segev or Tal ask for that step.

## GitHub issues

- [#13](https://github.com/talkupferman-gif/PixCell/issues/13) `[TO:BIO] [REVIEW] Whole-cell versus fragment class meaning in the two-model workflow`
- [#14](https://github.com/talkupferman-gif/PixCell/issues/14) `[HUMAN] [TO:BOTH] [DECISION] Accept two-class cell/fragment coverage inside the two-model workflow?`
