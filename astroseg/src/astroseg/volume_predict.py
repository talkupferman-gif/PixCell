"""Resumable bounded-memory focal-stack inference with explicit stack grouping."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from itertools import islice

import numpy as np
import torch

from .tiling import _starts
from .volume_data import read_window
from .volume_io import (
    StackManifest,
    atomic_json,
    file_digest,
    load_dataset,
    zarr_module,
)
from .volume_reconstruct import database, export_cells, output_lock, reconcile
from .volume_train import load_volume_model


def load_calibration(
    path, checkpoint_sha, training_donors, validation_donors, criteria_sha
):
    if path is None:
        return None
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (
        data.get("schema_version") != 1
        or data.get("checkpoint_sha256") != checkpoint_sha
        or data.get("split") != "val"
    ):
        raise ValueError(
            "Calibration must be validation-derived and match this checkpoint"
        )
    if not data.get("donor_ids") or set(data["donor_ids"]) & set(training_donors):
        raise ValueError("Calibration donors must be disjoint from training donors")
    if not set(data["donor_ids"]).issubset(set(validation_donors)):
        raise ValueError(
            "Calibration donors were not declared validation donors for this checkpoint"
        )
    if (
        not criteria_sha
        or data.get("criteria_sha256") != criteria_sha
        or not data.get("inference_contract")
    ):
        raise ValueError(
            "Calibration criteria or inference provenance does not match the checkpoint"
        )
    for key in ("threshold", "margin", "max_link_distance_um", "max_z_gap_um"):
        if key not in data or not np.isfinite(data[key]) or data[key] < 0:
            raise ValueError(f"Invalid calibration {key}")
    if data["threshold"] > 1 or data["margin"] > 1 or data["max_z_gap_um"] <= 0:
        raise ValueError("Calibration thresholds outside range")
    return data


def predict_stack(
    checkpoint,
    manifest,
    output,
    calibration=None,
    tile_size=None,
    overlap=None,
    threshold=0.5,
    search_radius_um=2.0,
    max_morphology_voxels=32_000_000,
    qc_limit=16,
    batch_size=1,
):
    from .volume_io import StackReader

    stack = StackManifest.load(manifest)
    if stack.data["depth_mode"] == "unverified" or (
        stack.data["depth_mode"] == "optical_3d" and not stack.data.get("depth_review")
    ):
        raise ValueError(
            "Inspect acquisition and explicitly review depth_mode before reconstruction"
        )
    if (
        not 0 < threshold < 1
        or max_morphology_voxels < 1
        or qc_limit < 0
        or batch_size < 1
    ):
        raise ValueError(
            "threshold must be in (0,1); morphology budget must be positive"
        )
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model, state, cfg = load_volume_model(checkpoint, device)
    if (
        stack.data["modality"] != state["modality"]
        or stack.data["depth_mode"] != state["depth_mode"]
    ):
        raise ValueError("Acquisition modality/depth contract differs from checkpoint")
    size = int(tile_size or cfg.patch_size)
    if overlap is None:
        # Preserve the standard overlap for larger tiles and leave a positive
        # stride for checkpoints trained on small patches.
        overlap = 32 if size > 32 else size // 2
    if size < 16 or not 0 <= overlap < size:
        raise ValueError("tile_size >=16 and 0 <= overlap < tile_size required")
    checkpoint_sha = file_digest(checkpoint)
    calibrated = load_calibration(
        calibration,
        checkpoint_sha,
        state["training_donors"],
        state["validation_donors"],
        state.get("criteria_sha256"),
    )
    if calibrated:
        expected = {
            "tile_size": size,
            "overlap": overlap,
            "threshold": threshold,
            "search_radius_um": calibrated["max_link_distance_um"],
        }
        if calibrated["inference_contract"] != expected:
            raise ValueError(
                "Calibration inference settings differ; recalibrate these tile/threshold settings"
            )
        search_radius_um = calibrated["max_link_distance_um"]
    settings = {
        "stack": stack.fingerprint(),
        "checkpoint": checkpoint_sha,
        "tile_size": size,
        "overlap": overlap,
        "threshold": threshold,
        "calibration": calibrated,
        "search_radius_um": search_radius_um,
        "max_morphology_voxels": max_morphology_voxels,
        "qc_limit": qc_limit,
        "batch_size": batch_size,
        "training_donors": state["training_donors"],
        "validation_donors": state["validation_donors"],
        "criteria_sha256": state.get("criteria_sha256"),
        "training_started_at": state.get("started_at"),
        "format": "astroseg-prediction-v1",
    }
    fingerprint = hashlib.sha256(
        json.dumps(settings, sort_keys=True).encode()
    ).hexdigest()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with output_lock(output):
        state_path = output / "progress.json"
        if state_path.exists():
            prior = json.loads(state_path.read_text(encoding="utf-8"))
            if prior.get("fingerprint") != fingerprint:
                raise ValueError(
                    "Resume fingerprint mismatch; use a new output directory"
                )
        else:
            if (output / "fragments.sqlite").exists() or (
                output / "cells.zarr"
            ).exists():
                raise ValueError("Existing output lacks a valid resume fingerprint")
            atomic_json(
                state_path,
                {"fingerprint": fingerprint, "settings": settings, "status": "running"},
            )
        db = database(output)
        start = time.perf_counter()
        if device.type == "cuda":
            torch.cuda.reset_peak_memory_stats()
        try:
            with StackReader(stack) as reader, torch.inference_mode():
                _predict_units(
                    model,
                    stack,
                    reader,
                    db,
                    output,
                    cfg,
                    state,
                    size,
                    overlap,
                    threshold,
                    qc_limit,
                    device,
                    batch_size,
                )
        finally:
            db.close()
        reconcile(output, stack, calibrated, search_radius_um)
        count = export_cells(output, stack, max_morphology_voxels)
        atomic_json(
            state_path,
            {
                "fingerprint": fingerprint,
                "settings": settings,
                "status": "complete",
                "cells": count,
                "last_invocation_seconds": time.perf_counter() - start,
                "association_calibrated": calibrated is not None,
                "peak_cuda_bytes": torch.cuda.max_memory_allocated()
                if device.type == "cuda"
                else 0,
                "human_accuracy_gate": "pending",
            },
        )
        return output / "reconstruction.json"


def _predict_units(
    model,
    stack,
    reader,
    db,
    output,
    cfg,
    state,
    size,
    overlap,
    threshold,
    qc_limit,
    device,
    batch_size,
):
    completed = db.execute("SELECT count(*) FROM units").fetchone()[0]

    def pending():
        for center, plane in enumerate(stack.data["planes"]):
            if plane["path"] is not None:
                for y in _starts(stack.shape[1], size, size - overlap):
                    for x in _starts(stack.shape[2], size, size - overlap):
                        key = f"{center}_{y}_{x}"
                        if not db.execute(
                            "SELECT 1 FROM units WHERE key=?", (key,)
                        ).fetchone():
                            yield key, center, y, x

    iterator = pending()
    while batch := list(islice(iterator, batch_size)):
        samples, tissue_indices = [], {}
        for number, (_, center, y, x) in enumerate(batch):
            probe_size = min(64, size)
            probe, valid_probe = reader.read(
                center, x, y, probe_size, max(1, size // probe_size)
            )
            if stack.data["modality"] == "brightfield":
                grey = probe.mean(-1)
                tissue = ((grey < 245) & (grey > 5) & valid_probe).mean() > 0.01
                if not tissue:
                    # Low-resolution screening must not discard a sparse, thin
                    # process. Only uniformly white/black native tiles may skip.
                    native, native_valid = reader.read(center, x, y, size)
                    grey_native = native.mean(-1)
                    tissue = bool(
                        ((grey_native > 0) & (grey_native < 255) & native_valid).any()
                    )
            else:
                tissue = bool((probe[valid_probe] != 0).any())
            if tissue:
                sample, _ = read_window(
                    reader,
                    center,
                    x,
                    y,
                    size,
                    cfg.window,
                    state["normalization"],
                    cfg.context_scale,
                )
                tissue_indices[number] = len(samples)
                samples.append(sample)
        result = (
            model(
                **{
                    name: torch.stack([sample[name] for sample in samples]).to(device)
                    for name in samples[0]
                }
            )
            if samples
            else None
        )
        for number, (key, center, y, x) in enumerate(batch):
            unit = zarr_module().open_group(str(output / "units" / key), mode="w")
            unit.attrs.update(
                origin_zyx=[center, y, x],
                complete=False,
                tissue=number in tissue_indices,
            )
            central_rgb, central_valid = reader.read(center, x, y, size)
            unit.create_dataset("valid", data=central_valid, chunks=central_valid.shape)
            records = []
            if number in tissue_indices:
                batch_index = tissue_indices[number]
                probabilities = (
                    result["mask_logits"][batch_index, :, cfg.window // 2]
                    .sigmoid()
                    .cpu()
                    .numpy()
                )
                confidence = (
                    result["objectness_logits"][batch_index].sigmoid().cpu().numpy()
                )
                soma = (
                    result["semantic_logits"][batch_index, cfg.window // 2, 0]
                    .sigmoid()
                    .cpu()
                    .numpy()
                    >= threshold
                )
                embeddings = (
                    result["embeddings"][batch_index, cfg.window // 2].cpu().numpy()
                )
                if not all(
                    np.isfinite(array).all()
                    for array in (probabilities, confidence, embeddings)
                ):
                    raise FloatingPointError(
                        "Nonfinite model prediction; unit not committed"
                    )
                for query in np.flatnonzero(confidence >= threshold):
                    mask = (probabilities[query] >= threshold) & central_valid
                    pixels = np.argwhere(mask)
                    if not len(pixels):
                        continue
                    top, left = pixels.min(0)
                    bottom, right = pixels.max(0) + 1
                    cropped = mask[top:bottom, left:right]
                    vector = embeddings[:, mask].mean(1)
                    vector /= max(float(np.linalg.norm(vector)), 1e-6)
                    group = unit.create_group(str(query))
                    group.create_dataset("mask", data=cropped, chunks=cropped.shape)
                    group.create_dataset(
                        "soma",
                        data=(soma & mask)[top:bottom, left:right],
                        chunks=cropped.shape,
                    )
                    records.append(
                        (
                            center,
                            x + int(left),
                            y + int(top),
                            int(right - left),
                            int(bottom - top),
                            key,
                            int(query),
                            json.dumps(vector.tolist()),
                            float(confidence[query]),
                        )
                    )
            unit.attrs["complete"] = True
            if records and completed < qc_limit:
                from .qc import save_overlay

                previews = []
                for record in records:
                    group = unit[str(record[6])]
                    preview = np.zeros((size, size), bool)
                    left, top = record[1] - x, record[2] - y
                    preview[top : top + record[4], left : left + record[3]] = group[
                        "mask"
                    ][:]
                    previews.append(preview)
                display = (
                    central_rgb
                    if stack.data["modality"] == "brightfield"
                    else central_rgb * 255
                )
                save_overlay(
                    display, np.stack(previews), output / "overlays" / f"{key}.png"
                )
            # Unit arrays precede their transaction: uncommitted units recompute.
            with db:
                for record in records:
                    cursor = db.execute(
                        "INSERT INTO fragments(plane,x,y,w,h,unit,query,embedding,confidence) VALUES(?,?,?,?,?,?,?,?,?)",
                        record,
                    )
                    identity = cursor.lastrowid
                    db.execute(
                        "UPDATE fragments SET parent=? WHERE id=?", (identity, identity)
                    )
                db.execute("INSERT INTO units VALUES(?)", (key,))
            completed += 1
            if completed % 32 == 0:
                progress = json.loads(
                    (output / "progress.json").read_text(encoding="utf-8")
                )
                progress.update(status="running", completed_units=completed)
                atomic_json(output / "progress.json", progress)


def predict_folder(checkpoint, dataset, output, **kwargs):
    stacks = load_dataset(
        dataset
    )  # explicit grouping; never guess z from directory order
    output = Path(output)
    results = []
    for number, stack in enumerate(stacks):
        # User IDs remain metadata, not potentially unsafe filesystem paths.
        target = output / f"stack_{number:04d}"
        report = predict_stack(checkpoint, stack.path, target, **kwargs)
        results.append(
            {
                "stack_id": stack.data["stack_id"],
                "manifest": str(stack.path),
                "report": str(report.resolve()),
            }
        )
        atomic_json(output / "index.json", {"schema_version": 1, "stacks": results})
    return output / "index.json"
