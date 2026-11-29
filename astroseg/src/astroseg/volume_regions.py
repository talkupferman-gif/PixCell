"""Bounded on-disk ROI extraction and global-coordinate prediction exports."""

from pathlib import Path
import numpy as np
from .volume_io import StackManifest, StackReader, atomic_json, zarr_module


def predict_regions(checkpoint, manifest, regions, output, **kwargs):
    """One saved rectangle per run, with explicit plane indices; no whole-slide reads.

    Each region remains a separate suggestion set: duplicates are reviewable and
    never merged based on arbitrary query IDs. Training region unions are handled
    separately from predictions.
    """
    from .volume_predict import predict_stack

    stack = StackManifest.load(manifest)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    results = []
    for number, region in enumerate(regions):
        x, y, w, h = [int(region[k]) for k in ("x", "y", "width", "height")]
        planes = sorted(set(map(int, region["plane_indices"])))
        if (
            not planes
            or min(planes) < 0
            or max(planes) >= stack.shape[0]
            or min(w, h) <= 0
            or x < 0
            or y < 0
            or x + w > stack.shape[2]
            or y + h > stack.shape[1]
        ):
            raise ValueError("Invalid region bounds/planes")
        work = output / f"region_{number:04d}"
        work.mkdir(exist_ok=True)
        # Retain neighboring planes for model context; only selected planes export.
        data = {
            **stack.data,
            "dimensions_xy": [w, h],
            "annotations": None,
            "planes": [],
        }
        if data.get("stain_matrix"):
            data["stain_matrix"] = str(stack.resolve(data["stain_matrix"]))
        with StackReader(stack) as reader:
            for index, plane in enumerate(stack.data["planes"]):
                image = work / f"plane_{index:04d}.npy"
                if plane["path"] is not None:
                    if not image.exists():
                        temporary = image.with_suffix(".partial.npy")
                        array = np.lib.format.open_memmap(
                            temporary, mode="w+", dtype="float32", shape=(h, w, 3)
                        )
                        for top in range(0, h, 256):
                            for left in range(0, w, 256):
                                rgb, _ = reader.read(index, x + left, y + top, 256)
                                hh, ww = min(256, h - top), min(256, w - left)
                                array[top : top + hh, left : left + ww] = rgb[:hh, :ww]
                        array.flush()
                        del array
                        temporary.replace(image)
                    path = str(image.resolve())
                else:
                    path = None
                data["planes"].append({**plane, "path": path, "translation_xy": [0, 0]})
        atomic_json(work / "stack.json", data)
        # Calibration tied to different inference settings must be revalidated;
        # do not bypass predict_stack's contract checks for ROIs.
        predict_stack(checkpoint, work / "stack.json", work / "prediction", **kwargs)
        source = zarr_module().open_group(str(work / "prediction" / "cells.zarr"), "r")
        dest = zarr_module().open_group(str(work / "global.zarr"), "w-")
        dest.attrs.update(dict(source.attrs))
        dest.attrs.update(
            shape_zyx=list(stack.shape),
            stack_id=stack.data["stack_id"],
            complete=False,
            roi=region,
        )
        for kind in ("valid", "uncertain"):
            target = dest.create_dataset(
                kind,
                shape=stack.shape,
                chunks=(1, 256, 256),
                dtype="bool",
                fill_value=False,
            )
            for index in planes:
                for top in range(0, h, 256):
                    for left in range(0, w, 256):
                        hh, ww = min(256, h - top), min(256, w - left)
                        target[
                            index, y + top : y + top + hh, x + left : x + left + ww
                        ] = source[kind][index, top : top + hh, left : left + ww]
        groups = dest.create_group("cells")
        count = 0
        for cell in source["cells"].values():
            z0, cy, cx = cell.attrs["bbox_zyx"]
            selected = [i for i in planes if z0 <= i < z0 + cell["mask"].shape[0]]
            if not selected:
                continue
            group = groups.create_group(str(count))
            group.attrs.update(dict(cell.attrs))
            group.attrs.update(
                cell_id=f"roi{number}_{cell.attrs['cell_id']}",
                bbox_zyx=[z0, y + cy, x + cx],
                truncated=True,
            )
            for name in ("mask", "soma"):
                if name not in cell:
                    continue
                array = group.create_dataset(
                    name,
                    shape=cell[name].shape,
                    chunks=cell[name].chunks,
                    dtype="bool",
                    fill_value=False,
                )
                for index in selected:
                    for top in range(0, array.shape[1], 256):
                        for left in range(0, array.shape[2], 256):
                            array[index - z0, top : top + 256, left : left + 256] = (
                                cell[name][
                                    index - z0, top : top + 256, left : left + 256
                                ]
                            )
            count += 1
        dest.attrs["complete"] = True
        results.append(
            {"region": region, "path": str((work / "global.zarr").resolve())}
        )
    atomic_json(output / "regions.json", results)
    return results
