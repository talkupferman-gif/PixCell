---
name: pixcell-images
description: Governs PixCell microscopy image handling (TIFF/WSI-first slide reading, tile caching, coordinates, and focal-plane ordering in slides.py, plus optional Leica LIF conversion in tools/lif_conversion/). Use when working with slides, tiling, pyramids, or LIF conversion.
---

# PixCell Image & LIF Engineer (`pixcell-images`)

## Purpose & Scope

- **Owns:**
  - Primary TIFF/WSI path: `platform/backend/annotator_platform/services/slides.py`
  - Optional Leica `.lif` intake path: `tools/lif_conversion/` (`lif_to_stacks.py`, `lif_block_reader.py`, `probe_formats.py`, `verify_conversion.py`, `register_converted_stacks.py`, `make_preview.py`, `setup_env.sh`, `tests/`)
  - `docs/convert-lif-to-stacks.md`

## Out of Scope / Handoffs

- FastAPI route handlers & auth -> `pixcell-backend`.
- Annotation masks & Stage-2 crops -> `pixcell-annotations`.
- PyTorch model transforms -> `pixcell-ml`.
- Slurm conversion job submission -> `pixcell-cluster`.

## GitHub coordination

- **Workstream:** `DATA`
- Check open `[TO:DATA]` issues before conversion or coordinate-contract work.
- If channel mapping, pixel size, z-order, or stain meaning is uncertain, open `[TO:BIO] [QUERY]` or `[HUMAN] [INPUT]`. Do not invent acquisition metadata.
- Ask `[TO:ARC]` / `[TO:UI]` when a conversion or slide-serving change affects the app contract.
- Never put raw slides or unpublished measurements on the public GitHub repo.

## Non-Negotiable Invariants

1. **TIFF/WSI-first, raw sources stay external:** Keep raw microscopy slides (TIFF, SVS, LIF) in configured external directories (`source.permitted_roots`). Never copy raw slides into `data/`.
2. **Coordinate & focal-plane fidelity:** Preserve native pixel coordinates, readable pyramid levels, pixel size, z-spacing, and explicit focal-plane z-ordering. Never silently change coordinate systems or intensity scaling.
3. **Tile-serving efficiency (`slides.py`):**
   - Avoid unnecessary PNG -> decode -> resize -> JPEG round-trips for internal callers; serve raw RGB/`Image` internally and encode JPEG once for HTTP responses.
   - Keep the tile cache bounded (`storage.tile_cache_mb`) and aligned for cache hits.
4. **Optional Leica `.lif` intake contract:**
   - When converting `.lif` files into 8-bit RGB tiled TIFFs, always record raw source path, channel mapping, dimensions, pixel/z-spacing, and normalization bounds in the conversion manifest so quantitative fluorescence analysis can trace back to original intensities.
   - **Hard gate:** always run `tools/lif_conversion/verify_conversion.py` BEFORE `tools/lif_conversion/register_converted_stacks.py`.

## Workflow Checklist

- [ ] Confirm raw image paths remain outside `data/` under `source.permitted_roots`.
- [ ] For `slides.py` edits, verify no redundant PNG round-trips and bounded memory/cache use.
- [ ] For `.lif` conversions, verify manifest metadata and run `verify_conversion.py` prior to registration.
- [ ] Run mandatory tests below before handoff.

## Mandatory Verification

```bash
pytest tools/lif_conversion/tests/
pytest platform/tests/test_stage1_wsi.py platform/tests/test_lif_stacks.py
```

## Hard Stops

Stop and ask the user before registering converted stacks into live cluster `data/annotator.db` or pushing to GitHub `origin/main` or GitHub `origin/development`.
