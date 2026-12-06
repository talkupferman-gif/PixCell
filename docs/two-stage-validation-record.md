# Local two-stage implementation: validation record

Updated after the code, UI and runtime review on 13 November 2026. These checks establish software behavior on synthetic inputs, not biological accuracy. See [the review and benchmark report](two-stage-code-and-ui-review.md) for changes and measurements.

## Completed checks

| Area | Result | Scope |
|---|---|---|
| AstroSeg models and pipelines | 60 passed | Full root suite, including 13 cascade tests: native crops and padding, alignment/missing planes, spacing, donor/grade contracts, training and resume, prediction, cache equivalence/eviction, reader cleanup, vectorized decoding, extreme input rejection and duplicate-crop association. |
| Browser-platform backend | 34 passed | Full backend suite, including cascade annotations, immutable datasets, reversible prediction acceptance, permissions, review invalidation, merge/undo, malformed settings, conditional state requests and one-query viewport loading. |
| Browser workflows | All 6 passed in one run | Box/target/grade/triplet annotation, center-only view, target search, unchanged-mask reuse across polls, offline replay and recovery, cross-plane identity, coverage undo/redo, two-user conflicts and worker dataset export. |
| Real queued-job integration | Passed | Isolated local app froze a dataset, ran both training workers on CPU, registered their models, ran detection and segmentation, and served a prediction-review overlay. Results: `runs/cascade_job_verification.json`. |
| Frontend production build | Passed | TypeScript and Vite build of the modified browser app. |
| Local startup | Passed | Persistent initialization and built frontend/API routes using `scripts/start_cascade_local.py --check`. |
| New Python correctness/import checks | Passed | Ruff F/I checks; this is not a claim that every legacy lint rule passes. |
| Synthetic export benchmark | 7.17 → 3.03 seconds | Median of three runs; exported array hashes identical. Not a full-WSI/GPU benchmark. |

The root model sources and the release source copy are synchronized. Existing release ZIPs and historical checksum manifests are not rebuilt by this handoff and must not be used as the updated application.

## What these checks do not establish

- No representative real SVS focal stack was available for an end-to-end acquisition audit, native OpenSlide installation check against that stack, or scientific validation.
- The supplied networks are trainable custom baselines. No useful trained biological weights, foundation-model weights, or thin-branch accuracy guarantees are included.
- Full-slide cluster GPU throughput, peak memory and storage requirements remain unmeasured. Local CPU tests do not establish those limits.
- Cross-triplet identity association is currently geometric. Automatic linking needs a threshold calibrated on validation donors; default results retain unresolved proposals.
- Unknown physical spacing and focal-plane ambiguity prevent trustworthy physical 3D morphology measurements. Per-plane target masks are not proof of depth localization.
- The evaluation command provides pilot crop metrics. Full ownership, morphology, thickness-stratified recall and expert-agreement benchmarks still require representative annotations and additional evaluation work.
- No cluster files, running cluster services, or deployment configuration were updated.

## Start testing locally

Run `Start-AstroSegCascadeLocal.ps1` from the project directory and open `http://127.0.0.1:8085`. The terminal prints the local login credentials. The default launch uses persistent synthetic demo projects; follow [two-stage-local-annotation-app.md](two-stage-local-annotation-app.md) to configure a separate data directory for real SVS files.

Use the demo to exercise annotation, recovery, frozen exports and queued training. Before training for research, replace the demo data with independent real donors, review stack order/alignment, and freeze validation criteria.
