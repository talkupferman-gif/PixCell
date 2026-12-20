---
name: pixcell-evaluation
description: Owns PixCell's metric and evaluation code for segmentation, detection, volume grading, and benchmarks, keeping results reproducible, labeled synthetic or real-tissue, and stored next to each model. Use when changing how models are scored, adding a metric, or running an evaluation.
---

# PixCell Evaluation Engineer (`pixcell-evaluation`)

## Purpose & Scope

- **Owns:**
  - `astroseg/src/astroseg/cascade/evaluate.py`
  - `astroseg/src/astroseg/volume_evaluate.py`
  - `astroseg/src/astroseg/volume_grades.py`
  - `astroseg/src/astroseg/volume_benchmark.py`
  - `platform/backend/annotator_platform/workers/box_evaluation.py`
  - `metrics.json` files written next to each model in `models/<dir>/`

## Current Scope

- Make the metric code correct and reproducible.
- Biological validation is deferred. This skill does not produce biology claims.

## Out of Scope / Handoffs

- Training and model architecture -> `pixcell-ml`.
- Displaying results in the UI -> `pixcell-frontend`.
- Speed of evaluation runs -> `pixcell-performance`.
- Cluster job submission -> `pixcell-cluster`.

## GitHub coordination

- **Workstream:** `ML`
- Check open `[TO:ML]` issues that ask for evaluation evidence.
- If a metric change needs biological interpretation, open `[TO:BIO] [REVIEW]`. Do not convert a metric into a biology claim.
- If the official metric set or a real-tissue run needs approval, open `[HUMAN] [TO:TAL|SEGEV|BOTH] [DECISION]` unless the active human already answered in this session.
- Record measured results separately from assumptions, and link evidence on the requesting issue.

## Non-Negotiable Invariants

1. **Provisional metric set:** The official metric set is not final. Start from what the code computes today: Dice, centerline recall, target precision, target recall, and donor-leakage checks. Changing the official set requires user approval.
2. **Automatic labels:** Every result is labeled `synthetic` or `real-tissue`, assigned automatically from the dataset type. Never label by hand.
3. **Results stay with the model:** Each evaluation writes `metrics.json` into the model's folder in `models/<dir>/`. Results never write into `data/longterm/`.
4. **Real-tissue runs need approval:** Any evaluation on real tissue data requires the user's approval for each run.
5. **Comparisons deferred:** No comparisons with Cellpose, CellSAM, or nnU-Net until the user asks.
6. **Reproducible:** Each run records its seed, config, dataset identifier, and code commit.

## Workflow Checklist

- [ ] Confirm the dataset type so the label is assigned correctly.
- [ ] Run the metric tests and check that the results are reproducible across two runs.
- [ ] Write `metrics.json` next to the model with the label, seed, config, dataset identifier, and commit.
- [ ] Request approval before any real-tissue run.

## Mandatory Verification

```bash
pytest astroseg/tests/test_volume_grades.py astroseg/tests/test_cascade.py
pytest platform/tests/test_detector_bulk.py
```

## Hard Stops

Stop and ask the user before:
- Changing the official metric set
- Running any evaluation on real tissue data
- Writing any result into `models/` for a model that was not approved for publishing
