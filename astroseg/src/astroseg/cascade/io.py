"""Explicit plane order, native reference coordinates and bounded RGB reads."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np

from ..volume_io import StackManifest, StackReader
from ..volume_io import atomic_json as atomic_json


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_stack(path, *, require_aligned=False):
    path = Path(path).resolve()
    data = read_json(path)
    if (
        data.get("format") != "astroseg-cascade-stack"
        or data.get("schema_version") != 1
    ):
        raise ValueError("Expected astroseg-cascade-stack schema_version 1")
    dims = data.get("dimensions_xy", [])
    if len(dims) != 2 or any(type(x) is not int or x <= 0 for x in dims):
        raise ValueError("dimensions_xy must contain positive native pixel dimensions")
    planes = data.get("planes", [])
    if not planes or len({p["plane_id"] for p in planes}) != len(planes):
        raise ValueError("Explicit ordered, unique plane IDs are required")
    if not data.get("order_confirmed"):
        raise ValueError(
            "Confirm plane order; directory enumeration is not a z coordinate"
        )
    if require_aligned and not data.get("alignment_reviewed"):
        raise ValueError("Review alignment before using neighboring planes")
    z = [p.get("z_um") for p in planes]
    if any(v is not None for v in z):
        if any(v is None or not math.isfinite(v) for v in z) or any(
            b <= a for a, b in zip(z, z[1:])
        ):
            raise ValueError(
                "Supply increasing finite z positions for every plane, or leave all unknown"
            )
    spacing = data.get("pixel_size_um")
    if spacing is not None and (
        len(spacing) != 2 or any(not math.isfinite(v) or v <= 0 for v in spacing)
    ):
        raise ValueError("pixel_size_um must be positive [x,y] or null")
    if data.get("depth_mode", "unverified") not in {
        "unverified",
        "projection",
        "optical_3d",
    }:
        raise ValueError("Invalid depth_mode")
    for p in planes:
        if p.get("path") is not None and not (path.parent / p["path"]).is_file():
            raise FileNotFoundError(path.parent / p["path"])
        offset = p.get("translation_xy", [0, 0])
        if len(offset) != 2 or not np.isfinite(offset).all():
            raise ValueError(
                "Only finite reference-to-source translations are supported"
            )
    return path, data


class Reader:
    def __init__(self, path, *, aligned=False):
        self.path, self.data = load_stack(path, require_aligned=aligned)
        # Reuse bounded native reads. Dummy internal spacings never escape into exports.
        internal = {
            **self.data,
            "pixel_size_um": self.data.get("pixel_size_um") or [1, 1],
        }
        self.reader = StackReader(StackManifest(self.path, internal), max_handles=3)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.reader.close()

    def read(self, plane, x, y, size, scale=1, background=255.0):
        if size < 1 or size > 4096 or size * size > self.reader.max_read_pixels:
            raise ValueError("Read size exceeds bounded region budget")
        if not 0 <= plane < len(self.data["planes"]):
            return np.full((size, size, 3), background, np.float32), np.zeros(
                (size, size), bool
            )
        rgb, valid = self.reader.read(plane, int(x), int(y), size, scale)
        rgb[~valid] = background
        return rgb, valid

    def triplet(self, center, window, size, *, background=255.0, depth=3):
        if depth < 1 or depth % 2 != 1:
            raise ValueError("Depth must be positive and odd")
        x, y = window["origin_xy"]
        bounds = window["source_xyxy"]
        yy, xx = np.mgrid[:size, :size]
        inside = (
            (xx + x >= bounds[0])
            & (xx + x < bounds[2])
            & (yy + y >= bounds[1])
            & (yy + y < bounds[3])
        )
        images, validity, indices, positions = [], [], [], []
        known_z = all(p.get("z_um") is not None for p in self.data["planes"])
        for zi in range(center - depth // 2, center + depth // 2 + 1):
            image, valid = self.read(zi, x, y, size, background=background)
            valid &= inside
            image[~valid] = background
            images.append(image)
            validity.append(valid)
            indices.append(zi if 0 <= zi < len(self.data["planes"]) else None)
            positions.append(
                (self.data["planes"][zi]["z_um"] - self.data["planes"][center]["z_um"])
                if known_z and 0 <= zi < len(self.data["planes"])
                else zi - center
            )
        return dict(
            image=np.stack(images),
            valid=np.stack(validity),
            plane_indices=indices,
            z_relative=np.array(positions, np.float32),
            z_known=known_z,
        )


def crop_windows(xyxy, size=512, overlap=64, margin=16):
    """Pad small boxes; subdivide large boxes without resizing or silent clipping.

    source_xyxy is the union crop rectangle before padding. origin_xy is the
    native coordinate of output pixel (0,0), including its constant buffer.
    """
    if (
        any(type(v) is not int for v in (size, overlap, margin))
        or size < 16
        or size > 4096
        or overlap < 0
        or overlap >= size
        or margin < 0
    ):
        raise ValueError("Invalid crop size/overlap/margin")
    if (
        len(xyxy) != 4
        or not np.isfinite(xyxy).all()
        or xyxy[2] <= xyxy[0]
        or xyxy[3] <= xyxy[1]
    ):
        raise ValueError("Expected finite positive half-open xyxy rectangle")
    x0, y0 = math.floor(xyxy[0]) - margin, math.floor(xyxy[1]) - margin
    x1, y1 = math.ceil(xyxy[2]) + margin, math.ceil(xyxy[3]) + margin

    def count(a, b):
        return 1 if b - a <= size else 1 + math.ceil((b - a - size) / (size - overlap))

    if count(x0, x1) * count(y0, y1) > 10000:
        raise ValueError("Box requires more than 10000 crops; review detector extent")

    def starts(a, b):
        if b - a <= size:
            return [a - (size - (b - a)) // 2]
        values = list(range(a, b - size + 1, size - overlap))
        if values[-1] != b - size:
            values.append(b - size)
        return values

    xs, ys = starts(x0, x1), starts(y0, y1)
    if len(xs) * len(ys) > 10000:
        raise ValueError("Box requires more than 10000 crops; review detector extent")
    return [
        dict(
            origin_xy=[x, y],
            source_xyxy=[x0, y0, x1, y1],
            size=size,
            crop_index=i,
            crop_count=len(xs) * len(ys),
        )
        for i, (y, x) in enumerate((y, x) for y in ys for x in xs)
    ]


def stack_fingerprint(path):
    path, data = load_stack(path)
    files = []
    for p in data["planes"]:
        if p.get("path"):
            source = (path.parent / p["path"]).resolve()
            st = source.stat()
            files.append([str(source), st.st_size, st.st_mtime_ns])
    return hashlib.sha256(
        json.dumps([data, files], sort_keys=True).encode()
    ).hexdigest()


def load_dataset(path):
    path = Path(path).resolve()
    data = read_json(path)
    if (
        data.get("format") != "astroseg-cascade-dataset"
        or data.get("schema_version") != 1
        or not data.get("stacks")
    ):
        raise ValueError("Invalid cascade dataset")
    donors, ids, result = {}, set(), []
    for entry in data["stacks"]:
        split, donor = entry["split"], entry.get("donor_id")
        if split not in {"train", "val", "test"} or not donor:
            raise ValueError("Explicit real donor and split required")
        if donor in donors and donors[donor] != split:
            raise ValueError("Donor leakage across splits")
        donors[donor] = split
        manifest, stack = load_stack(path.parent / entry["manifest"])
        if stack["stack_id"] in ids:
            raise ValueError("Duplicate stack in dataset")
        ids.add(stack["stack_id"])
        annpath = (path.parent / entry["annotations"]).resolve()
        ann = read_json(annpath)
        if ann.get("schema_version") != 1 or ann.get("stack_id") != stack["stack_id"]:
            raise ValueError("Annotation stack/schema mismatch")
        result.append(
            {
                **entry,
                "manifest": manifest,
                "annotations": annpath,
                "stack": stack,
                "labels": ann,
            }
        )
    return result
