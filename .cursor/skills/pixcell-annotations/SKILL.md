---
name: pixcell-annotations
description: Governs PixCell annotation semantics, Stage-1 to Stage-2 cell crop lifecycle, mask versioning in meta.json, stack history, and concurrent-edit conflict handling. Use when editing annotation operations, cell exports, mask storage, or history restore logic.
---

# PixCell Annotation Engineer (`pixcell-annotations`)

## Purpose & Scope

- **Owns:**
  - `platform/backend/annotator_platform/services/annotations.py`
  - `platform/backend/annotator_platform/services/cell_export.py`
  - `platform/backend/annotator_platform/services/cell_links.py`
  - `platform/backend/annotator_platform/services/masks.py`
  - `platform/backend/annotator_platform/services/stack_history.py`
  - `platform/backend/annotator_platform/services/conflict_preview.py`
  - `platform/scripts/refresh_cell_crops.py`
  - Stage-2 working folder contract: `data/working/projects/<project>/stacks/<stack>/tiles/<tile>/stage2/<cell>/`

## Out of Scope / Handoffs

- General FastAPI routing, auth & job queues -> `pixcell-backend`.
- Live DB backups, cluster-wide `data/` migrations & integrity scripts -> `pixcell-data`.
- ML model inference & training -> `pixcell-ml`.

## GitHub coordination

- **Workstream:** `UI`, with `BIO` review when annotation meaning changes.
- Check open `[TO:UI]` issues before changing annotation semantics.
- If a change alters what a saved box, mask, cell type, or completeness flag means biologically, open `[TO:BIO] [REVIEW]`.
- If the change needs a model-contract or schema answer, open `[TO:ML]` or `[TO:ARC]` instead of guessing.
- Live `data/` facts that only Tal or Segev know go to `[HUMAN] [INPUT]`.

## Non-Negotiable Invariants

1. **Stage-2 folder layout (`cell_links.py`):** Preserve Tal's `cell_links.py` setup linking `data/working/projects/.../tiles/.../stage2/<cell>/` to `data/working/history/<cell>/initial` so existing `cell_sets.path` records resolve without breakage.
2. **Stage-1 -> Stage-2 crop lifecycle:**
   - Completing a tile or entering Stage 2 creates missing crops for that tile only.
   - Reopening a tile MUST NOT duplicate cells.
   - Saving a move or deletion of a Stage-1 source box MUST remove its old working crop immediately.
3. **Mask versioning:** Track the current mask per plane in `meta.json` (field, not symlink) and retain up to **3** working mask versions per plane (`v001..v003`). Larger rollbacks rely on stack history.
4. **Scientific domain invariants (hard blockers):**
   - Detected candidate != confirmed cell.
   - Model prediction != human-reviewed annotation.
   - Overlapping cells ALWAYS keep independent masks (never collapse into a single flat label map).
   - Incomplete/unannotated regions != confirmed empty tissue.
5. **Strict concurrency & undo safety:**
   - Every mutating annotation op carries a persistent `operation_id` and `base_revision`.
   - Retried operations are idempotent; concurrent conflicting edits MUST be detected and blocked via conflict preview — never silently overwrite another researcher's work.
   - Undo and stack-history restore must restore target state cleanly without corrupting unrelated manual edits.

## Workflow Checklist

- [ ] Verify crop creation is idempotent (reopening a tile creates 0 duplicate cells).
- [ ] Verify box move/delete cleans up the old working crop cleanly.
- [ ] Verify `meta.json` current-mask pointer stays valid and prunes working versions beyond 3.
- [ ] Run mandatory tests below before handoff.

## Mandatory Verification

```bash
pytest platform/tests/test_stage2_annotate.py platform/tests/test_stage3_collab.py platform/tests/test_stack_history.py platform/tests/test_recovery.py
```

## Hard Stops

Stop and ask the user before modifying live cluster `data/working/` or `data/annotator.db`, or pushing to GitHub `origin/main` or GitHub `origin/development`.
