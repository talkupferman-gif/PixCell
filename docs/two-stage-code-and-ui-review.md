# Two-stage code and UI review

**Who this is for:** people who want the measured local performance and UI
changes from the November 2026 cascade work.

Reviewed on 13 November 2026. Changes were local to `astroseg` and the browser
platform in this tree; no cluster deployment or retraining on biological images
was performed. How to run locally:
[two-stage-local-annotation-app.md](two-stage-local-annotation-app.md).

## Runtime

| Check | Before | After | Interpretation |
|---|---:|---:|---|
| Synthetic sparse mask export, median of three runs | 7.17 s | 3.03 s | About 2.4× faster; all exported arrays have the same SHA-256 digest. |
| Initial production JavaScript | 488.54 kB | 173.14 kB | About 65% smaller initial download. Workspace code loads on demand; total code is not eliminated. |
| Initial production JavaScript, gzip | 136.76 kB | 56.50 kB | Approximately 59% smaller compressed initial download. |
| Unchanged mask downloads across two collaboration polls | Previously reloaded | Zero | Verified in a browser after the mask loaded. |
| Database queries for viewport cell/mask lookup | One cell query plus one mask query per cell | One joined query | Plane and viewport bounds are filtered in the database. |

The export fixture contains 24 compressed prediction fragments at 192×192 pixels over three planes, producing 720 sparse chunks. Timing includes fusion and writing output files on this Windows computer. Historical timing reports were written under a local `runs/cascade_benchmark/` tree during that review. This does not measure whole-slide SVS I/O, GPU inference, network storage, or total training time.

Prediction arrays are decompressed once per cache entry, using a 64 MiB LRU cache scoped to an export/reconciliation operation. This budget bounds retained cache arrays, not total process memory. Larger individual fragments can be processed without retention. No full-slide array is introduced.

Training reuses up to two stack readers per dataset, with three plane handles per reader, instead of opening and inspecting files for every sample. Training and evaluation explicitly close readers, including on failure. Detector decoding transfers all detected points/boxes from the device together rather than synchronizing repeatedly per cell.

## Correctness and resilience

- Cross-triplet agreement now fuses overlapping crops before counting supporting pixels. Repeated crops cannot multiply the same evidence. This changes association scores in overlapping regions; calibrate linking thresholds against this implementation.
- Extreme detector extents are rejected before constructing huge crop-coordinate lists. Invalid integer settings, nonfinite values, malformed coordinates and string-valued review flags produce validation errors.
- Conditional annotation polling retains authorization checks and invalidates after geometry, review, or grade changes.
- Mask version identifiers are included in viewport responses, so cached overlays and completeness indicators reflect actual edits.
- Independent cell overlaps, native coordinates, donor splits, quality-grade meanings, checkpoint loading and epoch-boundary resume are retained.

## Interface

- Searchable target list with 50 entries per page; selecting a target opens its source plane.
- Larger center-plane view, optional center-only focus, and synchronized neighboring views.
- Clear mode headings, active overlay toggles, setup reminders and per-plane completeness feedback.
- Online/offline and pending-edit status; stale network warnings clear after successful reconnection.
- Existing mask images are retained until their versions change. Mask fetch/decode concurrency is limited to four per canvas; repainting is coalesced per animation frame.
- Overlay changes no longer dispatch global resize events or force WSI tile redraws. Closed-loop stroke length is accumulated incrementally.
- Known spacing can be cleared back to unknown. Switching stacks resets workspace state. Existing workspace, recovery and collaboration tools remain available.

## Validation

See [the validation record](two-stage-validation-record.md) for final suite results. Regression coverage includes cache eviction/output equivalence, duplicate-crop association, native crops and alignment, deterministic resume, bounded reader reuse/cleanup, input validation, conditional polling authorization, one-query viewport lookup, offline replay, conflict recovery and actual queued training/prediction.

Real-stain thin-process accuracy, branch ownership, acquisition suitability, GPU memory/throughput and cluster storage behavior still require representative SVS stacks and expert annotations.
