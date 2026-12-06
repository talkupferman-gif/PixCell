# Local development fixtures

Place small TIFF/SVS stand-ins in `platform/data/fixtures/` for development. The
default `configs/config.yaml` permits that directory as a source root.

On the cluster, set `source.permitted_roots` to your real SVS folder(s).
Do not copy giant slides into the application tree.
