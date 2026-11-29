"""Volume contracts, known 3D identities, uncertainty, and resumable inference."""

from __future__ import annotations

import json

import numpy as np
import pytest
import torch

from astroseg.volume_data import VolumeDataset, fit_normalization
from astroseg.volume_evaluate import evaluate_volume
from astroseg.volume_io import (
    Annotations,
    StackManifest,
    StackReader,
    atomic_json,
    load_dataset,
    write_annotations,
)
from astroseg.volume_loss import volume_loss
from astroseg.volume_model import VolumeQueryNet
from astroseg.volume_morphology import morphology
from astroseg.volume_predict import predict_folder, predict_stack
from astroseg.volume_train import VolumeConfig, train_volume


@pytest.fixture(autouse=True)
def limit_threads():
    previous = torch.get_num_threads()
    torch.set_num_threads(2)
    yield
    torch.set_num_threads(previous)


def make_stack(
    tmp_path, donor="a", split="train", missing=False, depth_mode="optical_3d"
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    shape = (3, 32, 32)
    one, two = np.zeros(shape, bool), np.zeros(shape, bool)
    one[:, 8:12, 8:28] = True
    two[:, 20:24, 8:28] = True
    soma1, soma2 = np.zeros(shape, bool), np.zeros(shape, bool)
    soma1[0, 8:12, 8:12] = True
    soma2[2, 20:24, 24:28] = True
    planes = []
    for z in range(3):
        rgb = np.stack((one[z], two[z], soma1[z] | soma2[z]), -1).astype(np.float32)
        np.save(tmp_path / f"p{z}.npy", rgb)
        planes.append(
            {
                "plane_id": f"p{z}",
                "path": None if missing and z == 1 else f"p{z}.npy",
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
    atomic_json(
        tmp_path / "stack.json",
        {
            "schema_version": 1,
            "stack_id": donor,
            "donor_id": donor,
            "specimen_id": donor,
            "split": split,
            "pixel_size_um": [1.0, 2.0],
            "dimensions_xy": [32, 32],
            "modality": "engineered",
            "depth_mode": depth_mode,
            "depth_review": {
                "reviewer": "synthetic fixture",
                "evidence": "known geometry",
            },
            "annotations": "labels.zarr",
            "planes": planes,
        },
    )
    return StackManifest.load(tmp_path / "stack.json")


def test_sparse_round_trip_preserves_overlap_and_unknown_soma(tmp_path):
    mask = np.ones((2, 3, 4), bool)
    write_annotations(
        tmp_path / "a.zarr",
        (3, 8, 9),
        [
            {"cell_id": "a", "bbox_zyx": [1, 2, 3], "mask": mask, "soma": None},
            {
                "cell_id": "b",
                "bbox_zyx": [1, 2, 3],
                "mask": mask,
                "soma": np.zeros_like(mask),
            },
        ],
    )
    labels = Annotations(tmp_path / "a.zarr", (3, 8, 9))
    crop = labels.crop([0, 1, 2, 3], 1, 2, 6)
    assert crop["ids"] == ["a", "b"]
    assert crop["soma_known"].tolist() == [False, True]
    assert np.array_equal(crop["masks"][0], crop["masks"][1])
    assert crop["masks"].sum() == 48
    assert not crop["valid"][3].any()


def test_manifest_missing_order_spacing_and_leakage(tmp_path):
    stack = make_stack(tmp_path / "a", missing=True)
    with StackReader(stack) as reader:
        rgb, valid = reader.read(1, 0, 0, 8)
        assert not rgb.any() and not valid.any()
        assert len(reader.handles) == 0
    bad = dict(stack.data)
    bad["planes"] = list(reversed(bad["planes"]))
    atomic_json(tmp_path / "a" / "bad.json", bad)
    with pytest.raises(ValueError, match="increasing"):
        StackManifest.load(tmp_path / "a" / "bad.json")
    other = make_stack(tmp_path / "b", donor="a", split="val")
    other.data["stack_id"] = "another-stack"
    atomic_json(other.path, other.data)
    atomic_json(
        tmp_path / "dataset.json",
        {"schema_version": 1, "stacks": ["a/stack.json", "b/stack.json"]},
    )
    with pytest.raises(ValueError, match="leakage"):
        load_dataset(tmp_path / "dataset.json")


def test_translation_and_bounded_padding(tmp_path):
    stack = make_stack(tmp_path)
    stack.data["planes"][0]["translation_xy"] = [2, 1]
    with StackReader(stack) as reader:
        rgb, valid = reader.read(0, 6, 7, 4)
        assert rgb[..., 0].all()  # reference (6,7) maps to source (8,8)
        assert valid.all()
        rgb, valid = reader.read(0, -10, -10, 4)
        assert not valid.any() and not rgb.any()
        assert rgb.nbytes == 4 * 4 * 3 * 4


def test_normalization_training_only_and_epoch_sampling(tmp_path):
    stack = make_stack(tmp_path / "a")
    val = make_stack(tmp_path / "b", "b", "val")
    with pytest.raises(ValueError, match="training stacks"):
        fit_normalization([val])
    stats = fit_normalization([stack], size=32)
    data = VolumeDataset(
        [stack], stats, patch_size=16, samples_per_stack=5, queries=2, augment=True
    )
    first = data[0]
    again = data[0]
    assert torch.equal(first["image"], again["image"])
    data.set_epoch(1)
    changed = data[0]
    assert not torch.equal(first["image"], changed["image"]) or not torch.equal(
        first["z_relative"], changed["z_relative"]
    )
    with pytest.raises(ValueError, match="capacity"):
        VolumeDataset([stack], stats, patch_size=32, queries=1, samples_per_stack=1)[0]


@pytest.mark.parametrize("mode,window", [("2d", 1), ("2.5d", 5), ("3d", 5)])
def test_models_mask_missing_planes_and_backward(mode, window):
    model = VolumeQueryNet(width=8, queries=3, mode=mode)
    image = torch.randn(1, window, 6, 16, 16)
    valid = torch.ones(1, window, dtype=torch.bool)
    if window > 1:
        valid[:, 0] = False
    out = model(
        image, torch.randn(1, 6, 16, 16), torch.arange(window)[None].float(), valid
    )
    assert out["mask_logits"].shape == (1, 3, window, 16, 16)
    masks = torch.zeros(1, window, 16, 16, dtype=torch.bool)
    masks[:, :, 5:10, 5:10] = True
    target = {
        "masks": masks,
        "somas": torch.zeros_like(masks),
        "soma_known": torch.tensor([False]),
        "valid": valid[0, :, None, None].expand(window, 16, 16),
    }
    loss, stats = volume_loss(out, [target])
    assert torch.isfinite(loss)
    loss.backward()
    assert model.mask_query.weight.grad.abs().sum() > 0


def test_physical_morphology_and_projection(tmp_path):
    mask = np.zeros((3, 9, 9), bool)
    mask[:, 4, 4] = True
    soma = np.zeros_like(mask)
    metrics = morphology(
        mask,
        soma,
        [0, 0, 0],
        np.array([0.0, 2.0, 5.0]),
        [1.0, 3.0],
        "optical_3d",
        tmp_path / "graph.json",
    )
    assert metrics["process_length_um"] == pytest.approx(5.0)
    assert metrics["components"] == 1
    projected = morphology(
        mask, soma, [0, 0, 0], np.array([0.0, 2.0, 5.0]), [1.0, 3.0], "projection"
    )
    assert projected["process_length_um"] == 0
    assert projected["soma_volume_um3"] is None


class KnownGeometryModel:
    calls = 0

    def __call__(self, image, context, z_relative, plane_valid, **kwargs):
        self.calls += 1
        b, z, _, h, w = image.shape
        masks = (image[:, :, :2] - 0.5) * 20
        embeddings = torch.nn.functional.normalize(image[:, :, :2], dim=2)
        return {
            "mask_logits": masks.permute(0, 2, 1, 3, 4),
            "objectness_logits": torch.full((b, 2), 10.0, device=image.device),
            "semantic_logits": torch.stack(
                ((image[:, :, 2] - 0.5) * 20, (image[:, :, :2].amax(2) - 0.5) * 20), 2
            ),
            "embeddings": embeddings,
        }


def mocked_checkpoint(monkeypatch, tmp_path):
    from astroseg import volume_predict

    checkpoint = tmp_path / "fixture.pt"
    checkpoint.write_bytes(b"known geometry")
    model = KnownGeometryModel()
    cfg = VolumeConfig(width=8, queries=2, patch_size=32, context_scale=2)
    state = {
        "normalization": {"low": [0] * 6, "high": [1] * 6},
        "training_donors": ["training-only"],
        "validation_donors": ["validation-only"],
        "criteria_sha256": "synthetic-locked-criteria",
        "modality": "engineered",
        "depth_mode": "optical_3d",
    }
    monkeypatch.setattr(
        volume_predict, "load_volume_model", lambda *_: (model, state, cfg)
    )
    import hashlib

    calibration = tmp_path / "calibration.json"
    atomic_json(
        calibration,
        {
            "schema_version": 1,
            "checkpoint_sha256": hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
            "split": "val",
            "donor_ids": ["validation-only"],
            "threshold": 0.95,
            "margin": 0.1,
            "criteria_sha256": "synthetic-locked-criteria",
            "inference_contract": {
                "tile_size": 32,
                "overlap": 0,
                "threshold": 0.5,
                "search_radius_um": 0.0,
            },
            "max_link_distance_um": 0.0,
            "max_z_gap_um": 1.1,
        },
    )
    return checkpoint, calibration, model


def test_cross_plane_reconstruction_restart_and_evaluation(tmp_path, monkeypatch):
    stack = make_stack(tmp_path / "input", "pilot", "test")
    checkpoint, calibration, model = mocked_checkpoint(monkeypatch, tmp_path)
    output = tmp_path / "prediction"
    predict_stack(checkpoint, stack.path, output, calibration=calibration, overlap=0)
    assert model.calls == 3
    labels = Annotations(output / "cells.zarr", stack.shape)
    assert len(labels.cells) == 2  # each cell linked through all three planes
    assert all(cell["mask"].shape[0] == 3 for cell in labels.cells)
    before = (output / "morphology.csv").read_text()
    predict_stack(checkpoint, stack.path, output, calibration=calibration, overlap=0)
    assert model.calls == 3
    assert (output / "morphology.csv").read_text() == before
    report = evaluate_volume(stack.path, output, tmp_path / "evaluation.json")
    metrics = json.loads(report.read_text())["metrics"]
    assert metrics["cell_recall"] == 1.0
    assert metrics["ownership_precision"] == 1.0
    assert metrics["ownership_recall"] == 1.0
    assert metrics["centerline_recall"] == 1.0
    with pytest.raises(ValueError, match="Calibration|fingerprint"):
        predict_stack(
            checkpoint,
            stack.path,
            output,
            calibration=calibration,
            threshold=0.6,
            overlap=0,
        )


def test_missing_plane_cannot_be_bridged_and_uncalibrated_links_defer(
    tmp_path, monkeypatch
):
    stack = make_stack(tmp_path / "input", "pilot", "test", missing=True)
    checkpoint, calibration, model = mocked_checkpoint(monkeypatch, tmp_path)
    predict_stack(
        checkpoint, stack.path, tmp_path / "missing", calibration=calibration, overlap=0
    )
    assert len(Annotations(tmp_path / "missing" / "cells.zarr", stack.shape).cells) == 4
    complete = make_stack(tmp_path / "complete", "complete", "test")
    predict_stack(checkpoint, complete.path, tmp_path / "uncalibrated", overlap=0)
    labels = Annotations(tmp_path / "uncalibrated" / "cells.zarr", complete.shape)
    assert len(labels.cells) == 6
    assert all(cell.attrs["uncertain"] for cell in labels.cells)


def test_interrupted_prediction_resumes_committed_units(tmp_path, monkeypatch):
    stack = make_stack(tmp_path / "input", "pilot", "test")
    checkpoint, calibration, known = mocked_checkpoint(monkeypatch, tmp_path)
    from astroseg import volume_predict

    class Interrupt:
        def __call__(self, **kwargs):
            if known.calls == 1:
                raise RuntimeError("simulated interruption")
            return known(**kwargs)

    original_loader = volume_predict.load_volume_model
    monkeypatch.setattr(
        volume_predict,
        "load_volume_model",
        lambda *_: (Interrupt(), original_loader(None)[1], original_loader(None)[2]),
    )
    output = tmp_path / "interrupted"
    with pytest.raises(RuntimeError, match="interruption"):
        predict_stack(
            checkpoint, stack.path, output, calibration=calibration, overlap=0
        )
    monkeypatch.setattr(volume_predict, "load_volume_model", original_loader)
    predict_stack(checkpoint, stack.path, output, calibration=calibration, overlap=0)
    assert known.calls == 3
    assert len(Annotations(output / "cells.zarr", stack.shape).cells) == 2


def test_train_volume_smoke_and_legacy_checkpoint_rejection(tmp_path):
    make_stack(tmp_path / "train", "train", "train")
    make_stack(tmp_path / "val", "val", "val")
    atomic_json(
        tmp_path / "dataset.json",
        {"schema_version": 1, "stacks": ["train/stack.json", "val/stack.json"]},
    )
    checkpoint = train_volume(
        tmp_path / "dataset.json",
        tmp_path / "run",
        VolumeConfig(
            width=8,
            queries=2,
            epochs=1,
            samples_per_stack=2,
            val_samples_per_stack=1,
            patch_size=16,
            context_scale=2,
        ),
    )
    assert checkpoint.is_file()
    history = json.loads((tmp_path / "run" / "history.json").read_text())
    assert np.isfinite(history[0]["val_loss"])
    state = torch.load(checkpoint, map_location="cpu", weights_only=False)
    assert state["normalization"]["training_stacks"] == ["train"]
    assert not state["release_gates"]["human_accuracy"]
    result = predict_stack(
        checkpoint,
        tmp_path / "val" / "stack.json",
        tmp_path / "actual-model-prediction",
        overlap=0,
        threshold=0.9,
        qc_limit=0,
    )
    assert result.is_file()
    Annotations(tmp_path / "actual-model-prediction" / "cells.zarr", (3, 32, 32))
    from astroseg.volume_train import load_volume_model

    torch.save({"model": {}}, tmp_path / "legacy.pt")
    with pytest.raises(ValueError, match="volume-v1"):
        load_volume_model(tmp_path / "legacy.pt", torch.device("cpu"))


def test_tiled_batched_folder_reconstruction(tmp_path, monkeypatch):
    stack = make_stack(tmp_path / "input", "pilot", "test")
    checkpoint, calibration, known = mocked_checkpoint(monkeypatch, tmp_path)
    cal = json.loads(calibration.read_text())
    cal["inference_contract"].update(tile_size=16, overlap=8)
    atomic_json(calibration, cal)
    atomic_json(
        tmp_path / "dataset.json", {"schema_version": 1, "stacks": ["input/stack.json"]}
    )
    index = predict_folder(
        checkpoint,
        tmp_path / "dataset.json",
        tmp_path / "folder",
        calibration=calibration,
        tile_size=16,
        overlap=8,
        batch_size=4,
        qc_limit=0,
    )
    assert json.loads(index.read_text())["stacks"][0]["stack_id"] == "pilot"
    labels = Annotations(tmp_path / "folder" / "stack_0000" / "cells.zarr", stack.shape)
    assert len(labels.cells) == 2
    expected = Annotations(stack.resolve("labels.zarr"), stack.shape).crop(
        [0, 1, 2], 0, 0, 32
    )
    actual = labels.crop([0, 1, 2], 0, 0, 32)
    assert sorted(mask.sum() for mask in actual["masks"]) == sorted(
        mask.sum() for mask in expected["masks"]
    )
    assert known.calls == 7  # 27 tiles, batches of at most four


def test_validation_calibration_requires_locked_criteria(tmp_path, monkeypatch):
    from astroseg.volume_io import file_digest

    stack = make_stack(tmp_path / "input", "validation-only", "val")
    checkpoint, _, known = mocked_checkpoint(monkeypatch, tmp_path)
    from astroseg import volume_predict

    state = volume_predict.load_volume_model(None)[1]
    criteria = tmp_path / "criteria.json"
    atomic_json(
        criteria,
        {
            "schema_version": 1,
            "reviewer": "synthetic expert",
            "locked_at": "2020-01-01T00:00:00Z",
            "target_link_precision": 1.0,
            "min_positive_links": 2,
            "max_link_distance_um": 0.0,
            "max_z_gap_um": 1.1,
            "margin": 0.1,
            "acceptance": {"ownership_recall": {"min": 1.0}},
        },
    )
    state["criteria_sha256"] = file_digest(criteria)
    state["started_at"] = "2021-01-01T00:00:00+00:00"
    proposals = tmp_path / "proposals"
    predict_stack(
        checkpoint, stack.path, proposals, overlap=0, search_radius_um=0.0, qc_limit=0
    )
    calibration = tmp_path / "derived-calibration.json"
    report = evaluate_volume(
        stack.path,
        proposals,
        tmp_path / "metrics.json",
        criteria=criteria,
        calibrate=calibration,
    )
    assert json.loads(report.read_text())["criteria_locked_before_training"]
    data = json.loads(calibration.read_text())
    assert data["candidate_precision"] == 1.0
    assert data["donor_ids"] == ["validation-only"]
    reconstructed = tmp_path / "calibrated"
    predict_stack(
        checkpoint,
        stack.path,
        reconstructed,
        overlap=0,
        calibration=calibration,
        qc_limit=0,
    )
    metrics = evaluate_volume(
        stack.path,
        reconstructed,
        tmp_path / "calibrated-metrics.json",
        criteria=criteria,
    )
    assert json.loads(metrics.read_text())["expert_acceptance"] == "passed"
    edited = json.loads(criteria.read_text())
    edited["target_link_precision"] = 0.9
    atomic_json(criteria, edited)
    with pytest.raises(ValueError, match="locked and recorded"):
        evaluate_volume(
            stack.path,
            proposals,
            tmp_path / "edited.json",
            criteria=criteria,
            calibrate=calibration,
        )


def test_audit_and_large_slide_reads_are_bounded(tmp_path, monkeypatch):
    from astroseg.volume_audit import inspect_stack
    import sys
    from types import SimpleNamespace

    stack = make_stack(tmp_path / "input")
    report = inspect_stack(stack.path, tmp_path / "audit", x=4, y=4, size=16)
    assert json.loads(report.read_text())["hardware"]["cpu_count"] > 0
    from astroseg.volume_io import zarr_module

    assert zarr_module().open_group(str(tmp_path / "audit" / "sample.zarr"), "r")[
        "rgb"
    ].shape == (3, 16, 16, 3)
    calls = []

    class FakeSlide:
        dimensions = (100_000, 80_000)
        level_downsamples = [1.0, 4.0]

        def get_best_level_for_downsample(self, scale):
            return 1 if scale >= 4 else 0

        def read_region(self, location, level, size):
            calls.append((location, level, size))
            return np.full((*size[::-1], 4), 255, np.uint8)

        def close(self):
            pass

    monkeypatch.setitem(
        sys.modules, "openslide", SimpleNamespace(OpenSlide=lambda path: FakeSlide())
    )
    plane = tmp_path / "slide.svs"
    plane.write_bytes(b"fixture")
    stack.data["planes"] = [{"plane_id": "p", "path": str(plane), "z_um": 0.0}]
    stack.data["dimensions_xy"] = [100_000, 80_000]
    with StackReader(stack, max_read_pixels=100_000) as reader:
        rgb, valid = reader.read(0, 10_000, 20_000, 64, scale=4)
        assert rgb.shape == (64, 64, 3) and valid.all()
        assert calls[0][1:] == (1, (66, 66))
        with pytest.raises(ValueError, match="pixel budget"):
            reader.read(0, 0, 0, 1024)


def test_baseline_preserves_supplied_soma_and_rejects_overflow(tmp_path):
    from astroseg.data import AstrocyteDataset, build_manifest_from_dirs
    from astroseg.labels import save_instance_labels

    images, labels = tmp_path / "images", tmp_path / "labels"
    images.mkdir()
    labels.mkdir()
    np.save(images / "a.npy", np.ones((32, 32, 3), np.float32))
    masks = np.zeros((2, 32, 32), bool)
    masks[0, 2:8, 2:28] = True
    masks[1, 16:24, 2:28] = True
    somas = np.zeros_like(masks)
    somas[1, 16:20, 2:6] = True
    save_instance_labels(labels / "a.npz", masks, somas)
    manifest = build_manifest_from_dirs(
        images, labels, tmp_path / "manifest.csv", donor_ids={"a": "real-donor"}
    )
    data = AstrocyteDataset(
        manifest, "train", patch_size=32, max_instances=2, modality="engineered"
    )
    assert data[0]["semantic"][0].sum() == somas.sum()
    with pytest.raises(ValueError, match="exceeds queries"):
        AstrocyteDataset(
            manifest, "train", patch_size=32, max_instances=1, modality="engineered"
        )[0]


def test_evaluation_ignores_unannotated_cells(tmp_path, monkeypatch):
    from astroseg.volume_io import zarr_module

    stack = make_stack(tmp_path / "input", "pilot", "test")
    labels = zarr_module().open_group(str(stack.resolve("labels.zarr")), mode="a")
    labels["valid"][:, 16:, :] = False  # second cell is outside annotation coverage
    checkpoint, calibration, _ = mocked_checkpoint(monkeypatch, tmp_path)
    output = tmp_path / "prediction"
    predict_stack(
        checkpoint, stack.path, output, calibration=calibration, overlap=0, qc_limit=0
    )
    report = evaluate_volume(stack.path, output, tmp_path / "metrics.json")
    result = json.loads(report.read_text())
    assert result["supervised_truth_cells"] == 1
    assert result["supervised_prediction_cells"] == 1
    assert result["metrics"]["cell_precision"] == 1.0


def test_candidate_selection_rejects_test_and_unlocked_reports(tmp_path):
    from astroseg.volume_benchmark import compare_candidates

    candidate = {
        "split": "val",
        "stack_id": "pilot",
        "annotation_fingerprint": "same",
        "criteria_sha256": "locked",
        "expert_acceptance": "passed",
        "criteria_locked_before_training": True,
        "checkpoint_sha256": "candidate-a",
        "peak_cuda_bytes": 1024,
        "prediction_seconds": 3.0,
        "metrics": {
            "ownership_precision": 1.0,
            "ownership_recall": 0.95,
            "thin_centerline_recall": 0.9,
            "process_length_mae_um": 2.0,
            "branch_point_mae": 1.0,
        },
    }
    atomic_json(tmp_path / "a.json", candidate)
    other = dict(candidate, checkpoint_sha256="candidate-b")
    other["metrics"] = dict(candidate["metrics"], ownership_recall=0.8)
    atomic_json(tmp_path / "b.json", other)
    result = compare_candidates(
        [tmp_path / "a.json", tmp_path / "b.json"], tmp_path / "selection.json"
    )
    assert json.loads(result.read_text())["selection"] == "candidate-a"
    other["split"] = "test"
    atomic_json(tmp_path / "b.json", other)
    with pytest.raises(ValueError, match="validation reports only"):
        compare_candidates([tmp_path / "b.json"], tmp_path / "selection.json")
    candidate["criteria_locked_before_training"] = False
    atomic_json(tmp_path / "a.json", candidate)
    result = compare_candidates([tmp_path / "a.json"], tmp_path / "selection.json")
    assert json.loads(result.read_text())["selection"] is None


def test_tissue_screen_does_not_drop_one_pixel_process(tmp_path, monkeypatch):
    stack = make_stack(tmp_path / "input", "pilot", "test")
    checkpoint, _, known = mocked_checkpoint(monkeypatch, tmp_path)
    from astroseg import volume_predict

    state = volume_predict.load_volume_model(None)[1]
    state["modality"] = "brightfield"
    stack.data["modality"] = "brightfield"
    np.save(tmp_path / "input" / "stains.npy", np.eye(3))
    stack.data["stain_matrix"] = "stains.npy"
    for index in range(3):
        rgb = np.full((32, 32, 3), 255, np.uint8)
        if index == 2:
            rgb[17, 19] = 254  # far below the coarse 1% tissue fraction
        np.save(tmp_path / "input" / f"p{index}.npy", rgb)
    atomic_json(stack.path, stack.data)
    predict_stack(
        checkpoint, stack.path, tmp_path / "prediction", overlap=0, qc_limit=0
    )
    assert known.calls == 1
