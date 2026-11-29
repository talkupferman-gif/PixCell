"""Versioned focal-stack manifests and overlap-preserving sparse annotations.

Coordinates: arrays are Z,Y,X; physical spacing is X,Y; translations map
reference pixel centers to source pixel centers: source = reference + offset.
Pyramid levels are resolutions, never z planes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from collections import OrderedDict
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi


def zarr_module():
    try:
        import zarr
    except ImportError as exc:
        raise RuntimeError("Install astroseg[volume] for volume operations") from exc
    if int(zarr.__version__.split(".")[0]) != 2:
        raise RuntimeError("Volume storage requires zarr>=2.18,<3")
    return zarr


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")
    temp.replace(path)


def file_digest(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class StackManifest:
    path: Path
    data: dict

    @classmethod
    def load(cls, path: str | Path) -> "StackManifest":
        path = Path(path).resolve()
        data = json.loads(path.read_text(encoding="utf-8"))
        required = {
            "schema_version",
            "stack_id",
            "donor_id",
            "specimen_id",
            "split",
            "pixel_size_um",
            "dimensions_xy",
            "planes",
            "modality",
            "depth_mode",
        }
        if required - data.keys():
            raise ValueError(
                f"Missing stack metadata: {sorted(required - data.keys())}"
            )
        if data["schema_version"] != 1 or data["split"] not in {"train", "val", "test"}:
            raise ValueError("Unsupported schema_version or split")
        if any(
            not isinstance(data[key], str) or not data[key]
            for key in ("stack_id", "donor_id", "specimen_id")
        ):
            raise ValueError("Stack, donor and specimen IDs must be nonempty strings")
        if data["modality"] not in {"brightfield", "engineered"}:
            raise ValueError(
                "modality must be brightfield or engineered; explicitly pack fluorescence channels"
            )
        if data["depth_mode"] not in {"unverified", "optical_3d", "projection"}:
            raise ValueError("depth_mode must be unverified, optical_3d, or projection")
        spacing = np.asarray(data["pixel_size_um"], float)
        dims = data["dimensions_xy"]
        if (
            spacing.shape != (2,)
            or not np.isfinite(spacing).all()
            or (spacing <= 0).any()
        ):
            raise ValueError("pixel_size_um must be positive finite [x,y]")
        if len(dims) != 2 or any(not isinstance(v, int) or v <= 0 for v in dims):
            raise ValueError("dimensions_xy must be positive integers")
        planes = data["planes"]
        if not planes or len({p["plane_id"] for p in planes}) != len(planes):
            raise ValueError("Planes need unique plane_id values")
        z = np.asarray([p["z_um"] for p in planes], float)
        if not np.isfinite(z).all() or (np.diff(z) <= 0).any():
            raise ValueError(
                "Planes must have finite, strictly increasing z_um; ordering is never inferred from filenames"
            )
        for plane in planes:
            if "path" not in plane:
                raise ValueError(
                    "Each plane needs path (null explicitly marks a missing plane)"
                )
            offset = np.asarray(plane.get("translation_xy", [0, 0]), float)
            if offset.shape != (2,) or not np.isfinite(offset).all():
                raise ValueError("translation_xy must be finite [dx,dy]")
            if "warp" in plane:
                raise ValueError(
                    "Nontranslation warps require a separately reviewed implementation"
                )
        if not any(plane["path"] is not None for plane in planes):
            raise ValueError("Stack has no available planes")
        if data["depth_mode"] == "optical_3d" and len(planes) < 2:
            raise ValueError("optical_3d requires multiple focal planes")
        manifest = cls(path, data)
        for plane in planes:
            if (
                plane["path"] is not None
                and not manifest.resolve(plane["path"]).is_file()
            ):
                raise FileNotFoundError(manifest.resolve(plane["path"]))
        return manifest

    def resolve(self, path: str) -> Path:
        return (self.path.parent / path).resolve()

    @property
    def shape(self) -> tuple[int, int, int]:
        w, h = self.data["dimensions_xy"]
        return len(self.data["planes"]), h, w

    @property
    def z(self) -> np.ndarray:
        return np.asarray([p["z_um"] for p in self.data["planes"]], np.float32)

    def fingerprint(self) -> str:
        # File metadata avoids rereading multi-GB slides on each restart.
        sources = []
        for plane in self.data["planes"]:
            if plane["path"] is not None:
                path = self.resolve(plane["path"])
                stat = path.stat()
                sources.append((str(path), stat.st_size, stat.st_mtime_ns))
        auxiliary = {}
        if self.data.get("stain_matrix"):
            auxiliary["stain_matrix"] = file_digest(
                self.resolve(self.data["stain_matrix"])
            )
        if self.data.get("annotations"):
            annotation = self.resolve(self.data["annotations"])
            if annotation.exists():
                digest = hashlib.sha256()
                for path in sorted(annotation.rglob("*")):
                    if path.is_file():
                        stat = path.stat()
                        digest.update(
                            str(
                                (
                                    str(path.relative_to(annotation)),
                                    stat.st_size,
                                    stat.st_mtime_ns,
                                )
                            ).encode()
                        )
                auxiliary["annotations"] = digest.hexdigest()
        payload = {"manifest": self.data, "sources": sources, "auxiliary": auxiliary}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def load_dataset(path: str | Path) -> list[StackManifest]:
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not data.get("stacks"):
        raise ValueError("Dataset requires schema_version=1 and nonempty stacks list")
    stacks = [StackManifest.load(path.parent / item) for item in data["stacks"]]
    if len({s.data["stack_id"] for s in stacks}) != len(stacks):
        raise ValueError("Duplicate stack IDs")
    splits: dict[str, set] = {}
    for stack in stacks:
        splits.setdefault(stack.data["donor_id"], set()).add(stack.data["split"])
    if any(len(value) != 1 for value in splits.values()):
        raise ValueError("Donor leakage across dataset splits")
    return stacks


class StackReader:
    """Bounded level-0 reads, translated in native coordinates; handles close explicitly."""

    def __init__(
        self, manifest: StackManifest, max_handles: int = 8, max_read_pixels=16_000_000
    ):
        self.manifest = manifest
        self.handles = OrderedDict()
        self.max_handles = max(1, int(max_handles))
        self.max_read_pixels = max_read_pixels

    def _handle(self, index):
        if index in self.handles:
            self.handles.move_to_end(index)
        if index not in self.handles:
            if len(self.handles) >= self.max_handles:
                _, old = self.handles.popitem(last=False)
                self._close_handle(old)
            path = self.manifest.resolve(self.manifest.data["planes"][index]["path"])
            if path.suffix.lower() == ".svs":
                try:
                    import openslide
                except ImportError as exc:
                    raise RuntimeError(
                        "Install OpenSlide native library and astroseg[volume]"
                    ) from exc
                handle = openslide.OpenSlide(str(path))
                if tuple(handle.dimensions) != tuple(
                    self.manifest.data["dimensions_xy"]
                ):
                    handle.close()
                    raise ValueError(f"Slide dimensions disagree with manifest: {path}")
            elif path.suffix.lower() in {".tif", ".tiff", ".npy"}:
                if path.suffix.lower() == ".npy":
                    handle = np.load(path, mmap_mode="r", allow_pickle=False)
                else:
                    import tifffile

                    try:
                        handle = tifffile.memmap(path)
                    except ValueError:
                        with tifffile.TiffFile(path) as tif:
                            if (
                                np.prod(tif.series[0].shape)
                                * tif.series[0].dtype.itemsize
                                > 64 * 1024**2
                            ):
                                raise ValueError(
                                    "Large compressed TIFF must be exported as tiled SVS or memory-mappable TIFF"
                                )
                            handle = tif.asarray()
                if (
                    handle.ndim != 3
                    or handle.shape[2] != 3
                    or handle.shape[:2] != self.manifest.shape[1:]
                ):
                    raise ValueError(
                        "Fixture planes must be H,Y RGB arrays matching dimensions_xy"
                    )
            else:
                raise ValueError(f"Unsupported plane type {path.suffix}")
            self.handles[index] = handle
        return self.handles[index]

    def read(
        self, index: int, x: int, y: int, size: int, scale: int = 1
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return float32 native RGB and pixel validity, both bounded by requested size.

        scale reads a lower-resolution context over size*scale native pixels.
        """
        if size <= 0 or scale < 1:
            raise ValueError("size and scale must be positive")
        plane = self.manifest.data["planes"][index]
        if plane["path"] is None:
            return np.zeros((size, size, 3), np.float32), np.zeros((size, size), bool)
        handle = self._handle(index)
        dx, dy = plane.get("translation_xy", [0, 0])
        sx, sy = float(x + dx), float(y + dy)
        if hasattr(handle, "read_region"):
            level = handle.get_best_level_for_downsample(scale)
            down = float(handle.level_downsamples[level])
            left, top = int(np.floor(sx)), int(np.floor(sy))
            extent = int(np.ceil(size * scale / down)) + 2
            if extent**2 > self.max_read_pixels:
                raise ValueError(
                    "Requested source region exceeds the reader pixel budget"
                )
            region = np.asarray(
                handle.read_region((left, top), level, (extent, extent))
            )
            yy, xx = np.meshgrid(
                (sy - top + np.arange(size) * scale) / down,
                (sx - left + np.arange(size) * scale) / down,
                indexing="ij",
            )
            rgb = np.stack(
                [
                    ndi.map_coordinates(
                        region[..., c].astype(np.float32),
                        [yy, xx],
                        order=1,
                        mode="constant",
                    )
                    for c in range(3)
                ],
                -1,
            )
            alpha = (
                ndi.map_coordinates(
                    region[..., 3].astype(float), [yy, xx], order=0, mode="constant"
                )
                > 0
            )
        else:
            width, height = self.manifest.data["dimensions_xy"]
            left, top = max(0, int(np.floor(sx))), max(0, int(np.floor(sy)))
            right, bottom = (
                min(width, int(np.ceil(sx + size * scale)) + 1),
                min(height, int(np.ceil(sy + size * scale)) + 1),
            )
            rgb = np.zeros((size, size, 3), np.float32)
            if right > left and bottom > top:
                region = np.asarray(handle[top:bottom:scale, left:right:scale]).astype(
                    np.float32
                )
                yy, xx = np.meshgrid(
                    (sy - top) / scale + np.arange(size),
                    (sx - left) / scale + np.arange(size),
                    indexing="ij",
                )
                rgb = np.stack(
                    [
                        ndi.map_coordinates(
                            region[..., c], [yy, xx], order=1, mode="nearest"
                        )
                        for c in range(3)
                    ],
                    -1,
                )
            alpha = np.ones((size, size), bool)
        width, height = self.manifest.data["dimensions_xy"]
        valid = (sy + np.arange(size)[:, None] * scale >= 0) & (
            sy + np.arange(size)[:, None] * scale < height
        )
        valid = (
            valid
            & (sx + np.arange(size)[None, :] * scale >= 0)
            & (sx + np.arange(size)[None, :] * scale < width)
            & alpha
        )
        rgb[~valid] = 0
        return rgb, valid

    @staticmethod
    def _close_handle(handle):
        if hasattr(handle, "close"):
            handle.close()
        elif getattr(handle, "_mmap", None) is not None:
            handle._mmap.close()

    def close(self):
        for handle in self.handles.values():
            self._close_handle(handle)
        self.handles.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def write_annotations(path, shape, cells, valid=None, uncertain=None, provenance=None):
    """cells: id, bbox_zyx=[z,y,x], mask[Z,Y,X], soma (optional), truncated.

    soma=None means unknown; an all-zero soma means known absent in this bbox.
    All arrays and boxes live in the aligned reference frame.
    """
    root = zarr_module().open_group(str(path), mode="w-")
    shape = tuple(map(int, shape))
    root.attrs.update(
        schema_version=1,
        shape_zyx=list(shape),
        frame="reference",
        provenance=provenance or {},
        complete=False,
    )
    chunks = (1, min(256, shape[1]), min(256, shape[2]))
    for name, array, fill in [("valid", valid, True), ("uncertain", uncertain, False)]:
        dest = root.create_dataset(
            name, shape=shape, chunks=chunks, dtype="bool", fill_value=fill
        )
        if array is not None:
            if np.shape(array) != shape:
                raise ValueError(f"{name} shape mismatch")
            dest[:] = array
    group = root.create_group("cells")
    seen = set()
    for number, cell in enumerate(cells):
        identity = str(cell["cell_id"])
        if not identity or identity in seen:
            raise ValueError("Cell IDs must be nonempty and unique within a stack")
        seen.add(identity)
        mask = np.asarray(cell["mask"], bool)
        origin = np.asarray(cell["bbox_zyx"], int)
        if (
            mask.ndim != 3
            or origin.shape != (3,)
            or (origin < 0).any()
            or (origin + mask.shape > shape).any()
            or not mask.any()
        ):
            raise ValueError("Invalid cell bounding box/mask")
        soma = cell.get("soma")
        if soma is not None and (
            np.shape(soma) != mask.shape or np.any(np.asarray(soma, bool) & ~mask)
        ):
            raise ValueError("Soma must have mask shape and be contained by it")
        target = group.create_group(str(number))
        attrs = {
            "cell_id": identity,
            "bbox_zyx": origin.tolist(),
            "soma_known": soma is not None,
            "truncated": bool(cell.get("truncated", False)),
        }
        # Optional whole-cell grade (1–5) for annotation-platform / grade-aware loss.
        # Absent grade means legacy unlabeled grade → treated as trusted (5) only when
        # callers explicitly opt in; default stored as 0 (ungraded).
        if "grade" in cell:
            grade = int(cell["grade"])
            if grade < 0 or grade > 5:
                raise ValueError("cell grade must be 0–5")
            attrs["grade"] = grade
        if "origin" in cell:
            attrs["origin"] = str(cell["origin"])
        if "review_status" in cell:
            attrs["review_status"] = str(cell["review_status"])
        target.attrs.update(attrs)
        target.create_dataset(
            "mask",
            data=mask,
            chunks=tuple(min(a, b) for a, b in zip(mask.shape, chunks)),
        )
        if soma is not None:
            target.create_dataset(
                "soma", data=np.asarray(soma, bool), chunks=target["mask"].chunks
            )
    root.attrs["complete"] = True
    return Path(path)


