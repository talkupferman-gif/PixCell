#!/usr/bin/env python3
"""Write PNG previews (middle plane + max projection, downscaled) of converted stacks for visual QA."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import tifffile
from PIL import Image


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack-dir", required=True, nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-side", type=int, default=900)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for d in map(Path, args.pack_dir):
        m = json.loads((d / "stack.json").read_text(encoding="utf-8"))
        n = len(m["planes"])
        mid = tifffile.imread(d / m["planes"][n // 2]["path"])
        mx = np.zeros_like(mid)
        for p in m["planes"][:: max(1, n // 12)]:
            mx = np.maximum(mx, tifffile.imread(d / p["path"]))
        both = np.concatenate([mid, mx], axis=1)
        img = Image.fromarray(both)
        s = args.max_side / max(img.size)
        if s < 1:
            img = img.resize((int(img.width * s), int(img.height * s)), Image.Resampling.BILINEAR)
        img.save(out / f"{m['stack_id']}.png")
        print("wrote", out / f"{m['stack_id']}.png")


if __name__ == "__main__":
    main()
