"""Synthetic checks for side-project instance proposals."""

from __future__ import annotations

import json

import numpy as np
import pytest

from astroseg.cli import build_parser
from astroseg.instance_workflow import (
    catalog,
    dataset_type,
    link_planes,
    run_instance_workflow,
    segment_plane,
)
from astroseg.volume_io import Annotations, StackManifest, atomic_json, write_annotations


def make_stack(tmp_path, donor="synthetic-a", depth_mode="optical_3d", reviewed=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    shape = (3, 32, 32)
    one, two = np.zeros(shape, bool), np.zeros(shape, bool)
    one[:, 8:12, 8:28] = True
    two[:, 20:24, 8:28] = True
    soma1, soma2 = np.zeros(shape, bool), np.zeros(shape, bool)
    soma1[:, 8:12, 8:12] = True
    soma2[:, 20:24, 24:28] = True
    planes = []
    for z in range(3):
        rgb = np.stack(
            (one[z] | two[z], np.zeros((32, 32)), soma1[z] | soma2[z]), -1
        ).astype(np.float32)
        np.save(tmp_path / f"p{z}.npy", rgb)
        planes.append(
            {
                "plane_id": f"p{z}",
                "path": f"p{z}.npy",
                "z_um": float(z),
                "translation_xy": [0, 0],
            }
        )
    write_annotations(
        tmp_path / "labels.zarr",
        shape,
        [
            {"cell_id": "one", "bbox_zyx": [0, 0, 0], "mask": one, "soma": soma1},
            {"cell_id": "two", "bbox_zyx": [0, 0, 0], "mask": two, "soma": soma2},
        ],
        provenance={"annotator": "synthetic"},
    )
    payload = {
        "schema_version": 1,
        "stack_id": donor,
        "donor_id": donor,
        "specimen_id": donor,
        "split": "train",
        "pixel_size_um": [1.0, 1.0],
        "dimensions_xy": [32, 32],
        "modality": "engineered",
        "depth_mode": depth_mode,
        "annotations": "labels.zarr",
        "planes": planes,
    }
    if reviewed and depth_mode == "optical_3d":
        payload["depth_review"] = {
            "reviewer": "synthetic fixture",
            "evidence": "known geometry",
        }
    atomic_json(tmp_path / "stack.json", payload)
    return StackManifest.load(tmp_path / "stack.json"), one, two


def test_catalog_keeps_volume_and_lists_instance_methods():
    methods = {item["id"] for item in catalog()["methods"]}
    assert methods == {"dapi_seeded_zlink", "volume"}
    parser = build_parser()
    commands = parser._subparsers._group_actions[0].choices
    assert "predict-stack" in commands
    assert "instance-run" in commands
    assert "fit" in commands


def test_dataset_type_is_automatic(tmp_path):
    stack, _, _ = make_stack(tmp_path / "synth")
    assert dataset_type(stack) == "synthetic"
    real_dir = tmp_path / "real"
    stack, _, _ = make_stack(real_dir, donor="donor-a")
    payload = json.loads((real_dir / "stack.json").read_text(encoding="utf-8"))
    payload["source_lif"] = "sample.lif"
    payload["ids_are_placeholders"] = True
    atomic_json(real_dir / "stack.json", payload)
    assert dataset_type(StackManifest.load(real_dir / "stack.json")) == "real-tissue"


def test_segment_and_link_keep_two_instances():
    rgb = np.zeros((32, 32, 3), np.float32)
    rgb[8:12, 8:28, 0] = 1
    rgb[20:24, 8:28, 0] = 1
    rgb[8:12, 8:12, 2] = 1
    rgb[20:24, 24:28, 2] = 1
    labels = segment_plane(rgb, np.ones((32, 32), bool), min_area=4, min_distance=3)
    assert len(np.unique(labels)) - 1 == 2
    tracks = link_planes([labels, labels, labels], min_iou=0.2)
    assert len(tracks) == 2
    assert all(set(planes) == {0, 1, 2} for planes in tracks.values())
    touching = rgb.copy()
    touching[8:24, 16:18, 0] = 1
    split = segment_plane(touching, np.ones((32, 32), bool), min_area=4, min_distance=3)
    assert len(np.unique(split)) - 1 == 2


def test_instance_run_writes_proposal_masks_and_morphology(tmp_path):
    stack, one, two = make_stack(tmp_path / "stack")
    report = run_instance_workflow(
        stack.path,
        tmp_path / "out",
        method="dapi_seeded_zlink",
        min_area=4,
        min_distance=3,
    )
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["origin"] == "proposal"
    assert payload["accepted"] is False
    assert payload["dataset_type"] == "synthetic"
    assert payload["cells"] == 2
    pred = Annotations(tmp_path / "out" / "cells.zarr", stack.shape)
    recovered = []
    for cell in pred.cells:
        mask = np.zeros(stack.shape, bool)
        z, y, x = cell.attrs["bbox_zyx"]
        crop = np.asarray(cell["mask"])
        mask[z : z + crop.shape[0], y : y + crop.shape[1], x : x + crop.shape[2]] = crop
        recovered.append(mask)
    unions = [((mask & one).sum() / max(1, (mask | one).sum())) for mask in recovered]
    assert max(unions) > 0.8
    unions = [((mask & two).sum() / max(1, (mask | two).sum())) for mask in recovered]
    assert max(unions) > 0.8
    metrics = json.loads((tmp_path / "out" / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["dataset_type"] == "synthetic"
    assert metrics["metrics"] is None
    rows = (tmp_path / "out" / "morphology.csv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 3
    assert all("review_required" in row or row.startswith("cell_id") for row in rows)


def test_unreviewed_depth_defers_physical_morphology(tmp_path):
    stack, _, _ = make_stack(tmp_path / "stack", reviewed=False)
    run_instance_workflow(
        stack.path, tmp_path / "out", min_area=4, min_distance=3
    )
    text = (tmp_path / "out" / "morphology.csv").read_text(encoding="utf-8")
    assert "depth_review_required" in text


def test_real_tissue_requires_approval_and_volume_needs_checkpoint(tmp_path):
    real_dir = tmp_path / "real"
    make_stack(real_dir, donor="donor-a")
    payload = json.loads((real_dir / "stack.json").read_text(encoding="utf-8"))
    payload["source_lif"] = "sample.lif"
    atomic_json(real_dir / "stack.json", payload)
    with pytest.raises(ValueError, match="allow_real_tissue"):
        run_instance_workflow(real_dir / "stack.json", tmp_path / "blocked")
    stack, _, _ = make_stack(tmp_path / "synth")
    with pytest.raises(ValueError, match="checkpoint"):
        run_instance_workflow(stack.path, tmp_path / "volume", method="volume")


def test_unverified_depth_is_refused(tmp_path):
    stack, _, _ = make_stack(tmp_path / "stack", depth_mode="unverified", reviewed=False)
    with pytest.raises(ValueError, match="depth_mode"):
        run_instance_workflow(stack.path, tmp_path / "out")
