# PixCell Speed Budgets

Each budget is set from a measured baseline on a staging copy of a real stack. Until a baseline is recorded, the target is `TBD`.

| Tracked operation | Baseline | Budget | Regression limit | Last measured |
|---|---|---|---|---|
| Tile open latency | TBD | TBD | +20% | - |
| Cascade reconcile and export time | TBD | TBD | +20% | - |
| Detector time per window | TBD | TBD | +20% | - |
| Detector time per job | TBD | TBD | +20% | - |
| Mask save latency | TBD | TBD | +20% | - |
| Training throughput (samples per second) | TBD | TBD | -20% | - |
| Frontend bundle size and first load | TBD | TBD | +20% | - |

Rules:
- Only the user changes a budget value.
- Baselines and results are stored in `data/artifacts/benchmarks/`.
