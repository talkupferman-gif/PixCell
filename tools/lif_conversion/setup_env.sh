#!/usr/bin/env bash
# Create the LIF-conversion overlay venv. Does NOT modify the live venv or cellannotator env.
# Run via Slurm (submit_job.py), not on the login node.
set -euo pipefail
umask 007
BASE_PY=/ems/elsc-labs/habib-n/tal.kupferman/.conda/envs/cellannotator/bin/python
ENV_DIR=${LIF_ENV_DIR:-/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/lif/lif_env}
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -x "$ENV_DIR/bin/python" ]; then
  "$BASE_PY" -m venv --system-site-packages "$ENV_DIR"
fi
"$ENV_DIR/bin/python" -m pip install --upgrade -r "$HERE/requirements-lif.txt"
"$ENV_DIR/bin/python" - <<'PY'
import sys, numpy, tifffile, readlif
print("python", sys.version.split()[0], "numpy", numpy.__version__, "tifffile", tifffile.__version__,
      "readlif", getattr(readlif, "__version__", "?"))
PY
"$ENV_DIR/bin/python" -m pip freeze --local > "$ENV_DIR/freeze.txt" || true
