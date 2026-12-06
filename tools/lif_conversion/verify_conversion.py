#!/usr/bin/env python3
"""Verify converted stacks against the raw LIF with an independent reader (lif_block_reader.py).

For each stack dir: pick first/middle/last planes, read the raw channels straight from the LIF memory
block (no readlif), rebuild the packed RGB with the stored normalisation bounds and require exact equality
with the TIFF on disk. Also compares the minimal reader to readlif for the same raw plane.
Usage: verify_conversion.py --stack-root <lif/lif_converted> [--planes 3]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import tifffile

sys.path.insert(0, str(Path(__file__).parent))
from lif_block_reader import MinimalLif  # noqa: E402
from lif_to_stacks import pack_plane  # noqa: E402


def verify_pack(pack_dir: Path, cache: dict, n_planes: int, cfg_packs: dict | None = None) -> list[str]:
    prov = json.loads((pack_dir / "provenance.json").read_text(encoding="utf-8"))
    problems = []
    lif_path = Path(prov["source"]["path"])
    lif = cache.setdefault(str(lif_path), MinimalLif(lif_path))
    idx = prov["element"]["index"]
    lay = lif.element_layout(idx)
    if lay["name"] != prov["element"]["name"]:
        return [f"element name mismatch {lay['name']} vs {prov['element']['name']}"]
    lut_to_c = {l.lower(): i for i, l in enumerate(lay["channel_lut"])}
    markers = prov["marker_to_lut"]
    spec = {k: prov["pack"][k] for k in "RGB"}
    bounds = {m: (v["low"], v["high"]) for m, v in prov["normalization"]["bounds"].items()}
    src_order = prov["z"]["source_z_index_per_output_plane"]
    n = len(src_order)
    picks = sorted({0, n // 2, n - 1} | set(np.linspace(0, n - 1, n_planes).astype(int).tolist()))
    for out_i in picks:
        frames = {}
        for ch in "RGB":
            m = spec[ch]
            if m and m not in frames:
                frames[m] = lif.read_plane(idx, src_order[out_i], lut_to_c[markers[m].lower()])
        expected = pack_plane(frames, spec, bounds, (lay["ny"], lay["nx"]))
        got = tifffile.imread(pack_dir / f"plane_{out_i:04d}.tif")
        if got.shape != expected.shape or not np.array_equal(got, expected):
            diff = int((got != expected).sum()) if got.shape == expected.shape else -1
            problems.append(f"plane {out_i}: mismatch ({diff} differing values)")
    # minimal reader vs readlif on one plane
    try:
        from readlif.reader import LifFile
        image = LifFile(str(lif_path)).get_image(idx)
        c0 = lut_to_c[markers[next(m for m in spec.values() if m)].lower()]
        z0 = src_order[n // 2]
        a = np.asarray(image.get_frame(z=z0, t=0, c=c0, m=0))
        b = lif.read_plane(idx, z0, c0)
        if not np.array_equal(a, b):
            problems.append("minimal reader and readlif disagree on raw plane")
    except ImportError:
        pass
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack-root", required=True)
    ap.add_argument("--planes", type=int, default=3)
    args = ap.parse_args()
    cache: dict = {}
    bad = 0
    for prov in sorted(Path(args.stack_root).rglob("provenance.json")):
        probs = verify_pack(prov.parent, cache, args.planes)
        print(("OK   " if not probs else "FAIL ") + str(prov.parent))
        for p in probs:
            print("   -", p)
        bad += bool(probs)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
