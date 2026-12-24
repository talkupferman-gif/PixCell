# DATA handoff: LIF project intake

Date: 2026-12-20
Workstream: DATA
Branch: `data/lif-project-intake`
Base revision: `3bc3524`

## Outcome

PixCell can create a project from a read-only LIF file. Selected stacks are converted into the existing per-project storage folder, verified, and registered so they open in the current viewer. Original LIF files are not copied and are not used as the project source folder.

## Behavior

- `source.import_roots` lists read-only LIF locations. The SVS browser still uses only `source.permitted_roots`.
- `POST /api/projects/lif` creates a project whose `source_folder` is `working/projects/<project_id>/converted` (or `cell_sets/<project_id>/converted` without the six-folder layout).
- Conversion runs `lif_to_stacks.py`, validate, then `verify_conversion.py` before registration.
- SVS projects keep their original source folder. LIF import into an SVS project returns 409.
- If the app environment lacks `readlif`, set `source.lif_python`.

## Verification

Local synthetic LIF tests converted, registered, and served tiles. A local browser check created a LIF project, opened a converted stack, and loaded a viewer tile. Cluster Development was not synced.

## Open items

- GitHub #2 remains unanswered: remaining LIF conversion after the first staging sample.
- Staging proof of this new code needs explicit approval to sync `development/` and to add staging `import_roots`.
- Donor and specimen IDs remain placeholders.
