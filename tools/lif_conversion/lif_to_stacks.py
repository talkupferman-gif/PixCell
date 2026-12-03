#!/usr/bin/env python3
"""Inspect Leica .lif files and convert z-stacks to AstroSeg per-plane packed-RGB TIFF stacks.

Subcommands
-----------
inventory  List every image element (dims, pixel size, z step, channels + LUTs) as JSON and
           check the numbers against ``expected_inventory.json``.
plan       Show which elements would be converted and the expected disk usage.
convert    Convert selected elements: one uncompressed contiguous H x W x 3 uint8 TIFF per z
           plane, ``stack.json`` (astroseg ``StackManifest`` schema v1) and ``provenance.json``.
validate   Re-open converted stacks with ``astroseg.volume_io`` and check z order, shapes,
           pixel size against provenance and memory-mappability.

Safety
------
* LIF files are opened read-only and only the requested frames are read (no whole-file loads).
* The output root may never be inside the raw-data tree.
* Idempotent / resumable: complete stacks are skipped, partial stacks reuse the stored
  normalisation bounds and already-written planes.

Run through Slurm (``submit_job.py``) for anything but tiny inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

CONVERTER_VERSION = "0.2.0"
DEFAULT_CONFIG = Path(__file__).with_name("channel_mapping.yaml")
DEFAULT_EXPECTED = Path(__file__).with_name("expected_inventory.json")
RAW_TREE_MARKER = "/Imaging/"  # extra guard: never write under a path containing this raw-tree marker


# --------------------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------------------
def load_config(path: Path | str | None = None) -> dict:
    import yaml

    cfg = yaml.safe_load(Path(path or DEFAULT_CONFIG).read_text(encoding="utf-8"))
    if cfg.get("version") != 1:
        raise ValueError("Unsupported channel mapping config version")
    for pack, spec in cfg["packs"].items():
        for ch in ("R", "G", "B"):
            if ch not in spec:
                raise ValueError(f"pack {pack!r} must define R, G and B (null = zeros)")
            if spec[ch] is not None and spec[ch] not in cfg["markers"]:
                raise ValueError(f"pack {pack!r}.{ch} refers to unknown marker {spec[ch]!r}")
    return cfg


def markers_for_file(cfg: dict, lif_name: str) -> dict[str, str]:
    markers = dict(cfg["markers"])
    markers.update((cfg.get("files", {}).get(lif_name, {}) or {}).get("markers", {}))
    return markers


# --------------------------------------------------------------------------------------
# LIF inventory
# --------------------------------------------------------------------------------------
@dataclass
class ChannelInfo:
    index: int
    lut: str
    resolution_bits: int
    min: float
    max: float
    bytes_inc: int


@dataclass
class ElementInfo:
    index: int
    name: str
    path: str
    nx: int
    ny: int
    nz: int
    nt: int
    nm: int
    bit_depth: list[int]
    channels: list[ChannelInfo]
    pixel_size_um: list[float]  # [x, y] from the XML header: Length / (N - 1)
    pixel_size_readlif_um: list[float]  # cross-check from readlif scale (1 / px per um)
    z_step_um_signed: float | None  # XML Length / (N - 1) * 1e6; negative = stored top-down
    z_origin_um: float | None
    z_step_readlif_um: float | None
    objective: str | None = None
    magnification: str | None = None
    selected: bool = False
    skip_reason: str | None = None
    est_bytes_per_pack: int = 0

    def to_json(self) -> dict:
        d = dict(self.__dict__)
        d["channels"] = [c.__dict__ for c in self.channels]
        return d


def slugify(text: str) -> str:
    s = re.sub(r"[^0-9A-Za-z]+", "_", text).strip("_").lower()
    return s or "element"


def _float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _dim_um(dim_el, n: int) -> tuple[float | None, float | None]:
    """(step_um, origin_um) for one DimensionDescription (units are metres in LIF)."""
    if dim_el is None:
        return None, None
    length = _float(dim_el.attrib.get("Length"))
    origin = _float(dim_el.attrib.get("Origin"))
    unit = dim_el.attrib.get("Unit", "m")
    scale = {"m": 1e6, "mm": 1e3, "um": 1.0, "\u00b5m": 1.0}.get(unit)
    if length is None or scale is None or n < 2:
        return None, (origin * scale if origin is not None and scale else None)
    return length * scale / (n - 1), (origin * scale if origin is not None else None)


def read_inventory(lif_path: Path | str, cfg: dict | None = None) -> list[ElementInfo]:
    from readlif.reader import LifFile

    lif_path = Path(lif_path)
    lf = LifFile(str(lif_path))
    xml_images = [
        el
        for el in lf.xml_root.iter("Element")
        if el.find("./Data/Image/ImageDescription") is not None
    ]
    by_name: dict[str, list] = {}
    for el in xml_images:
        by_name.setdefault(el.attrib.get("Name", ""), []).append(el)

    elements: list[ElementInfo] = []
    for i, meta in enumerate(lf.image_list):
        name = meta["name"]
        dims = meta["dims"]
        # match XML element: same document order if names agree, else by unique name
        short = name.split("/")[-1]  # readlif returns "folder/image" for nested elements
        xml_el = xml_images[i] if i < len(xml_images) and xml_images[i].attrib.get("Name") == short else None
        if xml_el is None:
            cands = by_name.get(short, [])
            if len(cands) == 1:
                xml_el = cands[0]
        if xml_el is None:
            raise RuntimeError(f"{lif_path.name}: cannot match XML element for image {i} {name!r}")
        desc = xml_el.find("./Data/Image/ImageDescription")
        ch_els = desc.findall("./Channels/ChannelDescription")
        dim_els = {d.attrib.get("DimID"): d for d in desc.findall("./Dimensions/DimensionDescription")}
        channels = [
            ChannelInfo(
                index=k,
                lut=c.attrib.get("LUTName", ""),
                resolution_bits=int(c.attrib.get("Resolution", 0) or 0),
                min=_float(c.attrib.get("Min"), 0.0),
                max=_float(c.attrib.get("Max"), 0.0),
                bytes_inc=int(c.attrib.get("BytesInc", 0) or 0),
            )
            for k, c in enumerate(ch_els)
        ]
        if len(channels) != meta["channels"]:
            raise RuntimeError(f"{name}: channel count XML {len(channels)} != readlif {meta['channels']}")
        px_x, _ = _dim_um(dim_els.get("1"), dims.x)
        px_y, _ = _dim_um(dim_els.get("2"), dims.y)
        z_step, z_origin = _dim_um(dim_els.get("3"), dims.z)
        sc = meta.get("scale") or (None, None, None, None)
        rl_px = [1.0 / sc[0] if sc[0] else None, 1.0 / sc[1] if sc[1] else None]
        rl_z = (1.0 / sc[2]) if len(sc) > 2 and sc[2] else None
        settings = meta.get("settings", {}) or {}
        el = ElementInfo(
            index=i,
            name=name,
            path=meta.get("path", ""),
            nx=dims.x,
            ny=dims.y,
            nz=dims.z,
            nt=dims.t,
            nm=dims.m,
            bit_depth=list(meta["bit_depth"]),
            channels=channels,
            pixel_size_um=[px_x, px_y],
            pixel_size_readlif_um=rl_px,
            z_step_um_signed=z_step,
            z_origin_um=z_origin,
            z_step_readlif_um=rl_z,
            objective=(settings.get("ObjectiveName") or "").strip() or None,
            magnification=settings.get("Magnification"),
        )
        elements.append(el)
    if cfg is not None:
        apply_selection(elements, lif_path.name, cfg)
    return elements


def apply_selection(elements: list[ElementInfo], lif_name: str, cfg: dict) -> None:
    sel = cfg["selection"]
    markers = markers_for_file(cfg, lif_name)
    skip_files = {s.lower() for s in sel.get("skip_files", [])}
    include = sel.get("per_file_include", {}).get(lif_name) or []
    for el in elements:
        el.est_bytes_per_pack = el.nx * el.ny * 3 * el.nz
        luts = {c.lut.lower() for c in el.channels}
        el.skip_reason = None
        if lif_name.lower() in skip_files:
            el.skip_reason = "file in skip_files"
        elif include and el.name not in include:
            el.skip_reason = "not in per_file_include"
        elif any(s.lower() in el.name.lower() for s in sel.get("skip_elements", [])):
            el.skip_reason = "name in skip_elements"
        elif el.nm > sel.get("max_tiles", 1):
            el.skip_reason = f"tile scan (M={el.nm})"
        elif el.nt != 1:
            el.skip_reason = f"time series (T={el.nt})"
        elif el.nz < sel.get("min_z_planes", 2):
            el.skip_reason = f"only {el.nz} z plane(s)"
        elif any(markers[m].lower() not in luts for m in sel.get("require_markers", [])):
            el.skip_reason = f"missing marker LUT (have {sorted(luts)})"
        elif any(b != 8 for b in el.bit_depth) and any(b not in (8, 16) for b in el.bit_depth):
            el.skip_reason = f"unsupported bit depth {el.bit_depth}"
        elif len({c.lut.lower() for c in el.channels}) != len(el.channels):
            el.skip_reason = "duplicate LUT names (ambiguous channel mapping)"
        el.selected = el.skip_reason is None


def check_expected(lif_name: str, elements: list[ElementInfo], expected_path: Path | None) -> list[str]:
    """Compare inventory against the numbers read from the LIF headers (task section 2.2)."""
    problems: list[str] = []
    if not expected_path or not Path(expected_path).exists():
        return ["no expected_inventory.json found (skipped)"]
    exp = json.loads(Path(expected_path).read_text(encoding="utf-8")).get(lif_name)
    if exp is None:
        return [f"{lif_name}: no expectations recorded (skipped)"]
    tol_px, tol_z = exp.get("tol_pixel_um", 0.01), exp.get("tol_z_um", 0.02)
    for el in elements:
        tag = f"{lif_name}:{el.name}"
        px = el.pixel_size_um[0]
        if not any(abs(px - e) <= tol_px for e in exp["pixel_size_um"]):
            problems.append(f"{tag}: pixel size {px:.4f} not in expected {exp['pixel_size_um']}")
        if el.z_step_um_signed is not None and not any(
            abs(abs(el.z_step_um_signed) - e) <= tol_z for e in exp["abs_z_step_um"]
        ):
            problems.append(f"{tag}: |z step| {abs(el.z_step_um_signed):.4f} not in expected {exp['abs_z_step_um']}")
        lo, hi = exp["nz"]
        if not lo <= el.nz <= hi:
            problems.append(f"{tag}: nz {el.nz} outside expected [{lo},{hi}]")
        if el.bit_depth and set(el.bit_depth) != {8}:
            problems.append(f"{tag}: bit depth {el.bit_depth} != 8")
        if el.nt != 1:
            problems.append(f"{tag}: T={el.nt} != 1")
        if abs(px - el.pixel_size_readlif_um[0]) > 1e-3:
            problems.append(f"{tag}: XML vs readlif pixel size disagree ({px} vs {el.pixel_size_readlif_um[0]})")
    return problems


# --------------------------------------------------------------------------------------
# fingerprint, normalisation, TIFF writing
# --------------------------------------------------------------------------------------
def file_fingerprint(path: Path, edge: int = 1 << 20) -> dict:
    """Cheap fingerprint: size, mtime and sha256 of the first and last MiB (full hash of 10+ GB is too slow)."""
    st = path.stat()
    h = hashlib.sha256()
    with path.open("rb") as f:
        h.update(f.read(edge))
        if st.st_size > edge:
            f.seek(max(st.st_size - edge, edge))
            h.update(f.read(edge))
    return {
        "path": str(path),
        "size_bytes": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "partial_sha256_first_last_1MiB": h.hexdigest(),
    }


def to_unit_float(plane: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Normalise to [0, 1] with fixed bounds. Same rule as astroseg ``percentile_normalize_plane``
    (hi <= lo gives a black plane) but with stack-level bounds."""
    values = np.asarray(plane, dtype=np.float32)
    if hi <= lo:
        return np.zeros(values.shape, dtype=np.float32)
    return np.clip((values - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


def unit_to_uint8(rgb: np.ndarray) -> np.ndarray:
    # identical to astroseg.channels.engineered_to_uint8
    return np.clip(np.asarray(rgb) * 255.0, 0, 255).astype(np.uint8)


def pack_plane(planes: dict[str, np.ndarray | None], spec: dict, bounds: dict[str, tuple[float, float]], shape) -> np.ndarray:
    out = np.zeros((*shape, 3), dtype=np.uint8)
    for k, ch in enumerate(("R", "G", "B")):
        marker = spec[ch]
        if marker is None:
            continue
        lo, hi = bounds[marker]
        out[..., k] = unit_to_uint8(to_unit_float(planes[marker], lo, hi))
    return out


TIFF_LAYOUTS = ("tiled_pyramid", "tiled", "strip")
TILE = 256
MIN_LEVEL_SIDE = 512  # stop adding pyramid levels below this size


def write_plane_tiff(path: Path, rgb: np.ndarray, layout: str = "tiled_pyramid",
                     pixel_size_um: tuple[float, float] | None = None) -> None:
    """Write one packed RGB plane, uncompressed, atomically.

    Layouts (measured with tools/lif_conversion/probe_formats.py):
      tiled_pyramid  256 px tiles + reduced-resolution top-level IFDs. Opens in OpenSlide (generic-tiff),
                     which the detector/evaluation workers call directly; fast thumbnails/overview.
                     Not memory-mappable, so astroseg StackReader loads the plane (<= 64 MB planes only).
      tiled          single level, OpenSlide-readable; slow thumbnail on large planes.
      strip          single contiguous page; memory-mappable, but OpenSlide cannot open it.
    Physical resolution (pixels per cm) is stored so OpenSlide reports ``mpp`` = true pixel size.
    """
    import tifffile

    if layout not in TIFF_LAYOUTS:
        raise ValueError(f"unknown TIFF layout {layout!r}")
    tmp = path.with_name(path.name + ".tmp")
    res: dict = {}
    if pixel_size_um:
        res = {"resolution": (1e4 / pixel_size_um[0], 1e4 / pixel_size_um[1]), "resolutionunit": "CENTIMETER"}
    common = dict(photometric="rgb", compression=None, metadata=None)
    if layout == "strip":
        tifffile.imwrite(tmp, rgb, **common, **res)
    elif layout == "tiled":
        tifffile.imwrite(tmp, rgb, **common, tile=(TILE, TILE), **res)
    else:
        from PIL import Image

        with tifffile.TiffWriter(tmp) as tw:
            tw.write(rgb, **common, tile=(TILE, TILE), **res)
            level, scale = Image.fromarray(rgb), 1
            while max(level.size) // 2 >= MIN_LEVEL_SIDE:
                level = level.reduce(2)  # exact 2x2 box average
                scale *= 2
                lres = {}
                if pixel_size_um:
                    lres = {"resolution": (1e4 / (pixel_size_um[0] * scale), 1e4 / (pixel_size_um[1] * scale)),
                            "resolutionunit": "CENTIMETER"}
                tw.write(np.asarray(level), **common, tile=(TILE, TILE), subfiletype=1, **lres)
    os.replace(tmp, path)


def atomic_json(path: Path, value) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def plane_ok(path: Path, shape: tuple[int, int]) -> bool:
    import tifffile

    if not path.is_file():
        return False
    try:
        with tifffile.TiffFile(path) as tif:
            page = tif.pages[0]
            return tuple(page.shape) == (shape[0], shape[1], 3) and page.dtype == np.uint8 and page.compression == 1
    except Exception:
        return False


# --------------------------------------------------------------------------------------
# conversion
# --------------------------------------------------------------------------------------
def z_order(el: ElementInfo) -> tuple[list[int], list[float], bool, float]:
    """Return (source z indices sorted ascending in z, z_um per output plane, flipped, |step|)."""
    step = el.z_step_um_signed
    if step is None or step == 0 or not np.isfinite(step):
        raise ValueError(f"{el.name}: cannot determine z step from LIF header")
    idx = list(range(el.nz))
    z_abs = [(el.z_origin_um or 0.0) + k * step for k in idx]
    order = sorted(idx, key=lambda k: z_abs[k])
    flipped = order != idx
    z0 = z_abs[order[0]]
    z_um = [round(z_abs[k] - z0, 6) for k in order]
    if any(b <= a for a, b in zip(z_um, z_um[1:])):
        raise ValueError(f"{el.name}: z positions not strictly increasing after sort: {z_um[:5]}")
    return order, z_um, flipped, abs(step)


def sample_bounds(image, el: ElementInfo, lut_index: dict[str, int], needed: set[str], markers: dict, norm: dict):
    """Per-stack percentile bounds for every needed marker from evenly spaced planes."""
    n = min(norm["sample_planes"], el.nz)
    zs = sorted({int(round(v)) for v in np.linspace(0, el.nz - 1, n)})
    stride = max(1, int(norm["sample_stride"]))
    bounds: dict[str, tuple[float, float]] = {}
    meta: dict[str, dict] = {}
    for marker in sorted(needed):
        c = lut_index[markers[marker].lower()]
        samples = []
        for z in zs:
            frame = np.asarray(image.get_frame(z=z, t=0, c=c, m=0))
            samples.append(frame[::stride, ::stride].ravel())
        vals = np.concatenate(samples).astype(np.float32)
        if norm.get("ignore_zero_for_bounds"):
            nz = vals[vals > 0]
            vals = nz if nz.size else vals
        lo, hi = np.percentile(vals, (norm["low_percentile"], norm["high_percentile"]))
        bounds[marker] = (float(lo), float(hi))
        meta[marker] = {
            "lut": markers[marker],
            "channel_index": c,
            "low": float(lo),
            "high": float(hi),
            "degenerate": bool(hi <= lo),
            "n_samples": int(vals.size),
            "sample_z_indices": zs,
        }
    return bounds, meta


def identity_for(cfg: dict, lif_name: str, lif_stem: str, element_slug: str) -> dict:
    ident = cfg["identity"]
    per = (ident.get("per_element") or {}).get(f"{lif_name}/{element_slug}", {})
    donor = per.get("donor_id") or ident["donor_id_template"].format(lif_stem=lif_stem, element=element_slug)
    specimen = per.get("specimen_id") or ident["specimen_id_template"].format(lif_stem=lif_stem, element=element_slug)
    return {
        "donor_id": donor,
        "specimen_id": specimen,
        "split": per.get("split", ident.get("split", "train")),
        "placeholder": bool(ident.get("placeholder", True)) and not per,
    }


def build_manifest(*, stack_id, ident, el: ElementInfo, pack: str, spec: dict, z_um: list[float], flipped: bool,
                   markers: dict, lif_name: str) -> dict:
    planes = [{"plane_id": f"z{i:04d}", "path": f"plane_{i:04d}.tif", "z_um": z} for i, z in enumerate(z_um)]
    return {
        "schema_version": 1,
        "stack_id": stack_id,
        "donor_id": ident["donor_id"],
        "specimen_id": ident["specimen_id"],
        "split": ident["split"],
        "pixel_size_um": [float(el.pixel_size_um[0]), float(el.pixel_size_um[1])],
        "dimensions_xy": [int(el.nx), int(el.ny)],
        "planes": planes,
        "modality": "engineered",
        "depth_mode": "optical_3d",
        # extra, non-schema informational keys (ignored by StackManifest.load)
        "pack": pack,
        "channels": {ch: (f"{spec[ch]} ({markers[spec[ch]]} LUT)" if spec[ch] else "zeros") for ch in ("R", "G", "B")},
        "ids_are_placeholders": bool(ident["placeholder"]),
        "z_step_um": abs(el.z_step_um_signed),
        "z_flipped": bool(flipped),
        "source_lif": lif_name,
        "source_element": el.name,
    }


def stack_dirs(out_root: Path, lif_stem: str, el: ElementInfo, taken: set[str]) -> tuple[str, Path]:
    slug = slugify(el.name)
    if slug in taken:
        slug = f"{slug}_{el.index}"
    taken.add(slug)
    return slug, out_root / lif_stem / slug


def is_complete(pack_dir: Path, n_planes: int, shape, layout: str) -> bool:
    marker = pack_dir / "COMPLETE.json"
    if not marker.is_file() or not (pack_dir / "stack.json").is_file():
        return False
    try:
        info = json.loads(marker.read_text(encoding="utf-8"))
    except Exception:
        return False
    if (
        info.get("converter_version") != CONVERTER_VERSION
        or info.get("n_planes") != n_planes
        or info.get("tiff_layout") != layout
    ):
        return False
    return all(plane_ok(pack_dir / f"plane_{i:04d}.tif", shape) for i in range(n_planes))


def convert_element(lif_path: Path, el: ElementInfo, out_root: Path, cfg: dict, packs: list[str],
                    slug: str, fingerprint: dict, max_planes: int | None = None,
                    manifests_only: bool = False, log=print) -> dict:
    from readlif.reader import LifFile

    lif_name, lif_stem = lif_path.name, lif_path.stem
    markers = markers_for_file(cfg, lif_name)
    order, z_um, flipped, abs_step = z_order(el)
    if max_planes:
        order, z_um = order[:max_planes], z_um[:max_planes]
    n = len(order)
    shape = (el.ny, el.nx)
    base = out_root / lif_stem / slug
    lut_index = {c.lut.lower(): c.index for c in el.channels}
    needed = {m for p in packs for m in (cfg["packs"][p][c] for c in "RGB") if m}
    ident = identity_for(cfg, lif_name, lif_stem, slug)
    layout = cfg.get("output", {}).get("tiff", "tiled_pyramid")
    if layout not in TIFF_LAYOUTS:
        raise ValueError(f"output.tiff must be one of {TIFF_LAYOUTS}")
    result = {"element": el.name, "slug": slug, "packs": {}}

    todo = []
    for pack in packs:
        pdir = base / pack
        pdir.mkdir(parents=True, exist_ok=True)
        if not manifests_only and is_complete(pdir, n, shape, layout):
            log(f"  [{slug}/{pack}] complete, skipping")
            result["packs"][pack] = "skipped_complete"
            continue
        todo.append(pack)
    if not todo:
        return result

    t0 = time.time()
    image = None
    if not manifests_only:
        image = LifFile(str(lif_path)).get_image(el.index)
        if (image.dims.x, image.dims.y, image.dims.z) != (el.nx, el.ny, el.nz):
            raise RuntimeError("readlif image dims changed since inventory")

    # normalisation bounds: computed once and persisted so resumed runs stay consistent
    norm_file = base / "norm_params.json"
    if norm_file.is_file():
        stored = json.loads(norm_file.read_text(encoding="utf-8"))
        bounds = {k: tuple(v["bounds"]) for k, v in stored["markers"].items()}
        norm_meta = {k: v["meta"] for k, v in stored["markers"].items()}
        missing = needed - bounds.keys()
        if missing and manifests_only:
            raise RuntimeError(f"missing stored bounds for {sorted(missing)}")
    else:
        bounds, norm_meta, missing = {}, {}, needed
    if missing:
        b, m = sample_bounds(image, el, lut_index, set(missing), markers, cfg["normalization"])
        bounds.update(b)
        norm_meta.update(m)
        atomic_json(norm_file, {
            "scope": cfg["normalization"]["scope"],
            "config": cfg["normalization"],
            "markers": {k: {"bounds": list(bounds[k]), "meta": norm_meta[k]} for k in bounds},
        })
        log(f"  [{slug}] normalisation bounds: " + ", ".join(f"{k}=({v[0]:.1f},{v[1]:.1f})" for k, v in bounds.items()))
    degenerate = [k for k, v in norm_meta.items() if v.get("degenerate")]
    if degenerate:
        log(f"  WARNING [{slug}] degenerate percentile bounds for {degenerate}: those planes will be black")

    if not manifests_only:
        for out_i, src_z in enumerate(order):
            need_pack = [p for p in todo if not plane_ok(base / p / f"plane_{out_i:04d}.tif", shape)]
            if not need_pack:
                continue
            frames: dict[str, np.ndarray] = {}
            for marker in {m for p in need_pack for m in (cfg["packs"][p][c] for c in "RGB") if m}:
                frames[marker] = np.asarray(image.get_frame(z=src_z, t=0, c=lut_index[markers[marker].lower()], m=0))
                if frames[marker].shape != shape:
                    raise RuntimeError(f"unexpected frame shape {frames[marker].shape} != {shape}")
            for pack in need_pack:
                rgb = pack_plane(frames, cfg["packs"][pack], bounds, shape)
                write_plane_tiff(base / pack / f"plane_{out_i:04d}.tif", rgb, layout, tuple(el.pixel_size_um))
            if out_i % 10 == 0 or out_i == n - 1:
                log(f"  [{slug}] plane {out_i + 1}/{n} ({time.time() - t0:.0f}s)")

    for pack in todo:
        pdir = base / pack
        stack_id = f"{lif_stem}__{slug}__{pack}"
        manifest = build_manifest(stack_id=stack_id, ident=ident, el=el, pack=pack, spec=cfg["packs"][pack],
                                  z_um=z_um, flipped=flipped, markers=markers, lif_name=lif_name)
        provenance = {
            "converter": {"name": "lif_to_stacks.py", "version": CONVERTER_VERSION},
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": fingerprint,
            "element": {k: v for k, v in el.to_json().items() if k not in ("selected", "skip_reason")},
            "channels_original": [{"index": c.index, "lut": c.lut} for c in el.channels],
            "marker_to_lut": markers,
            "pack": {"name": pack, **cfg["packs"][pack]},
            "unused_channels": sorted(set(markers) - {m for c in "RGB" for m in [cfg["packs"][pack][c]] if m}),
            "normalization": {
                "scope": cfg["normalization"]["scope"],
                "low_percentile": cfg["normalization"]["low_percentile"],
                "high_percentile": cfg["normalization"]["high_percentile"],
                "bounds": {k: norm_meta[k] for k in norm_meta},
                "output_dtype": "uint8",
                "tiff_layout": layout,
                "note": "stack-level percentile bounds; identical for all planes of the stack",
            },
            "z": {
                "source_step_um_signed": el.z_step_um_signed,
                "source_origin_um": el.z_origin_um,
                "flipped": flipped,
                "source_z_index_per_output_plane": order,
                "z_um": z_um,
                "z_um_reference": "relative to lowest plane",
            },
            "pixel_size_um": manifest["pixel_size_um"],
            "ids_are_placeholders": ident["placeholder"],
            "max_planes_limit": max_planes,
        }
        atomic_json(pdir / "provenance.json", provenance)
        atomic_json(pdir / "stack.json", manifest)
        if not manifests_only:
            atomic_json(pdir / "COMPLETE.json", {
                "converter_version": CONVERTER_VERSION, "n_planes": n, "tiff_layout": layout,
                "seconds": round(time.time() - t0, 1),
                "bytes": sum(f.stat().st_size for f in pdir.glob("plane_*.tif")),
            })
        result["packs"][pack] = "converted" if not manifests_only else "manifest_rewritten"
    return result


# --------------------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------------------
def validate_stack(pack_dir: Path) -> list[str]:
    """Return a list of problems (empty = OK). Uses the astroseg loader when importable."""
    import tifffile

    problems: list[str] = []
    mpath = pack_dir / "stack.json"
    try:
        from astroseg.volume_io import StackManifest, StackReader
    except ImportError:
        StackManifest = StackReader = None
        problems.append("astroseg not importable: only basic checks done")
    manifest_data = json.loads(mpath.read_text(encoding="utf-8"))
    prov = json.loads((pack_dir / "provenance.json").read_text(encoding="utf-8"))
    z = np.asarray([p["z_um"] for p in manifest_data["planes"]], float)
    if (np.diff(z) <= 0).any():
        problems.append("z_um not strictly increasing")
    if manifest_data["pixel_size_um"] != prov["pixel_size_um"]:
        problems.append("manifest pixel size != provenance pixel size")
    w, h = manifest_data["dimensions_xy"]
    layout = prov.get("normalization", {}).get("tiff_layout", "strip")
    px = manifest_data["pixel_size_um"][0]
    try:
        import openslide
    except ImportError:
        openslide = None
    for k, p in enumerate(manifest_data["planes"]):
        f = pack_dir / p["path"]
        with tifffile.TiffFile(f) as tif:
            page = tif.pages[0]
            if tuple(page.shape) != (h, w, 3) or page.dtype != np.uint8 or page.compression != 1:
                problems.append(f"{p['path']}: shape/dtype/compression {page.shape}/{page.dtype}/{page.compression}")
            if layout == "strip" and k < 3:
                try:
                    tifffile.memmap(f)
                except Exception as exc:
                    problems.append(f"{p['path']}: not memory-mappable ({exc})")
            if layout != "strip" and not page.is_tiled:
                problems.append(f"{p['path']}: expected tiled layout")
        if layout != "strip" and openslide is not None and (k < 3 or k == len(manifest_data["planes"]) - 1):
            try:
                with openslide.OpenSlide(str(f)) as slide:
                    if tuple(slide.dimensions) != (w, h):
                        problems.append(f"{p['path']}: OpenSlide dims {slide.dimensions}")
                    mpp = float(slide.properties.get("openslide.mpp-x", "nan"))
                    if not abs(mpp - px) < 1e-3 * max(1.0, px):
                        problems.append(f"{p['path']}: OpenSlide mpp {mpp} != pixel size {px}")
                    if layout == "tiled_pyramid" and max(w, h) >= 2 * 512 and slide.level_count < 2:
                        problems.append(f"{p['path']}: expected pyramid levels")
            except Exception as exc:  # noqa: BLE001
                problems.append(f"{p['path']}: OpenSlide cannot open ({exc})")
    if StackManifest is not None:
        manifest = StackManifest.load(mpath)
        reader = StackReader(manifest)
        try:
            for index in sorted({0, len(manifest_data["planes"]) // 2, len(manifest_data["planes"]) - 1}):
                size = min(256, w, h)
                rgb, valid = reader.read(index, (w - size) // 2, (h - size) // 2, size)
                if rgb.shape != (size, size, 3) or not valid.all():
                    problems.append(f"StackReader.read plane {index}: bad shape/validity {rgb.shape}")
                elif rgb.max() > 255 or rgb.min() < 0:
                    problems.append(f"StackReader.read plane {index}: out-of-range values")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"StackReader.read failed: {exc}")
        finally:
            reader.close()
    return problems


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def refuse_raw_tree(out_root: Path) -> None:
    resolved = str(out_root.resolve())
    if RAW_TREE_MARKER in resolved + "/" or "/masha.adam/" in resolved:
        raise SystemExit(f"Refusing to write under the raw-data tree: {resolved}")


def cmd_inventory(args) -> int:
    cfg = load_config(args.config)
    inv: dict[str, list] = {}
    problems: list[str] = []
    for lif in args.lif:
        lif = Path(lif)
        els = read_inventory(lif, cfg)
        inv[lif.name] = [e.to_json() for e in els]
        p = check_expected(lif.name, els, args.expected)
        problems += p
        sel = [e for e in els if e.selected]
        print(f"{lif.name}: {len(els)} elements, {len(sel)} selected")
        for e in els:
            luts = ",".join(c.lut for c in e.channels)
            zs = f"{e.z_step_um_signed:+.3f}" if e.z_step_um_signed is not None else "n/a"
            print(f"  [{e.index:2d}] {'*' if e.selected else ' '} {e.name:<28} {e.nx}x{e.ny} z={e.nz} M={e.nm} "
                  f"px={e.pixel_size_um[0]:.4f} dz={zs} ch=[{luts}] "
                  f"{'' if e.selected else '(' + str(e.skip_reason) + ')'}")
    out = {"converter_version": CONVERTER_VERSION, "files": inv, "expectation_problems": problems}
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        atomic_json(Path(args.out), out)
        print(f"wrote {args.out}")
    print("EXPECTATION CHECK:", "OK" if not [p for p in problems if "skipped" not in p] else "")
    for p in problems:
        print("  -", p)
    return 0


def select_elements(lif: Path, cfg: dict, wanted: list[str] | None) -> list[ElementInfo]:
    els = read_inventory(lif, cfg)
    if wanted:
        by = {e.name: e for e in els}
        unknown = [w for w in wanted if w not in by]
        if unknown:
            raise SystemExit(f"Unknown element(s) {unknown} in {lif.name}; have {list(by)}")
        chosen = [by[w] for w in wanted]
        bad = [e.name for e in chosen if not e.selected and e.skip_reason not in ("not in per_file_include",)]
        if bad and not os.environ.get("LIF_FORCE_SELECT"):
            raise SystemExit(f"Requested element(s) fail the selection rules: "
                             f"{[(e.name, e.skip_reason) for e in chosen if e.name in bad]} "
                             f"(set LIF_FORCE_SELECT=1 to override)")
        return chosen
    return [e for e in els if e.selected]


def cmd_plan(args) -> int:
    cfg = load_config(args.config)
    packs = args.packs or list(cfg["packs"])
    total = 0
    for lif in map(Path, args.lif):
        for e in select_elements(lif, cfg, args.elements):
            b = e.est_bytes_per_pack * len(packs)
            total += b
            print(f"{lif.name}:{e.name}  {e.nx}x{e.ny}x{e.nz} planes x 3 ch x {len(packs)} packs = {fmt_bytes(b)}")
    print(f"TOTAL expected disk usage: {fmt_bytes(total)}")
    return 0


def cmd_convert(args) -> int:
    cfg = load_config(args.config)
    out_root = Path(args.out_root)
    refuse_raw_tree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    os.umask(0o007)
    packs = args.packs or list(cfg["packs"])
    unknown = [p for p in packs if p not in cfg["packs"]]
    if unknown:
        raise SystemExit(f"unknown packs {unknown}")
    jobs: list[tuple[Path, ElementInfo]] = []
    for lif in map(Path, args.lif):
        for e in select_elements(lif, cfg, args.elements):
            jobs.append((lif, e))
    total = sum(e.est_bytes_per_pack * len(packs) for _, e in jobs)
    free = shutil.disk_usage(out_root).free
    print(f"Selected {len(jobs)} element(s); expected disk usage {fmt_bytes(total)}; free {fmt_bytes(free)}")
    for lif, e in jobs:
        print(f"  {lif.name}:{e.name} {e.nx}x{e.ny}x{e.nz} -> {fmt_bytes(e.est_bytes_per_pack * len(packs))}")
    if total * 1.1 > free and not args.force:
        raise SystemExit("Not enough free disk space (use --force to override)")
    if args.dry_run:
        print("dry-run: nothing written")
        return 0
    results = []
    taken_by_lif: dict[str, set[str]] = {}
    for lif, e in jobs:
        taken = taken_by_lif.setdefault(lif.name, set())
        slug, _ = stack_dirs(out_root, lif.stem, e, taken)
        print(f"== {lif.name}: {e.name} -> {slug}")
        fp = file_fingerprint(lif)
        results.append(convert_element(lif, e, out_root, cfg, packs, slug, fp, args.max_planes,
                                       args.manifests_only))
    atomic_json(out_root / "convert_report.json", {
        "converter_version": CONVERTER_VERSION,
        "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "results": results})
    return 0


def cmd_validate(args) -> int:
    bad = 0
    stacks = sorted(Path(args.root).rglob("stack.json"))
    if not stacks:
        print("no stack.json found")
        return 1
    for s in stacks:
        probs = [p for p in validate_stack(s.parent) if not p.startswith("astroseg not importable") or args.strict]
        status = "OK" if not probs else "FAIL"
        bad += bool(probs)
        print(f"{status} {s.parent}")
        for p in probs:
            print("   -", p)
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--lif", nargs="+", required=True)
        p.add_argument("--elements", nargs="*", help="explicit element names (default: selection rules)")
        p.add_argument("--packs", nargs="*", help="subset of packs (default: all in config)")

    p = sub.add_parser("inventory")
    p.add_argument("--lif", nargs="+", required=True)
    p.add_argument("--out")
    p.add_argument("--expected", default=str(DEFAULT_EXPECTED))
    p.set_defaults(fn=cmd_inventory)
    p = sub.add_parser("plan")
    common(p)
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("convert")
    common(p)
    p.add_argument("--out-root", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--max-planes", type=int)
    p.add_argument("--manifests-only", action="store_true", help="rewrite stack.json/provenance.json only")
    p.set_defaults(fn=cmd_convert)
    p = sub.add_parser("validate")
    p.add_argument("--root", required=True)
    p.add_argument("--strict", action="store_true")
    p.set_defaults(fn=cmd_validate)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
