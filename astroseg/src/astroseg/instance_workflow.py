"""Side-project instance proposals with full morphology measurements.

Outputs are review proposals, never accepted labels. Two-model, volume, and
cascade pipelines stay unchanged. Methods here do not claim biological accuracy.
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from skimage.filters import threshold_otsu
from skimage.segmentation import watershed

from .volume_io import (
    StackManifest,
    StackReader,
    atomic_json,
    file_digest,
    write_annotations,
)
from .volume_morphology import morphology
from .volume_predict import predict_stack
from .volume_reconstruct import output_lock

METHODS = {
    "dapi_seeded_zlink": {
        "id": "dapi_seeded_zlink",
        "summary": (
            "Per-plane marker watershed using DAPI as a cue, then greedy z-link by IoU. "
            "A nucleus is not automatically a marked cell. Proposals stay unreviewed."
        ),
        "requires_checkpoint": False,
        "output": "proposal instance masks and morphology",
    },
    "volume": {
        "id": "volume",
        "summary": (
            "Existing volume query reconstruction. Requires a matching checkpoint "
            "and a reviewed depth contract."
        ),
        "requires_checkpoint": True,
        "output": "proposal instance masks and morphology",
    },
}

RAW_TREE_MARKERS = ("/masha.adam/", "/imaging/", "\\masha.adam\\", "\\imaging\\")


def catalog():
    return {"schema_version": 1, "methods": list(METHODS.values())}


def dataset_type(stack: StackManifest) -> str:
    """Assign synthetic or real-tissue from stack identity, never by hand."""
    tokens = [
        str(stack.data.get(key, "")).lower()
        for key in ("stack_id", "donor_id", "specimen_id")
    ]
    if any(token.startswith("synthetic") or token.startswith("synth-") for token in tokens):
        return "synthetic"
    if stack.data.get("source_lif") or stack.data.get("ids_are_placeholders"):
        return "real-tissue"
    paths = [
        str(plane["path"]).lower()
        for plane in stack.data["planes"]
        if plane.get("path")
    ]
    if paths and all(path.endswith(".npy") for path in paths):
        return "synthetic"
    return "real-tissue"


def _refuse_raw_tree(path: Path, role: str) -> None:
    text = str(path.resolve()).replace("\\", "/").lower()
    if any(marker.replace("\\", "/") in text for marker in RAW_TREE_MARKERS):
        raise ValueError(f"{role} must stay outside the raw imaging trees")


def _unit_channel(channel: np.ndarray) -> np.ndarray:
    values = np.asarray(channel, np.float32)
    peak = float(np.nanmax(values)) if values.size else 0.0
    if peak > 1.5:
        values = values / 255.0
    return np.clip(values, 0.0, 1.0)


def _read_plane(reader: StackReader, stack: StackManifest, index: int):
    width, height = stack.data["dimensions_xy"]
    rgb, valid = reader.read(index, 0, 0, max(width, height))
    return rgb[:height, :width], valid[:height, :width]


def _foreground(marker: np.ndarray, valid: np.ndarray) -> np.ndarray:
    usable = marker[valid]
    if usable.size == 0 or float(usable.max()) <= 0:
        return np.zeros(marker.shape, bool)
    try:
        cut = float(threshold_otsu(usable))
    except ValueError:
        cut = float(np.percentile(usable, 75))
    floor = max(cut, 0.05 * float(usable.max()))
    return (marker >= floor) & valid


def _blob_seed(mask: np.ndarray) -> tuple[int, int]:
    edt = ndi.distance_transform_edt(mask)
    y, x = np.unravel_index(int(np.argmax(edt)), mask.shape)
    return int(y), int(x)


def _dapi_blobs(dapi: np.ndarray, region: np.ndarray) -> np.ndarray:
    inside = dapi[region]
    if inside.size == 0 or float(inside.max()) <= 0:
        return np.zeros(region.shape, np.int32)
    try:
        cut = float(threshold_otsu(inside))
    except ValueError:
        cut = 0.5 * float(inside.max())
    blobs, _count = ndi.label(region & (dapi >= max(cut, 0.2 * float(inside.max()))))
    return blobs.astype(np.int32)


def _seeds(dapi: np.ndarray, marker: np.ndarray, foreground: np.ndarray, min_distance: int):
    del marker, min_distance
    labels = np.zeros(foreground.shape, np.int32)
    if not foreground.any():
        return labels
    components, count = ndi.label(foreground)
    next_id = 1
    distance = ndi.distance_transform_edt(foreground)
    for component_id in range(1, count + 1):
        region = components == component_id
        blobs = _dapi_blobs(dapi, region)
        blob_ids = [i for i in np.unique(blobs) if i]
        if len(blob_ids) <= 1:
            labels[region] = next_id
            next_id += 1
            continue
        seeds = np.zeros(foreground.shape, np.int32)
        for seed_id, blob_id in enumerate(blob_ids, start=1):
            y, x = _blob_seed(blobs == blob_id)
            seeds[y, x] = seed_id
        split = watershed(-distance, seeds, mask=region)
        for seed_id in range(1, len(blob_ids) + 1):
            piece = split == seed_id
            if piece.any():
                labels[piece] = next_id
                next_id += 1
    return labels


def _filter_labels(labels: np.ndarray, min_area: int) -> np.ndarray:
    kept = np.zeros(labels.shape, np.int32)
    next_id = 1
    for identity in np.unique(labels):
        if identity == 0:
            continue
        mask = labels == identity
        if int(mask.sum()) >= min_area:
            kept[mask] = next_id
            next_id += 1
    return kept


def segment_plane(rgb, valid, min_area=8, min_distance=4) -> np.ndarray:
    marker = _unit_channel(rgb[..., 0])
    dapi = _unit_channel(rgb[..., 2])
    foreground = _foreground(marker, valid)
    labels = _seeds(dapi, marker, foreground, min_distance)
    return _filter_labels(labels, min_area)


def _iou(first: np.ndarray, second: np.ndarray) -> float:
    union = np.logical_or(first, second).sum()
    if not union:
        return 0.0
    return float(np.logical_and(first, second).sum() / union)


def link_planes(plane_labels: list[np.ndarray | None], min_iou: float):
    """Assign persistent IDs by greedy IoU against the previous present plane."""
    tracks: dict[int, dict[int, np.ndarray]] = {}
    previous: dict[int, np.ndarray] = {}
    next_id = 1
    for z, labels in enumerate(plane_labels):
        current: dict[int, np.ndarray] = {}
        if labels is None:
            previous = {}
            continue
        used = set()
        candidates = []
        for local in np.unique(labels):
            if local == 0:
                continue
            mask = labels == local
            for identity, prior in previous.items():
                score = _iou(mask, prior)
                if score >= min_iou:
                    candidates.append((score, int(local), int(identity)))
        candidates.sort(reverse=True)
        assigned = {}
        for _score, local, identity in candidates:
            if local in assigned or identity in used:
                continue
            assigned[local] = identity
            used.add(identity)
        for local in np.unique(labels):
            if local == 0:
                continue
            local = int(local)
            if local in assigned:
                identity = assigned[local]
            else:
                identity = next_id
                next_id += 1
            mask = labels == local
            tracks.setdefault(identity, {})[z] = mask
            current[identity] = mask
        previous = current
    return tracks


def _soma_3d(mask: np.ndarray, dapi_volume: np.ndarray | None) -> np.ndarray:
    if dapi_volume is not None:
        inside = mask & (dapi_volume >= 0.5 * float(dapi_volume[mask].max() or 0))
        if inside.any() and dapi_volume[mask].max() > 0:
            return inside
    edt = ndi.distance_transform_edt(mask)
    peak = float(edt.max())
    if peak <= 0:
        return mask.copy()
    soma = edt >= 0.6 * peak
    return soma if soma.any() else edt == peak


def _bbox_from_planes(planes: dict[int, np.ndarray]):
    zs = sorted(planes)
    ys, xs = [], []
    for mask in planes.values():
        points = np.argwhere(mask)
        ys.extend(points[:, 0].tolist())
        xs.extend(points[:, 1].tolist())
    z0, z1 = zs[0], zs[-1]
    y0, y1 = min(ys), max(ys)
    x0, x1 = min(xs), max(xs)
    shape = (z1 - z0 + 1, y1 - y0 + 1, x1 - x0 + 1)
    mask = np.zeros(shape, bool)
    for z, plane in planes.items():
        mask[z - z0] = plane[y0 : y1 + 1, x0 : x1 + 1]
    return [z0, y0, x0], mask


def _reviewed_depth(stack: StackManifest, depth_review) -> bool:
    if stack.data["depth_mode"] != "optical_3d":
        return stack.data["depth_mode"] != "unverified"
    review = depth_review or stack.data.get("depth_review")
    return bool(
        isinstance(review, dict)
        and review.get("reviewer")
        and review.get("evidence")
    )


def _write_morphology(output, stack, cells, depth_mode, max_voxels):
    rows = []
    graphs = Path(output) / "graphs"
    for cell in cells:
        mask = cell["mask"]
        soma = cell["soma"]
        origin = cell["bbox_zyx"]
        status = "review_required"
        measured = {
            "soma_volume_um3": None,
            "process_length_um": None,
            "branch_points": None,
            "components": None,
            "sholl_json": None,
        }
        if np.prod(mask.shape) > max_voxels:
            status = "oversized_measurements_deferred"
        elif depth_mode == "unverified" or (
            stack.data["depth_mode"] == "optical_3d" and not cell.get("depth_reviewed")
        ):
            status = "depth_review_required"
        else:
            measured = morphology(
                mask,
                soma,
                origin,
                stack.z,
                stack.data["pixel_size_um"],
                stack.data["depth_mode"],
                graphs / f"{cell['cell_id']}.json",
            )
        rows.append(
            {
                "cell_id": cell["cell_id"],
                "confidence": cell.get("confidence"),
                "truncated": cell.get("truncated", False),
                "uncertain": True,
                "mask_voxels": int(mask.sum()),
                "measurement_status": status,
                **measured,
            }
        )
    fields = [
        "cell_id",
        "confidence",
        "truncated",
        "uncertain",
        "mask_voxels",
        "soma_volume_um3",
        "process_length_um",
        "branch_points",
        "components",
        "sholl_json",
        "measurement_status",
    ]
    with (Path(output) / "morphology.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def _run_dapi_seeded(
    stack,
    output,
    min_area,
    min_distance,
    min_iou,
    max_morphology_voxels,
    depth_review,
):
    plane_labels = []
    dapi_planes = []
    valid_volume = np.zeros(stack.shape, bool)
    budget = int(np.prod(stack.shape[1:]) + 1)
    with StackReader(stack, max_read_pixels=max(16_000_000, budget)) as reader:
        for index, plane in enumerate(stack.data["planes"]):
            if plane["path"] is None:
                plane_labels.append(None)
                dapi_planes.append(np.zeros(stack.shape[1:], np.float32))
                continue
            rgb, valid = _read_plane(reader, stack, index)
            plane_labels.append(
                segment_plane(rgb, valid, min_area=min_area, min_distance=min_distance)
            )
            dapi_planes.append(_unit_channel(rgb[..., 2]))
            valid_volume[index] = valid
    tracks = link_planes(plane_labels, min_iou)
    dapi_volume = np.stack(dapi_planes, 0)
    reviewed = _reviewed_depth(stack, depth_review)
    cells = []
    for identity, planes in sorted(tracks.items()):
        origin, mask = _bbox_from_planes(planes)
        z0, y0, x0 = origin
        crop_dapi = dapi_volume[
            z0 : z0 + mask.shape[0], y0 : y0 + mask.shape[1], x0 : x0 + mask.shape[2]
        ]
        soma = _soma_3d(mask, crop_dapi)
        truncated = (
            origin[0] == 0
            or origin[0] + mask.shape[0] == stack.shape[0]
            or origin[1] == 0
            or origin[2] == 0
            or origin[1] + mask.shape[1] == stack.shape[1]
            or origin[2] + mask.shape[2] == stack.shape[2]
        )
        cells.append(
            {
                "cell_id": f"proposal_{identity:08d}",
                "bbox_zyx": origin,
                "mask": mask,
                "soma": soma,
                "truncated": truncated,
                "origin": "proposal",
                "review_status": "unreviewed",
                "confidence": None,
                "depth_reviewed": reviewed,
            }
        )
    write_annotations(
        Path(output) / "cells.zarr",
        stack.shape,
        cells,
        valid=valid_volume,
        uncertain=np.ones(stack.shape, bool),
        provenance={
            "origin": "proposal",
            "accepted": False,
            "method": "dapi_seeded_zlink",
        },
    )
    _write_morphology(
        output, stack, cells, stack.data["depth_mode"], max_morphology_voxels
    )
    return cells


def _prepare_output(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    leftovers = [path for path in output.iterdir() if path.name != "writer.lock"]
    if leftovers:
        raise ValueError("Use an empty output directory for instance proposals")


def run_instance_workflow(
    manifest,
    output,
    method="dapi_seeded_zlink",
    checkpoint=None,
    allow_real_tissue=False,
    depth_review=None,
    min_area=8,
    min_distance=4,
    min_iou=0.2,
    max_morphology_voxels=32_000_000,
    seed=0,
):
    if method not in METHODS:
        raise ValueError(f"Unknown instance method {method}")
    if min_area < 1 or min_distance < 1 or not 0 < min_iou <= 1:
        raise ValueError("min_area, min_distance and min_iou are out of range")
    stack = StackManifest.load(manifest)
    kind = dataset_type(stack)
    if kind == "real-tissue" and not allow_real_tissue:
        raise ValueError(
            "Real-tissue instance runs need explicit approval via allow_real_tissue"
        )
    if stack.data["depth_mode"] == "unverified":
        raise ValueError("Inspect acquisition and set depth_mode before instance proposals")
    output = Path(output)
    _refuse_raw_tree(stack.path, "Manifest")
    _refuse_raw_tree(output, "Output")
    np.random.seed(int(seed))
    settings = {
        "stack": stack.fingerprint(),
        "method": method,
        "checkpoint": file_digest(checkpoint) if checkpoint else None,
        "min_area": min_area,
        "min_distance": min_distance,
        "min_iou": min_iou,
        "max_morphology_voxels": max_morphology_voxels,
        "seed": int(seed),
        "dataset_type": kind,
        "format": "astroseg-instance-proposal-v1",
    }
    fingerprint = hashlib.sha256(
        json.dumps(settings, sort_keys=True).encode()
    ).hexdigest()
    _prepare_output(output)
    if method == "volume":
        if not checkpoint:
            raise ValueError("volume method requires --checkpoint")
        predict_stack(
            checkpoint,
            stack.path,
            output,
            max_morphology_voxels=max_morphology_voxels,
        )
        report = json.loads((output / "reconstruction.json").read_text(encoding="utf-8"))
        report.update(
            origin="proposal",
            accepted=False,
            dataset_type=kind,
            method="volume",
            human_accuracy_gate="pending",
        )
        atomic_json(output / "reconstruction.json", report)
        count = report["cells"]
        _write_run_records(output, fingerprint, settings, kind, method, count, seed)
        return output / "reconstruction.json"

    with output_lock(output):
        atomic_json(
            output / "progress.json",
            {"fingerprint": fingerprint, "settings": settings, "status": "running"},
        )
        cells = _run_dapi_seeded(
            stack,
            output,
            min_area,
            min_distance,
            min_iou,
            max_morphology_voxels,
            depth_review,
        )
        count = len(cells)
        atomic_json(
            output / "reconstruction.json",
            {
                "schema_version": 1,
                "stack_id": stack.data["stack_id"],
                "cells": count,
                "depth_mode": stack.data["depth_mode"],
                "masks": "cells.zarr",
                "origin": "proposal",
                "accepted": False,
                "dataset_type": kind,
                "method": method,
                "human_accuracy_gate": "pending",
                "note": "Proposal instance masks are not accepted labels.",
            },
        )
        _write_run_records(output, fingerprint, settings, kind, method, count, seed)
    return output / "reconstruction.json"


def _write_run_records(output, fingerprint, settings, kind, method, count, seed):
    atomic_json(
        Path(output) / "metrics.json",
        {
            "schema_version": 1,
            "dataset_type": kind,
            "seed": int(seed),
            "config": settings,
            "dataset_id": settings["stack"],
            "method": method,
            "cells": count,
            "metrics": None,
            "notes": (
                "No official accuracy metrics. This run writes proposals only. "
                f"Label is {kind}."
            ),
        },
    )
    progress = {
        "fingerprint": fingerprint,
        "settings": settings,
        "status": "complete",
        "cells": count,
        "dataset_type": kind,
        "accepted": False,
        "human_accuracy_gate": "pending",
    }
    if method != "volume":
        atomic_json(Path(output) / "progress.json", progress)
    else:
        existing = json.loads((Path(output) / "progress.json").read_text(encoding="utf-8"))
        existing.update(
            dataset_type=kind,
            accepted=False,
            instance_method=method,
            human_accuracy_gate="pending",
        )
        atomic_json(Path(output) / "progress.json", existing)
