"""Pilot evaluation and validation-only identity-link calibration.

This evaluates bounded annotated pilot volumes, not an unannotated whole slide.
Metrics are explicitly nullable where annotations cannot support a measurement.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from scipy.optimize import linear_sum_assignment
from skimage.morphology import skeletonize

from .volume_io import Annotations, StackManifest, atomic_json, file_digest
from .volume_morphology import morphology
from .volume_reconstruct import database, fragment_group


def aligned_crop(cell, origin, shape, name="mask"):
    out = np.zeros(shape, bool)
    if name not in cell:
        return out
    source_origin = np.asarray(cell.attrs["bbox_zyx"], int)
    start = np.maximum(source_origin, origin)
    end = np.minimum(source_origin + cell[name].shape, np.asarray(origin) + shape)
    if (end > start).all():
        destination = tuple(
            slice(int(a), int(b)) for a, b in zip(start - origin, end - origin)
        )
        source = tuple(
            slice(int(a), int(b))
            for a, b in zip(start - source_origin, end - source_origin)
        )
        out[destination] = cell[name][source]
    return out


def supervised_mask(annotation, origin, shape):
    z, y, x = map(int, origin)
    slices = (slice(z, z + shape[0]), slice(y, y + shape[1]), slice(x, x + shape[2]))
    valid = np.asarray(annotation.root["valid"][slices]) & ~np.asarray(
        annotation.root["uncertain"][slices]
    )
    if hasattr(annotation, "acquisition_valid"):
        valid &= np.asarray(annotation.acquisition_valid[slices])
    return valid


def _bounded(cell, limit):
    if np.prod(cell["mask"].shape) > limit:
        raise ValueError(
            "Evaluation cell exceeds pilot voxel budget; export a bounded annotated pilot region"
        )


def fragment_owners(output, stack, annotation):
    owners = {}
    db = database(output)
    try:
        for fragment in db.execute("SELECT * FROM fragments ORDER BY id"):
            mask = np.asarray(fragment_group(output, fragment)["mask"])
            target = annotation.crop(
                [fragment["plane"]],
                fragment["y"],
                fragment["x"],
                max(fragment["h"], fragment["w"]),
            )
            valid = target["valid"][0, : fragment["h"], : fragment["w"]]
            denominator = (mask & valid).sum()
            if not denominator:
                continue
            fractions = [
                float(
                    (cell[0, : fragment["h"], : fragment["w"]] & mask & valid).sum()
                    / denominator
                )
                for cell in target["masks"]
            ]
            order = np.argsort(fractions)[::-1]
            if (
                len(order)
                and fractions[order[0]] >= 0.5
                and (len(order) == 1 or fractions[order[1]] < 0.25)
            ):
                owners[fragment["id"]] = target["ids"][order[0]]
    finally:
        db.close()
    return owners


def calibrate_links(output, stack, annotation, criteria, criteria_sha):
    if stack.data["split"] != "val":
        raise ValueError("Calibration is restricted to validation donors")
    settings = json.loads((Path(output) / "progress.json").read_text(encoding="utf-8"))[
        "settings"
    ]
    if stack.data["donor_id"] not in settings["validation_donors"]:
        raise ValueError("Calibration donor is not in checkpoint validation metadata")
    if settings["calibration"] is not None:
        raise ValueError("Calibrate from an uncalibrated prediction run")
    required = (
        "target_link_precision",
        "min_positive_links",
        "max_link_distance_um",
        "max_z_gap_um",
        "margin",
    )
    if any(key not in criteria for key in required):
        raise ValueError(f"Expert criteria must include {required}")
    if settings["search_radius_um"] != criteria["max_link_distance_um"]:
        raise ValueError(
            "Prediction candidate radius differs from expert calibration radius"
        )
    owners = fragment_owners(output, stack, annotation)
    db = database(output)
    groups = {}
    try:
        for row in db.execute(
            "SELECT e.*,a.plane AS za,b.plane AS zb FROM edges e JOIN fragments a ON e.a=a.id JOIN fragments b ON e.b=b.id ORDER BY e.a,e.b"
        ):
            if (
                row["a"] in owners
                and row["b"] in owners
                and abs(float(stack.z[row["za"]] - stack.z[row["zb"]]))
                <= criteria["max_z_gap_um"]
            ):
                groups.setdefault(row["a"], []).append(
                    (row["score"], owners[row["a"]] == owners[row["b"]])
                )
    finally:
        db.close()
    eligible = []
    for candidates in groups.values():
        candidates.sort(reverse=True)
        if (
            len(candidates) == 1
            or candidates[0][0] - candidates[1][0] >= criteria["margin"]
        ):
            eligible.append(candidates[0])
    positives = sum(positive for _, positive in eligible)
    if positives < criteria["min_positive_links"]:
        raise ValueError(
            "Insufficient unambiguous positive validation links for calibration"
        )
    choices = []
    for threshold in sorted({score for score, _ in eligible}):
        selected = [positive for score, positive in eligible if score >= threshold]
        tp = sum(selected)
        precision = tp / len(selected) if selected else 0.0
        if (
            tp >= criteria["min_positive_links"]
            and precision >= criteria["target_link_precision"]
        ):
            choices.append(
                (tp / positives, precision, threshold, tp, len(selected) - tp)
            )
    if not choices:
        raise ValueError(
            "No threshold meets expert precision and positive-evidence requirements"
        )
    recall, precision, threshold, tp, fp = max(choices)
    return {
        "schema_version": 1,
        "checkpoint_sha256": settings["checkpoint"],
        "split": "val",
        "donor_ids": [stack.data["donor_id"]],
        "stack_fingerprints": [stack.fingerprint()],
        "threshold": threshold,
        "margin": criteria["margin"],
        "max_link_distance_um": criteria["max_link_distance_um"],
        "max_z_gap_um": criteria["max_z_gap_um"],
        "criteria_sha256": criteria_sha,
        "inference_contract": {
            key: settings[key]
            for key in ("tile_size", "overlap", "threshold", "search_radius_um")
        },
        "candidate_precision": precision,
        "eligible_candidate_recall": recall,
        "true_links": tp,
        "false_links": fp,
        "note": "Candidate calibration is not end-to-end reconstruction validation; evaluate a new calibrated run.",
    }


def evaluate_volume(
    manifest,
    prediction,
    output,
    criteria=None,
    calibrate=None,
    match_iou=0.5,
    max_voxels=32_000_000,
):
    stack = StackManifest.load(manifest)
    if not stack.data.get("annotations"):
        raise ValueError("Evaluation requires ground-truth annotations")
    prediction = Path(prediction)
    progress = json.loads((prediction / "progress.json").read_text(encoding="utf-8"))
    if (
        progress.get("status") != "complete"
        or progress["settings"]["stack"] != stack.fingerprint()
    ):
        raise ValueError(
            "Prediction is incomplete or belongs to a different stack revision"
        )
    if not 0 < match_iou <= 1:
        raise ValueError("match_iou must be in (0,1]")
    truth = Annotations(stack.resolve(stack.data["annotations"]), stack.shape)
    pred = Annotations(prediction / "cells.zarr", stack.shape)
    truth.acquisition_valid = pred.root["valid"]
    if max(len(truth.cells), len(pred.cells)) > 512:
        raise ValueError(
            "Evaluate bounded pilot regions with at most 512 cells per region"
        )

    def supervised_cells(cells):
        kept = []
        for cell in cells:
            _bounded(cell, max_voxels)
            origin = np.asarray(cell.attrs["bbox_zyx"])
            if (
                np.asarray(cell["mask"])
                & supervised_mask(truth, origin, cell["mask"].shape)
            ).any():
                kept.append(cell)
        return kept

    truth.cells = supervised_cells(truth.cells)
    pred.cells = supervised_cells(pred.cells)
    n, m = len(truth.cells), len(pred.cells)
    intersections = np.zeros((n, m), float)
    truth_sizes, pred_sizes = np.zeros(n), np.zeros(m)
    for j, cell in enumerate(pred.cells):
        _bounded(cell, max_voxels)
        origin = np.asarray(cell.attrs["bbox_zyx"])
        mask = np.asarray(cell["mask"]) & supervised_mask(
            truth, origin, cell["mask"].shape
        )
        pred_sizes[j] = mask.sum()
    for i, cell in enumerate(truth.cells):
        _bounded(cell, max_voxels)
        origin = np.asarray(cell.attrs["bbox_zyx"])
        mask = np.asarray(cell["mask"]) & supervised_mask(
            truth, origin, cell["mask"].shape
        )
        truth_sizes[i] = mask.sum()
        for j, prediction_cell in enumerate(pred.cells):
            intersections[i, j] = (
                mask & aligned_crop(prediction_cell, origin, mask.shape)
            ).sum()
    iou = intersections / np.maximum(
        1, truth_sizes[:, None] + pred_sizes[None] - intersections
    )
    rows, cols = linear_sum_assignment(1 - iou)
    matches = {int(i): int(j) for i, j in zip(rows, cols) if iou[i, j] >= match_iou}
    correct = len(matches)
    metrics = {
        "cell_precision": correct / m if m else (1.0 if n == 0 else 0.0),
        "cell_recall": correct / n if n else 1.0,
        "mean_matched_iou": float(np.mean([iou[i, j] for i, j in matches.items()]))
        if matches
        else 0.0,
        "cell_merges": int(
            (
                (intersections / np.maximum(1, truth_sizes[:, None]) > 0.1).sum(0) > 1
            ).sum()
        ),
        "cell_splits": int(
            (
                (intersections / np.maximum(1, truth_sizes[:, None]) > 0.1).sum(1) > 1
            ).sum()
        ),
    }
    totals = {
        name: [0.0, 0.0]
        for name in (
            "centerline_recall",
            "thin_centerline_recall",
            "medium_centerline_recall",
            "thick_centerline_recall",
        )
    }
    length_errors, branch_errors, sholl_errors, soma_ious = [], [], [], []
    true_somas, correct_somas = 0, 0
    predicted_somas = 0
    for predicted in pred.cells:
        if "soma" in predicted:
            origin = np.asarray(predicted.attrs["bbox_zyx"])
            predicted_somas += bool(
                (
                    np.asarray(predicted["soma"])
                    & supervised_mask(truth, origin, predicted["mask"].shape)
                ).any()
            )
    excess_components, unsupported_components = 0, 0
    observations = []
    reviewed, reviewed_correct = 0, 0
    for j, cell in enumerate(pred.cells):
        if not cell.attrs.get("uncertain", True) and not cell.attrs.get(
            "truncated", True
        ):
            reviewed += 1
            reviewed_correct += j in matches.values()
    for i, cell in enumerate(truth.cells):
        origin = np.asarray(cell.attrs["bbox_zyx"])
        valid = supervised_mask(truth, origin, cell["mask"].shape)
        mask = np.asarray(cell["mask"]) & valid
        # Independently identify ownership in each plane; persistent prediction IDs
        # are compared across planes instead of assuming Hungarian matching solved it.
        for z in range(mask.shape[0]):
            if mask[z].any():
                ownership = []
                for j, predicted in enumerate(pred.cells):
                    overlap = (
                        mask[z]
                        & aligned_crop(
                            predicted, origin + [z, 0, 0], (1, *mask.shape[1:])
                        )[0]
                    ).sum() / mask[z].sum()
                    ownership.append(overlap)
                label = (
                    int(np.argmax(ownership))
                    if ownership and max(ownership) >= 0.5
                    else None
                )
                observations.append((origin[0] + z, i, label))
        j = matches.get(i)
        supported = (
            aligned_crop(pred.cells[j], origin, mask.shape) & valid
            if j is not None
            else np.zeros_like(mask)
        )
        soma = (
            np.asarray(cell["soma"]) & valid
            if cell.attrs["soma_known"]
            else np.zeros_like(mask)
        )
        process = mask & ~soma
        skeleton = np.stack([skeletonize(plane) for plane in process])
        radius = np.stack(
            [
                ndi.distance_transform_edt(
                    plane,
                    sampling=(
                        stack.data["pixel_size_um"][1],
                        stack.data["pixel_size_um"][0],
                    ),
                )
                for plane in process
            ]
        )
        for name, selected in [
            ("centerline_recall", skeleton),
            ("thin_centerline_recall", skeleton & (2 * radius <= 2)),
            (
                "medium_centerline_recall",
                skeleton & (2 * radius > 2) & (2 * radius <= 5),
            ),
            ("thick_centerline_recall", skeleton & (2 * radius > 5)),
        ]:
            totals[name][0] += (selected & supported).sum()
            totals[name][1] += selected.sum()
        true_components = ndi.label(mask, np.ones((3, 3, 3)))[1]
        prediction_components = ndi.label(supported, np.ones((3, 3, 3)))[1]
        excess_components += max(0, prediction_components - true_components)
        unsupported_components += max(0, true_components - prediction_components)
        pred_soma = (
            aligned_crop(pred.cells[j], origin, mask.shape, "soma") & valid
            if j is not None
            else np.zeros_like(mask)
        )
        if cell.attrs["soma_known"] and soma.any():
            soma_iou = float(
                (soma & pred_soma).sum() / max(1, (soma | pred_soma).sum())
            )
            soma_ious.append(soma_iou)
            true_somas += 1
            correct_somas += soma_iou >= match_iou
        if not cell.attrs.get("truncated", False):
            gt_morph = morphology(
                mask,
                soma,
                origin,
                stack.z,
                stack.data["pixel_size_um"],
                stack.data["depth_mode"],
            )
            if j is not None:
                prediction_cell = pred.cells[j]
                pred_origin = np.asarray(prediction_cell.attrs["bbox_zyx"])
                pred_valid = supervised_mask(
                    truth, pred_origin, prediction_cell["mask"].shape
                )
                pred_full = np.asarray(prediction_cell["mask"]) & pred_valid
                pred_full_soma = (
                    np.asarray(prediction_cell["soma"]) & pred_valid
                    if "soma" in prediction_cell
                    else np.zeros_like(pred_full)
                )
                p_morph = morphology(
                    pred_full,
                    pred_full_soma,
                    pred_origin,
                    stack.z,
                    stack.data["pixel_size_um"],
                    stack.data["depth_mode"],
                )
            else:
                p_morph = morphology(
                    supported,
                    pred_soma,
                    origin,
                    stack.z,
                    stack.data["pixel_size_um"],
                    stack.data["depth_mode"],
                )
            length_errors.append(
                abs(p_morph["process_length_um"] - gt_morph["process_length_um"])
            )
            branch_errors.append(
                abs(p_morph["branch_points"] - gt_morph["branch_points"])
            )
            gt_sholl = {
                v["radius_um"]: v["intersections"]
                for v in json.loads(gt_morph["sholl_json"])
            }
            p_sholl = {
                v["radius_um"]: v["intersections"]
                for v in json.loads(p_morph["sholl_json"])
            }
            if soma.any() and pred_soma.any():
                sholl_errors.extend(
                    abs(gt_sholl.get(r, 0) - p_sholl.get(r, 0))
                    for r in gt_sholl.keys() | p_sholl.keys()
                )
    metrics.update({key: a / b if b else None for key, (a, b) in totals.items()})
    metrics.update(
        soma_mean_iou=float(np.mean(soma_ious)) if soma_ious else None,
        soma_precision=correct_somas / predicted_somas
        if predicted_somas and true_somas
        else None,
        soma_recall=correct_somas / true_somas if true_somas else None,
        process_length_mae_um=float(np.mean(length_errors)) if length_errors else None,
        branch_point_mae=float(np.mean(branch_errors)) if branch_errors else None,
        sholl_intersection_mae=float(np.mean(sholl_errors)) if sholl_errors else None,
        excess_components=excess_components,
        missing_components_lower_bound=unsupported_components,
        review_free_coverage=reviewed / m if m else None,
        review_free_cell_precision=reviewed_correct / reviewed if reviewed else None,
    )
    tp, fp, fn = 0, 0, 0
    by_plane = {}
    for z, identity, label in observations:
        by_plane.setdefault(int(z), []).append((identity, label))
    for z, plane in by_plane.items():
        for identity, label in plane:
            for other, other_label in by_plane.get(z + 1, []):
                same_truth = identity == other
                same_prediction = label is not None and label == other_label
                tp += same_truth and same_prediction
                fp += not same_truth and same_prediction
                fn += same_truth and not same_prediction
    metrics["ownership_precision"] = tp / (tp + fp) if tp + fp else None
    metrics["ownership_recall"] = tp / (tp + fn) if tp + fn else None
    criteria_data = None
    criteria_sha, criteria_locked = None, False
    if criteria:
        from .volume_benchmark import read_criteria
        from datetime import datetime

        criteria_data, criteria_sha, locked = read_criteria(criteria)
        started = progress["settings"].get("training_started_at")
        criteria_locked = bool(
            started
            and criteria_sha == progress["settings"].get("criteria_sha256")
            and locked <= datetime.fromisoformat(started)
        )
    report = {
        "schema_version": 1,
        "stack_id": stack.data["stack_id"],
        "split": stack.data["split"],
        "donor_id": stack.data["donor_id"],
        "supervised_truth_cells": n,
        "supervised_prediction_cells": m,
        "metrics": metrics,
        "match_iou": match_iou,
        "annotation_fingerprint": stack.fingerprint(),
        "checkpoint_sha256": progress["settings"]["checkpoint"],
        "peak_cuda_bytes": progress.get("peak_cuda_bytes"),
        "prediction_seconds": progress.get("last_invocation_seconds"),
        "criteria_locked_before_training": criteria_locked,
        "ownership_pair_counts": {"tp": int(tp), "fp": int(fp), "fn": int(fn)},
        "branch_width_bins_um": [2, 5],
        "expert_acceptance": "pending",
        "limitations": [
            "Component counts are break proxies, not exact branch-break/false-join counts.",
            "Pilot metrics do not establish whole-slide or new-donor performance.",
        ],
    }
    if criteria_data:
        checks = {}
        for name, limits in criteria_data.get("acceptance", {}).items():
            value = metrics.get(name)
            checks[name] = (
                value is not None
                and ("min" not in limits or value >= limits["min"])
                and ("max" not in limits or value <= limits["max"])
            )
        report["checks"] = checks
        report["expert_acceptance"] = (
            "passed"
            if checks and all(checks.values()) and criteria_locked and n > 0
            else "not_passed"
        )
        report["criteria_sha256"] = criteria_sha
    if calibrate:
        if not criteria_data:
            raise ValueError("Calibration requires expert criteria")
        if not criteria_locked:
            raise ValueError(
                "Calibration requires criteria locked and recorded before training"
            )
        data = calibrate_links(
            prediction, stack, truth, criteria_data, file_digest(criteria)
        )
        atomic_json(Path(calibrate), data)
        report["calibration"] = str(calibrate)
    atomic_json(Path(output), report)
    return Path(output)
