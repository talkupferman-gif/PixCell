# Convert LIF files to stacks

**Who this is for:** people turning Leica `.lif` confocal z-stacks into the
per-plane TIFF packs the annotator and `astroseg` read.

Scripts live in `tools/lif_conversion/` in this repo. On the cluster, the LIF
working tree is under:

`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/lif/`

| Cluster path | Role |
|---|---|
| `lif/lif_env/` | Overlay venv (`readlif` on the lab `cellannotator` env) |
| `lif/lif_converted/` | Conversion output |
| `lif/Lab_Development_LIF/` | Optional sandbox / logs |

Raw LIF files are opened **read-only**. Heavy conversion always runs through
**Slurm**, not on the login node.

## Files in `tools/lif_conversion/`

| File | Purpose |
|---|---|
| `lif_to_stacks.py` | `inventory`, `plan`, `convert`, `validate` |
| `channel_mapping.yaml` | LUT→marker map, packs, normalisation, selection, identity |
| `expected_inventory.json` | Header checks (pixel size, z step, plane count) |
| `lif_block_reader.py` | Minimal LIF reader (no readlif) for verification |
| `verify_conversion.py` | Exact plane rebuild vs TIFF on disk |
| `register_converted_stacks.py` | Bulk-register stacks via the REST API |
| `probe_formats.py`, `make_preview.py` | TIFF layout / PNG previews |
| `setup_env.sh`, `requirements-lif.txt` | Create/update `lif_env` |
| `tests/` | pytest with a synthetic LIF writer |

## Decisions in `channel_mapping.yaml`

- Channels match by **LUT colour** (order differs between files): DAPI = Blue,
  GFAP = Yellow, IBA1 = Green, MAP2 = Red.
- Two packs per element (`H×W×3` uint8): `astro` = R GFAP, G zeros, B DAPI;
  `microglia` = R IBA1, G zeros, B DAPI. MAP2 is recorded in provenance only.
- **Normalisation is per stack**, not per plane (1st / 99.8th percentiles from 8
  evenly spaced planes). Bounds are stored and reused on resume.
- Selected: merged mosaics and non-tiled FOVs. Skipped: tile scans (M > 1),
  listed exclusions, missing Blue/Yellow/Green LUTs.
- Donor / specimen / split start as placeholders (`UNASSIGNED_*`, split
  `train`) until `identity.per_element` is filled.
- `z_um` comes from the LIF header; planes sort ascending (negative steps flip
  and record `z_flipped`).

## TIFF layout

Detector workers use `openslide.OpenSlide`. Default output is `tiled_pyramid`
(uncompressed 256 px tiles + reduced IFDs). Strip TIFFs are optional for
memmap but are not OpenSlide-safe for detectors.

## Running (Slurm)

From a checkout that includes `tools/lif_conversion/` (repo or a deployed
`versions/NAME`), after the env exists:

```bash
# environment once (submit via lab submit_job.py — do not run on login)
bash tools/lif_conversion/setup_env.sh
# default ENV_DIR = .../Project_Annotation_Platform/lif/lif_env

PY=/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/lif/lif_env/bin/python
$PY tools/lif_conversion/lif_to_stacks.py inventory --lif <file.lif> [...] --out inventory.json
$PY tools/lif_conversion/lif_to_stacks.py plan      --lif <file.lif>
$PY tools/lif_conversion/lif_to_stacks.py convert   --lif <file.lif> [--elements NAME ...] \
    --out-root /ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/lif/lif_converted
$PLATFORM_PY tools/lif_conversion/lif_to_stacks.py validate --root .../lif/lif_converted/<lif>
$PY tools/lif_conversion/verify_conversion.py --stack-root .../lif/lif_converted/<lif>
```

`convert` is idempotent: complete stacks (`COMPLETE.json` with matching
converter version/layout) are skipped; interrupted stacks resume. It refuses to
run if free space is low or if the output root sits inside the raw-data tree.

## Output layout

```text
lif/lif_converted/<lif stem>/<element slug>/
    norm_params.json
    astro/      plane_0000.tif ... stack.json provenance.json COMPLETE.json
    microglia/  plane_0000.tif ... stack.json provenance.json COMPLETE.json
```

## Registering in the platform

The project `source_folder` must be the converted root, and that root must
appear in the instance’s `source.permitted_roots`. Use staging or a throwaway
instance first—not live—unless the pilot owner agrees.

```bash
ANNOTATOR_PASSWORD=... python tools/lif_conversion/register_converted_stacks.py \
    --base-url http://127.0.0.1:PORT --username admin \
    --stack-root /ems/.../lif/lif_converted [--dry-run] [--group-by lif_pack]
```

## Tests

```bash
ASTROSEG_SRC=astroseg/src python -m pytest tools/lif_conversion/tests
```

Needs `readlif`, `astroseg`, and optionally `openslide`.
