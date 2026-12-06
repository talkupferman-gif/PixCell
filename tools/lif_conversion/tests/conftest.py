from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
# astroseg lives in the dev copy: lif/Lab_Development_LIF/astroseg/src (override with ASTROSEG_SRC)
for cand in (os.environ.get("ASTROSEG_SRC"), str(HERE.parents[2] / "astroseg" / "src")):
    if cand and Path(cand).is_dir():
        sys.path.insert(0, cand)
        break
