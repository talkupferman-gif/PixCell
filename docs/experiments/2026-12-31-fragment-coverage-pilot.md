# Experiment — 2026-12-31 — frozen proposer for cells and fragments

Status: EXPERIMENT
Workstream: ML, with BIO review required
Related decision: D013 PROPOSED
Related issues: [#13](https://github.com/talkupferman-gif/PixCell/issues/13), [#14](https://github.com/talkupferman-gif/PixCell/issues/14)
Read revision: GitHub `main` `6796874`
Software: local frozen stain-rule proposer; no PixCell model training

## Question

Can a basic un-tunable proposer suggest both whole cells and fragments on a real IHC field, so humans can grade proposals instead of drawing every object?

## Conditions and inputs

- Input: one private review field supplied in the active session. The image is not stored in this public repository.
- Proposer: fixed DAB brown threshold, small opening/closing, connected components, then a size/shape heuristic that labels large components `whole_cell` and smaller components `fragment`.
- Thresholds were frozen before counting. The proposer was not trained or tuned on PixCell labels.
- This is `real-tissue` proposal evidence, not a confirmed annotation and not a biological accuracy claim.

## What was measured

The pilot checked whether the frozen proposer:

- finds large ramified stained cells
- finds small disconnected stained pieces
- produces two proposal classes that a human could grade
- leaves obvious review problems that quality grades would need to catch

Numeric counts from the private field are withheld from this public note.

## Observed results

- The proposer produced both `whole_cell` and `fragment` boxes on the same field.
- Several large branching cells received whole-cell proposals, including the cell marked in the original review image.
- Many small brown specks and short processes received fragment proposals.
- The stain mask covered stained processes and cell bodies, not only somas.
- Review problems were immediate: vessel wall was proposed as stained objects; some process pieces near a soma were split from the parent cell; the size heuristic is not a biological class rule.
- Unreviewed proposer output is not a confirmed cell count, fragment count, or coverage measurement.

## What remains untested

- Human Quality 0-5 grading of the proposals
- A complete-tile miss check for cells and fragments the proposer skipped
- Session inspection of the overlay found both classes and clear false positives; that inspection is not a human grade
- Native-resolution WSI tiles rather than a compressed review screenshot
- Trainable Model 1 / Model 2 two-class learning from graded proposals
- Agreement between human reviewers on cell versus fragment

## Decision status

This result stays EXPERIMENT evidence for D013. It does not make D013 ACCEPTED. A later session implemented a reversible two-class prototype on branch `ml/fragment-coverage-pilot`. That prototype is not an accepted production model or a live-app change.
