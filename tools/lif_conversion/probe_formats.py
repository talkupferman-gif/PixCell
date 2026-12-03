#!/usr/bin/env python3
"""Measure how TIFF layouts behave with OpenSlide, tifffile.memmap and the platform SlideService.

Variants (all uncompressed uint8 RGB):
  strip      single page, contiguous strips (current converter output)
  tiled      single page, 256x256 tiles
  pyramid    tiled, plus reduced-resolution pages as top-level IFDs (what OpenSlide reads as levels)
Each (variant, size) runs in a fresh subprocess so peak RSS is meaningful.
Usage: probe_formats.py --work-dir <dir> [--source-plane <tif>] [--sizes 1024x1024 6616x2984]
"""
from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

PX_UM = 0.5682


def make_image(source: Path | None, w: int, h: int) -> np.ndarray:
    import tifffile

    rng = np.random.default_rng(0)
    base = tifffile.imread(source) if source else rng.integers(0, 255, (1024, 1024, 3), dtype=np.uint8)
    reps = (int(np.ceil(h / base.shape[0])), int(np.ceil(w / base.shape[1])), 1)
    return np.ascontiguousarray(np.tile(base, reps)[:h, :w])


def write_variant(path: Path, rgb: np.ndarray, variant: str, px_um: float = PX_UM) -> None:
    import tifffile
    from PIL import Image

    res = dict(resolution=(1e4 / px_um, 1e4 / px_um), resolutionunit="CENTIMETER")
    if variant == "strip":
        tifffile.imwrite(path, rgb, photometric="rgb", compression=None, metadata=None, **res)
    elif variant == "tiled":
        tifffile.imwrite(path, rgb, photometric="rgb", compression=None, metadata=None, tile=(256, 256), **res)
    elif variant == "pyramid":
        with tifffile.TiffWriter(path) as tw:
            tw.write(rgb, photometric="rgb", compression=None, metadata=None, tile=(256, 256), **res)
            level, scale = rgb, 1
            while max(level.shape[:2]) > 1024:
                scale *= 2
                img = Image.fromarray(rgb).resize((max(1, rgb.shape[1] // scale), max(1, rgb.shape[0] // scale)),
                                                  Image.Resampling.BOX)
                level = np.asarray(img)
                tw.write(level, photometric="rgb", compression=None, metadata=None, tile=(256, 256),
                         subfiletype=1, resolution=(1e4 / (px_um * scale),) * 2, resolutionunit="CENTIMETER")
    else:
        raise ValueError(variant)


def worker(path: str) -> dict:
    out: dict = {}
    p = Path(path)
    import tifffile
    try:
        import openslide
        t = time.time()
        s = openslide.OpenSlide(path)
        out["openslide"] = {"ok": True, "levels": s.level_count, "dims": list(s.dimensions),
                            "mpp_x": s.properties.get("openslide.mpp-x"), "open_s": round(time.time() - t, 4)}
        t = time.time()
        w, h = s.dimensions
        s.read_region((w // 2, h // 2), 0, (256, 256))
        out["openslide"]["read_tile_s"] = round(time.time() - t, 4)
        s.close()
    except Exception as exc:  # noqa: BLE001
        out["openslide"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:100]}"}
    try:
        m = tifffile.memmap(path)
        out["memmap"] = {"ok": True, "shape": list(m.shape)}
        del m
    except Exception as exc:  # noqa: BLE001
        out["memmap"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:80]}"}
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    from annotator_platform import config as cfgmod
    from annotator_platform.services.slides import SlideService

    tmp = p.parent / "_probe_storage"
    tmp.mkdir(exist_ok=True)
    cfgmod.set_settings_override(cfgmod.Settings(
        source=cfgmod.SourceCfg(permitted_roots=[str(p.parent)]),
        storage=cfgmod.StorageCfg(root=str(tmp)),
        database=cfgmod.DatabaseCfg(url=f"sqlite:///{tmp / 'x.db'}"),
        auth=cfgmod.AuthCfg(bootstrap_admin_password="x"),
        app=cfgmod.AppCfg(secret_key="x" * 40)))
    svc = SlideService()
    sl: dict = {}
    try:
        t = time.time(); info = svc.info(p); sl["info_s"] = round(time.time() - t, 3)
        sl.update(vendor=info.vendor, levels=info.levels, mpp_x=info.mpp_x, dims=[info.width, info.height])
        t = time.time(); svc.read_tile(p, 0, info.width // 2, info.height // 2, 256, 256); sl["tile_first_s"] = round(time.time() - t, 3)
        t = time.time(); svc.read_tile(p, 0, 10, 10, 512, 512, "png"); sl["tile_second_s"] = round(time.time() - t, 3)
        t = time.time(); svc.thumbnail(p); sl["thumb_s"] = round(time.time() - t, 3)
        t = time.time(); svc.overview_region(p, info, (0, 0, info.width, info.height), (512, 512)); sl["overview_s"] = round(time.time() - t, 3)
        sl["ok"] = True
    except Exception as exc:  # noqa: BLE001
        sl.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:100]}")
    out["slide_service"] = sl
    out["rss_mb_before_service"] = round(rss0, 1)
    out["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir")
    ap.add_argument("--source-plane")
    ap.add_argument("--sizes", nargs="*", default=["1024x1024", "6616x2984"])
    ap.add_argument("--worker")
    args = ap.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker)))
        return 0
    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    results = {}
    for size in args.sizes:
        w, h = map(int, size.split("x"))
        rgb = make_image(Path(args.source_plane) if args.source_plane else None, w, h)
        for variant in ("strip", "tiled", "pyramid"):
            f = work / f"probe_{variant}_{size}.tif"
            t = time.time(); write_variant(f, rgb, variant); wt = round(time.time() - t, 2)
            r = subprocess.run([sys.executable, __file__, "--worker", str(f)], capture_output=True, text=True)
            try:
                res = json.loads(r.stdout.strip().splitlines()[-1])
            except Exception:  # noqa: BLE001
                res = {"worker_error": (r.stderr or r.stdout)[-400:]}
            res["file_mb"] = round(f.stat().st_size / 2**20, 1)
            res["write_s"] = wt
            results[f"{variant}@{size}"] = res
            print(f"--- {variant}@{size}\n" + json.dumps(res, indent=1), flush=True)
            f.unlink()
    (work / "probe_results.json").write_text(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
