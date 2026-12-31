# Handoff — 2026-12-31 — ML — Part 2 single-cell CPU fallback

Status: in progress
From: ML / API / RELEASE session
To: Development testers
Related issue / PR: none
Read revision: GitHub `development` `3a4f2cf`
Commit(s): pending on `ml/part2-cell-cpu-fallback`

## Objective and boundaries

Give Part 2 **Run this cell** the same 10-second GPU-queue then CPU fallback that Part 1 already uses. **Run project cells** keeps waiting for a GPU. Human approval this turn: push GitHub `development` and sync cluster `development/`. Live `main/` promote and live `data/` writes were not requested.

## Accepted decisions / new proposals

- Cell-scope (`scope=cell`): if a GPU Part 2 job is still waiting or queued after 10 seconds, submit a CPU successor (`force_cpu`, `cpu_only`), then cancel the GPU job.
- Project-scope (`scope=project`): no CPU fallback.
- Morphology polls `/api/part2/runs/{original_id}`; status, proposal, accept, and reject follow `_cpu_fallback_to`.
- Worker path is unchanged: `part2_job.py` already honors `force_cpu`.

## Deliverables and locations

- Branch: `ml/part2-cell-cpu-fallback` from `3c36640`
- Fallback and run status: `platform/backend/annotator_platform/services/part2/runs.py`
- Proposal route successor follow: `platform/backend/annotator_platform/api/part2_models.py`
- Tests: `platform/tests/test_part2_registry.py`

## Interface changes and dependencies

- `GET /api/part2/runs/{run_id}` may return the CPU successor id. The first switch includes `fallback_from`, `fallback_reason=gpu_queue_timeout`, and `force_cpu=true`.
- Proposal, Accept, and Reject URLs that still name the original GPU run id resolve to the successor.

## Tests and evidence (commands, results, limitations)

- `PYTHONPATH=platform/backend;astroseg/src PIXCELL_PART2_STUB=1 python -m pytest platform/tests/test_part2_registry.py -q` — 8 passed.
- Cell-scope queued job older than 10 seconds becomes a CPU successor; project-scope queued job stays on the original GPU job. Polling, proposal fetch, and Accept on the original GPU run id follow the successor.
- Local tests use the Part 2 stub. They do not submit a real Slurm A100 job.

## Open questions and risks

- CPU Cellpose-SAM one 256px crop is slower than GPU (about 3.5 minutes in an earlier Development check) and uses the CPU time limit `00:30:00`.
- A job already pending on the current Development app will keep waiting for an A100 until this change is on the app in use.

## Requested action / next owner

Development testers: open Development, run Part 2 **Run this cell**, and confirm a busy A100 queue switches to CPU after about 10 seconds. Live `main/` still needs a separate promote approval.
