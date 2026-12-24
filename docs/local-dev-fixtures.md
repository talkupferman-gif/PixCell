# Local development fixtures

Place small TIFF/SVS stand-ins in `platform/data/fixtures/` for development. The
default `configs/config.yaml` permits that directory as a source root.

On the cluster, set `source.permitted_roots` to your real SVS folder(s).
Do not copy giant slides into the application tree.

For LIF files, set `source.import_roots` to the read-only folder that holds those files.
The app converts selected stacks into the project folder and does not copy the original LIF.