class Annotations:
    def __init__(self, path, shape):
        self.root = zarr_module().open_group(str(path), mode="r")
        if (
            self.root.attrs.get("schema_version") != 1
            or tuple(self.root.attrs.get("shape_zyx", [])) != tuple(shape)
            or self.root.attrs.get("frame") != "reference"
            or not self.root.attrs.get("complete")
        ):
            raise ValueError("Annotation schema, shape or coordinate frame mismatch")
        self.cells = []
        seen = set()
        for key in sorted(self.root["cells"].group_keys(), key=int):
            cell = self.root["cells"][key]
            identity = str(cell.attrs["cell_id"])
            origin = np.asarray(cell.attrs["bbox_zyx"], int)
            if (
                identity in seen
                or not identity
                or origin.shape != (3,)
                or (origin < 0).any()
                or (origin + cell["mask"].shape > shape).any()
            ):
                raise ValueError("Invalid annotation ID or bounds")
            if cell.attrs["soma_known"] and (
                "soma" not in cell or cell["soma"].shape != cell["mask"].shape
            ):
                raise ValueError("Invalid soma annotation")
            seen.add(identity)
            self.cells.append(cell)
        if self.root["valid"].shape != tuple(shape) or self.root[
            "uncertain"
        ].shape != tuple(shape):
            raise ValueError("Annotation validity shape mismatch")

    def crop(self, indices, y, x, size):
        h, w = self.root["valid"].shape[1:]
        masks, somas, ids, known, truncated, grades = [], [], [], [], [], []

        def read(array, origin=(0, 0, 0)):
            out = np.zeros((len(indices), size, size), bool)
            oz, oy, ox = origin
            y0, x0 = max(y, oy), max(x, ox)
            y1, x1 = (
                min(y + size, oy + array.shape[1]),
                min(x + size, ox + array.shape[2]),
            )
            if y1 <= y0 or x1 <= x0:
                return out
            for local, z in enumerate(indices):
                if oz <= z < oz + array.shape[0]:
                    out[local, y0 - y : y1 - y, x0 - x : x1 - x] = array[
                        z - oz, y0 - oy : y1 - oy, x0 - ox : x1 - ox
                    ]
            return out

        for cell in self.cells:
            origin = cell.attrs["bbox_zyx"]
            if (
                x >= origin[2] + cell["mask"].shape[2]
                or x + size <= origin[2]
                or y >= origin[1] + cell["mask"].shape[1]
                or y + size <= origin[1]
            ):
                continue
            grade = int(cell.attrs["grade"]) if "grade" in cell.attrs else 5
            if cell.attrs.get("origin") == "pseudo":
                grade = int(cell.attrs.get("supervision_grade", 0))
            # Grade 2 / ungraded (0): ignore for learning — exclude from targets.
            mask = read(cell["mask"], origin)
            if not mask.any():
                continue
            soma = (
                read(cell["soma"], origin)
                if cell.attrs["soma_known"]
                else np.zeros_like(mask)
            )
            if (soma & ~mask).any():
                raise ValueError("Soma outside cell mask")
            masks.append(mask)
            somas.append(soma)
            ids.append(cell.attrs["cell_id"])
            known.append(cell.attrs["soma_known"])
            truncated.append(cell.attrs["truncated"])
            grades.append(grade)
        dims = (0, len(indices), size, size)
        stacked = np.stack(masks) if masks else np.zeros(dims, bool)
        occupancy = stacked.any(0)
        supervised = (
            stacked[np.isin(grades, [1, 3, 4, 5])].any(0)
            if masks
            else np.zeros(dims[1:], bool)
        )
        support = np.broadcast_to(
            (
                (np.arange(size)[:, None] + y >= 0)
                & (np.arange(size)[:, None] + y < h)
                & (np.arange(size)[None, :] + x >= 0)
                & (np.arange(size)[None, :] + x < w)
            ),
            dims[1:],
        ).copy()
        support &= np.asarray([0 <= z < self.root["valid"].shape[0] for z in indices])[
            :, None, None
        ]
        uncertainty = read(self.root["uncertain"])
        return {
            "human_occupied": occupancy,
            "loss_scale": float(self.root.attrs.get("loss_scale", 1.0)),
            "support": support,
            "uncertain": uncertainty,
            "masks": np.stack(masks) if masks else np.zeros(dims, bool),
            "somas": np.stack(somas) if somas else np.zeros(dims, bool),
            "ids": ids,
            "soma_known": np.asarray(known, bool),
            "truncated": truncated,
            "grades": np.asarray(grades, np.int8),
            "valid": (read(self.root["valid"]) | supervised) & support & ~uncertainty,
        }
