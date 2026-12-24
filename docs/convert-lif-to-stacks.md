# Convert LIF files to stacks

Scripts live in `tools/lif_conversion/`. Converts Leica `.lif` confocal z-stacks into the per-plane, packed-RGB TIFF stacks (plus `stack.json`
manifests, `StackManifest` schema v1) that the AstroSeg Annotator platform and the `astroseg` training
package read. Raw LIF files are only ever opened read-only.

## Files

| File | Purpose |
|---|---|
| `lif_to_stacks.py` | `inventory`, `plan`, `convert`, `validate` subcommands |
| `channel_mapping.yaml` | LUT-colour to marker mapping, pack definitions, normalisation, selection rules, donor/split identity |
| `expected_inventory.json` | Numbers read from the LIF headers (pixel size, z step, z planes) used to check the inventory |
| `lif_block_reader.py` | Independent minimal LIF block reader (no readlif), used for verification |
| `verify_conversion.py` | Recomputes sample planes from raw bytes with the minimal reader and requires exact equality |
| `register_converted_stacks.py` | Bulk-registers converted stacks into projects through the REST API |
| `probe_formats.py`, `make_preview.py` | TIFF layout measurements, PNG previews |
| `setup_env.sh`, `requirements-lif.txt` | Creates the `lif_env` overlay venv (readlif on top of the `cellannotator` env) |
| `tests/` | pytest suite with a synthetic LIF writer |

## Decisions encoded in `channel_mapping.yaml`

* Channels are matched by **LUT colour**, because channel order differs between files:
  DAPI = Blue, GFAP = Yellow, IBA1 = Green, MAP2 = Red.
* Two packs per element, both `H x W x 3` uint8:
  `astro` = R GFAP, G zeros, B DAPI; `microglia` = R IBA1, G zeros, B DAPI. MAP2 is not packed (recorded in provenance).
* **Normalisation is per stack**, not per plane: the 1st and 99.8th percentiles per channel are estimated once
  from 8 evenly spaced planes (x/y subsampled by 4) and reused for every plane, so z intensity is not distorted.
  (`astroseg.channels.percentile_normalize_plane` is per plane and is not used for z-stacks; the same rule
  and the same uint8 conversion are used, which a test checks.) Bounds are stored in `norm_params.json` and
  `provenance.json`, and reused when a run is resumed.
* Selected elements: merged mosaics and non-tiled single fields of view. Skipped: tile scans (M > 1),
  `240924_pltR_3DIV_merged_only.lif`, `ctr_gfap`, anything missing a Blue, Yellow or Green LUT.
* Donor / specimen / split are **placeholders** (`UNASSIGNED_*`, split `train`) until real IDs are supplied
  (`identity.per_element` in the YAML, then `convert --manifests-only`). With all-train placeholders there is
  no validation split and no donor-leakage protection.
* z: `z_um` is computed from the LIF header (`Origin + k * Length/(N-1)`), planes are sorted ascending
  (planes are flipped when the LIF step is negative; recorded as `z_flipped` and in provenance), and `z_um` is
  relative to the lowest plane. Pixel size is `Length/(N-1)` from the header, cross-checked against readlif.

## TIFF layout (important)

The platform's detector and evaluation workers call `openslide.OpenSlide(...)` directly. OpenSlide cannot open
strip-based TIFFs, so the default layout is `tiled_pyramid` (uncompressed, 256 px tiles, reduced-resolution
IFDs, physical resolution written so OpenSlide reports the right `mpp`). The trade-off: such planes are not
`tifffile.memmap`-able, so `astroseg.StackReader` loads the whole plane for each cached handle (planes are
at most about 59 MB here, under its 64 MB limit). Set `output.tiff: strip` for memmappable output (viewer works
through the Pillow fallback, detector jobs do not).

## Running (always through Slurm)

```bash
# environment (once)
ssh cluster 'cd <work> && python3 /ems/elsc-labs/habib-n/Shared/lab-tools/cluster/submit_job.py -o logs/ --no-r-script -c 2 -m 4g -J lif-env --no-notify "bash <work>/tools/lif_conversion/setup_env.sh"'

PY=<lif_env>/bin/python
$PY tools/lif_conversion/lif_to_stacks.py inventory --lif <file.lif> [...] --out inventory.json
$PY tools/lif_conversion/lif_to_stacks.py plan      --lif <file.lif>              # expected disk usage
$PY tools/lif_conversion/lif_to_stacks.py convert   --lif <file.lif> [--elements NAME ...] --out-root <converted-root>
$PLATFORM_PY tools/lif_conversion/lif_to_stacks.py validate --root <converted-root>/<lif>
$PY tools/lif_conversion/verify_conversion.py --stack-root <converted-root>/<lif>
```

`convert` is idempotent: complete stacks (`COMPLETE.json` with the same converter version and layout) are
skipped; an interrupted stack is resumed (existing valid planes are kept, normalisation bounds are reused).
It prints the expected disk usage first and refuses to run when free space is insufficient or when the output
root is inside the raw-data tree.

## Output layout

```
<converted-root>/<lif stem>/<element slug>/
    norm_params.json
    astro/      plane_0000.tif ... stack.json provenance.json COMPLETE.json
    microglia/  plane_0000.tif ... stack.json provenance.json COMPLETE.json
```

## Project intake in the app

Configure `source.import_roots` with the read-only folder that holds the LIF files. Do not add that folder to
`source.permitted_roots` unless it is also an SVS project source. The SVS browser still lists only
`permitted_roots`.

An administrator can create a project from a LIF path, or import another LIF into a project that was created
from LIF. SVS projects keep their original source folder. The app:

1. Opens the LIF read-only and leaves the original file in place.
2. Converts selected stacks into `working/projects/<project_id>/converted` (or `cell_sets/<project_id>/converted`
   when the six-folder layout is off).
3. Runs validate and `verify_conversion.py` before registration.
4. Registers the converted stacks so they open in the existing viewer.

If the app environment does not include `readlif`, set `source.lif_python` to an interpreter that does.
Original LIF files are never copied into project storage.

## Registering in the platform

Manual registration still works for a converted root that is already the project `source_folder`. That root must
be readable by the instance: either listed in `source.permitted_roots`, or the per-project converted folder
created by LIF intake. Use a throwaway or test instance first.

```bash
ANNOTATOR_PASSWORD=... python register_converted_stacks.py --base-url http://127.0.0.1:PORT --username admin \
    --stack-root <converted-root> [--dry-run] [--group-by lif_pack]
```

## Tests

`tools/lif_conversion/tests/` (needs `readlif`, `astroseg`, optionally `openslide`):
`ASTROSEG_SRC=<astroseg/src> python -m pytest tools/lif_conversion/tests`
