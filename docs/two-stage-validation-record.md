# Two-stage validation record

**Who this is for:** anyone checking what software tests were run (and what was
*not* claimed).

Updated after the code, UI and runtime review on 13 November 2026. These checks
establish software behavior on synthetic inputs, **not** biological accuracy.
See [the review and benchmark report](two-stage-code-and-ui-review.md) for
changes and measurements, and
[two-stage-local-annotation-app.md](two-stage-local-annotation-app.md) to run
the app from this monorepo.

## Completed checks

| Area | Result | Scope |
|---|---|---|
| AstroSeg models and pipelines | 60 passed | Full root suite, including 13 cascade tests: native crops and padding, alignment/missing planes, spacing, donor/grade contracts, training and resume, prediction, cache equivalence/eviction, reader cleanup, vectorized decoding, extreme input rejection and duplicate-crop association. |
| Browser-platform backend | 34 passed | Full backend suite, including cascade annotations, immutable datasets, reversible prediction acceptance, permissions, review invalidation, merge/undo, malformed settings, conditional state requests and one-query viewport loading. |
| Browser workflows | All 6 passed in one run | Box/target/grade/triplet annotation, center-only view, target search, unchanged-mask reuse across polls, offline replay and recovery, cross-plane identity, coverage undo/redo, two-user conflicts and worker dataset export. |
| Real queued-job integration | Passed | Isolated local app froze a dataset, ran both training workers on CPU, registered their models, ran detection and segmentation, and served a prediction-review overlay. |
| Frontend production build | Passed | TypeScript and Vite build of the modified browser app. |
| New Python correctness/import checks | Passed | Ruff F/I checks; this is not a claim that every legacy lint rule passes. |
| Synthetic export benchmark | 7.17 → 3.03 seconds | Median of three runs; exported array hashes identical. Not a full-WSI/GPU benchmark. |

Re-run cascade unit tests from this repo with:

```powershell
python -m pytest astroseg/tests/test_cascade.py platform/tests/test_cascade_api.py
```

(Requires the same editable installs as the local app guide.)

## What these checks do not establish

- No representative real SVS focal stack was available for an end-to-end
  acquisition audit, native OpenSlide check against that stack, or scientific
  validation.
- The supplied networks are trainable custom baselines. No useful trained
  biological weights or thin-branch accuracy guarantees are included.
- Full-slide cluster GPU throughput, peak memory and storage remain unmeasured.
- Cross-triplet identity association is currently geometric. Automatic linking
  needs a threshold calibrated on validation donors; defaults keep unresolved
  proposals.
- Unknown physical spacing and focal-plane ambiguity prevent trustworthy
  physical 3D morphology measurements.
- Pilot crop metrics are not full ownership / morphology / expert-agreement
  benchmarks.
- No cluster files or live services were updated as part of that review.

## Exercising the UI locally

Follow [two-stage-local-annotation-app.md](two-stage-local-annotation-app.md):
build the frontend, point `ANNOTATOR_CONFIG` at a local config, and start
`python -m annotator_platform`. Use fixtures or a separate permitted root for
real SVS files. Before research training, replace demo data with independent
real donors and review stack order/alignment.
