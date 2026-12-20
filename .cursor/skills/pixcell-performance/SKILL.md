---
name: pixcell-performance
description: Measures and enforces PixCell runtime speed budgets for tile opening, cascade reconcile and export, detector jobs, mask saves, training throughput, and frontend bundle size using cluster benchmarks on real staging data. Use when a change may affect speed, when setting or updating budgets, or when investigating a slowdown.
---

# PixCell Performance Engineer (`pixcell-performance`)

## Purpose & Scope

- **Owns:**
  - `.cursor/skills/pixcell-performance/budgets.md` (speed budgets for each tracked operation)
  - The benchmark harness, planned at `platform/scripts/bench/` (create it when the first benchmark is built)
  - Benchmark run records under `data/artifacts/benchmarks/` on the cluster

## Tracked Operations

1. Tile open latency (time until a tile image appears in the browser)
2. Cascade reconcile and export time
3. Detector time per window and per job
4. Mask save latency (one annotation edit)
5. Training throughput (samples per second, GPU idle time)
6. Frontend bundle size and first-load time

## Out of Scope / Handoffs

- Biological accuracy of results -> `pixcell-evaluation`.
- Cluster hardware and Slurm settings -> `pixcell-cluster`.
- Code fixes -> the owning skill (for example, PNG round-trips in `slides.py` go to `pixcell-images`; async blocking goes to `pixcell-backend`; DataLoader settings go to `pixcell-ml`; bundle splitting goes to `pixcell-frontend`).

## GitHub coordination

- **Workstream:** `QA` for measurement evidence; `ARC` when a speed budget changes shared design.
- Check open `[TO:QA]` issues that ask for benchmark evidence.
- If a regression needs a code fix, open `[TO:<owning workstream>] [TASK]` rather than editing another skill's files.
- Report measured baselines and new numbers on the requesting issue. Do not treat a missing measurement as a pass.

## Non-Negotiable Invariants

1. **Measure before optimizing:** No optimization is proposed without a profile or a recorded baseline.
2. **Before and after:** Every speed-related change records the baseline and the new number in `data/artifacts/benchmarks/`.
3. **Real data first:** Benchmarks run on a copy of a real stack in the cluster staging area. Synthetic fixtures may be used for quick checks but never as the final result.
4. **Cluster only, through Slurm:** Benchmark jobs are submitted with `sbatch`, with an explicit partition, resources, time limit, and log path in `data/artifacts/jobs/<job_id>/`. Nothing long-running runs on the login node.
5. **Regression rule:** A change that makes any tracked operation more than 20% slower is blocked until the owning skill and the user agree on the trade-off.
6. **Propose, then implement:** This skill proposes the fix. The owning skill implements it only after user approval.
7. **Staging only:** Benchmarks never write to live `data/` or `main/`.

## Workflow Checklist

- [ ] Identify which tracked operations the change can affect.
- [ ] Confirm a baseline exists in `budgets.md` or `data/artifacts/benchmarks/`; if not, record one first.
- [ ] Run the benchmark on the staging stack through `sbatch` and store the results.
- [ ] Compare against budgets; if any operation is more than 20% slower, stop and report.
- [ ] Update `budgets.md` only when the user approves a new target.

## Mandatory Verification

- Benchmark job submitted with `sbatch`; log file exists in the job folder.
- Results file stored in `data/artifacts/benchmarks/<date>_<label>/`.
- Comparison against the budget in `.cursor/skills/pixcell-performance/budgets.md` is written into the handoff report.

## Hard Stops

Stop and ask the user before:
- Changing any budget target
- Submitting a benchmark that will run longer than the agreed time limit
- Starting any change to code owned by another skill
