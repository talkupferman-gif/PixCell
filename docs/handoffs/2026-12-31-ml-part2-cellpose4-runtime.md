# Handoff — 2026-12-31 — ML — Part 2 Cellpose 4 runtime and Microglia SVS path

Status: ready for review
From: ML / DATA / RELEASE session
To: Development testers
Related issue / PR: none
Read revision: GitHub `development` `6efb140`
Commit(s): pending on `ml/part2-cellpose4-runtime`

## Objective and boundaries

Install a Cellpose 4 runtime so Development Part 2 **Run this cell** can load the official `cpsam` checkpoint, and permit the new Microglia SVS source folder on Development staging. Live `main/` and live `data/` were not changed.

## Accepted decisions / new proposals

- Part 2 jobs re-exec into `development/runtimes/part2-cellpose` when that environment has `env/bin/python`. The live app venv stays on Cellpose 3.
- Development staging `source.permitted_roots` now includes `/ems/elsc-labs/habib-n/tal.kupferman/BTR Images` and `/ems/elsc-labs/habib-n/tal.kupferman/BTR Images/Microglia SVS images`.
- Human approval this turn: install and verify the Cellpose 4 runtime, then push GitHub `development` and sync cluster `development/`. Live promote was not requested.

## Deliverables and locations

- Branch: `ml/part2-cellpose4-runtime` from `development` `6efb140`
- Runtime path: `platform/backend/annotator_platform/services/part2/paths.py`
- Installed runtime: `development/runtimes/part2-cellpose` (Cellpose 4.3, torch 2.6.0+cu124)
- Staging config: `development/staging/config.yaml`

## Interface changes and dependencies

- No API route change. Seed runtime selection prefers an installed Cellpose 4 environment.

## Tests and evidence (commands, results, limitations)

- Review-venv pytest: `test_part2_cellpose_sam.py`, `test_part2_registry.py`, `test_part1_registry.py` — 18 passed
- Runtime install job `968482` completed with Cellpose 4.3
- CPU verify job `968854` loaded official `cpsam` and wrote a 2D uint8 0/1 proposal mask
- GPU verify job `968725` failed on RTX PRO 6000 Blackwell because torch 2.6.0+cu124 has no sm_120 kernels
- GPU verify job `968773` requested `gpu:a100:1` and was still pending while all A100s were allocated
- Staging config now resolves the Microglia SVS folder; the running Development pilot still needs a restart to load that config

## Open questions and risks

- Seed output is not biologically confirmed
- Development restart is blocked while a launcher lease is fresh
- Open HUMAN items #2, #6, #8, and #14 do not block this work

## Requested action / next owner

After the runtime code is on cluster `development/`, restart the Development pilot when no one is connected, then reopen Development, browse the Microglia SVS folder, and click **Run this cell** on `cpsam`. Do not promote live `main/` unless separately approved.
