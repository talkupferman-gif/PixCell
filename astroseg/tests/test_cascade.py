import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
import torch

from astroseg.cascade.data import Examples
from astroseg.cascade.io import Reader, crop_windows, load_dataset
from astroseg.cascade.models import CellDetector, TargetVolumeNet
from astroseg.cascade.predict import database, detect, reconcile, segment_boxes
from astroseg.cascade.train import TrainConfig, loss_for, train


@pytest.fixture
def data(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "fixture", Path(__file__).parents[1] / "scripts" / "cascade_fixture.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.create(tmp_path / "data", size=48)


def test_native_triplets_padding_and_edges(data):
    window = crop_windows([10, 10, 20, 20], 32, 8, 0)[0]
    with Reader(data.parent / "train" / "stack.json", aligned=True) as r:
        slab = r.triplet(0, window, 32)
        assert slab["image"].shape == (3, 32, 32, 3)
        assert not slab["valid"][0].any()
        assert (slab["image"][0] == 255).all()
        assert slab["valid"][1].sum() == 100
        x, y = window["origin_xy"]
        assert np.array_equal(slab["image"][1, 10 - y, 10 - x], [50, 70, 90])
        assert not slab["z_known"]
    windows = crop_windows([0, 0, 90, 70], 32, 8, 0)
    cover = np.zeros((70, 90), bool)
    for w in windows:
        x, y = w["origin_xy"]
        cover[y : y + 32, x : x + 32] = True
    assert cover.all() and len(windows) > 1
    import tifffile

    from astroseg.cascade.predict import extract_crops

    boxes = data.parent / "boxes.jsonl"
    boxes.write_text(
        json.dumps(
            {
                "id": "target",
                "plane_index": 1,
                "xyxy": [10, 10, 20, 20],
                "target_xy": [14, 14],
            }
        )
        + "\n"
    )
    index = extract_crops(
        data.parent / "train" / "stack.json",
        boxes,
        data.parent / "extracted",
        size=32,
        overlap=8,
        margin=0,
    )
    before = index.read_bytes()
    record = json.loads(before.decode().splitlines()[0])
    assert tifffile.imread(index.parent / record["image"]).shape == (3, 32, 32, 3)
    extract_crops(
        data.parent / "train" / "stack.json",
        boxes,
        index.parent,
        size=32,
        overlap=8,
        margin=0,
    )
    assert index.read_bytes() == before


def test_missing_planes_and_alignment(data):
    path = data.parent / "train" / "stack.json"
    d = json.loads(path.read_text())
    d["planes"][1]["path"] = None
    path.write_text(json.dumps(d))
    with Reader(path, aligned=True) as r:
        s = r.triplet(0, crop_windows([0, 0, 32, 32], 32, 8, 0)[0], 32)
        assert not s["valid"][2].any()
    d["alignment_reviewed"] = False
    path.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="alignment"):
        Reader(path, aligned=True)


def test_anisotropic_depth_translation_and_read_budget(data):
    path = data.parent / "train" / "stack.json"
    d = json.loads(path.read_text())
    d["pixel_size_um"] = [0.25, 0.4]
    for plane, z in zip(d["planes"], [-2.0, 0.5, 3.5]):
        plane["z_um"] = z
        plane["translation_xy"] = [2, 0]
    path.write_text(json.dumps(d))
    with Reader(path, aligned=True) as reader:
        slab = reader.triplet(1, crop_windows([0, 0, 32, 32], 32, 8, 0)[0], 32)
        assert slab["z_known"] and np.allclose(slab["z_relative"], [-2.5, 0, 3])
        assert np.array_equal(slab["image"][1, 10, 8], [50, 70, 90])
        with pytest.raises(ValueError, match="budget"):
            reader.read(1, 0, 0, 5000)


def test_detector_grid_collision_is_explicit(data):
    path = data.parent / "train" / "annotations.json"
    d = json.loads(path.read_text())
    d["boxes"].append({**d["boxes"][0], "id": "competing", "cell_id": "other"})
    path.write_text(json.dumps(d))
    ds = Examples(data, "detector", size=32, overlap=8, margin=0, samples=50)
    with pytest.raises(ValueError, match="collide"):
        for i in range(50):
            ds[i]


def test_donor_leakage_and_sampling(data):
    ds = Examples(data, "segmenter", size=32, overlap=8, margin=0, samples=4)
    a = ds[0]
    assert torch.equal(a["image"], ds[0]["image"])
    assert len(ds.candidates) > 3
    ds.epoch = 1
    assert any(
        not torch.equal(
            ds[i]["image"],
            Examples(data, "segmenter", size=32, overlap=8, margin=0, samples=4)[i][
                "image"
            ],
        )
        for i in range(4)
    )
    d = json.loads(data.read_text())
    d["stacks"][1]["donor_id"] = d["stacks"][0]["donor_id"]
    data.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="leakage"):
        load_dataset(data)


def test_models_gradients_and_grade_contract(data):
    torch.set_num_threads(1)
    ds = Examples(data, "segmenter", size=32, overlap=8, margin=0, samples=1)
    b = {k: v[None] for k, v in ds[0].items()}
    m = TargetVolumeNet(4)
    out = m(
        **{k: b[k] for k in ("image", "target_xy", "valid", "z_relative", "z_known")}
    )
    assert out["mask_logits"].shape == (1, 3, 32, 32)
    loss_for("segmenter", out, b).backward()
    assert m.attn.in_proj_weight.grad.abs().sum() > 0
    for grade in (1, 3):
        m.zero_grad()
        b["grade"][:] = grade
        out = m(
            **{
                k: b[k]
                for k in ("image", "target_xy", "valid", "z_relative", "z_known")
            }
        )
        loss_for("segmenter", out, b).backward()
        assert m.mask.weight.grad is None or not m.mask.weight.grad.any()
    assert CellDetector(4)(torch.rand(1, 3, 32, 32))["extents"].shape == (1, 4, 8, 8)


def test_real_training_checkpoints_prediction_and_resume(data, tmp_path):
    torch.set_num_threads(1)
    for stage in ("detector", "segmenter"):
        cfg = TrainConfig(
            stage=stage,
            width=4,
            size=32,
            overlap=8,
            margin=0,
            epochs=1,
            samples=2,
            val_samples=1,
            device="cpu",
        )
        ckpt = train(data, tmp_path / stage, cfg)
        assert ckpt.is_file()
        from astroseg.cascade.evaluate import evaluate

        report = tmp_path / f"{stage}_evaluation.json"
        evaluate(ckpt, data, report, samples=1, device="cpu")
        assert json.loads(report.read_text())["stage"] == stage
        cfg.epochs = 2
        train(data, tmp_path / stage, cfg, resume=True)
        assert len(json.loads((tmp_path / stage / "history.json").read_text())) == 2
        if stage == "detector":
            continuous = train(data, tmp_path / "continuous", cfg)
            resumed = torch.load(tmp_path / stage / "last.pt", weights_only=True)[
                "model"
            ]
            uninterrupted = torch.load(
                continuous.parent / "last.pt", weights_only=True
            )["model"]
            assert all(torch.equal(resumed[k], uninterrupted[k]) for k in resumed)
        if stage == "detector":
            output = tmp_path / "detect"
            boxes = detect(
                ckpt,
                data.parent / "val" / "stack.json",
                output,
                halo=8,
                threshold=0.99,
                device="cpu",
            )
            first = boxes.read_bytes()
            detect(
                ckpt,
                data.parent / "val" / "stack.json",
                output,
                halo=8,
                threshold=0.99,
                device="cpu",
            )
            assert boxes.read_bytes() == first
            with pytest.raises(ValueError, match="resume"):
                detect(
                    ckpt,
                    data.parent / "val" / "stack.json",
                    output,
                    halo=8,
                    threshold=0.98,
                )
        else:
            bfile = tmp_path / "boxes.jsonl"
            bfile.write_text(
                json.dumps(
                    dict(id="a", plane_index=1, target_xy=[24, 24], xyxy=[8, 8, 40, 40])
                )
                + "\n"
            )
            out = segment_boxes(
                ckpt,
                data.parent / "val" / "stack.json",
                bfile,
                tmp_path / "segment",
                device="cpu",
            )
            fragment = next((out / "fragments").glob("*.npz"))
            with np.load(fragment) as f:
                assert f["probability"].shape == (3, 32, 32)
            assert reconcile(out).is_file()


def test_reconciliation_does_not_merge_competing_cell(tmp_path):
    db = database(tmp_path, {"test": True})
    for bid, z, x in [("a", 0, 10), ("b", 1, 10), ("competitor", 1, 12)]:
        db.execute(
            "INSERT INTO boxes VALUES (?,?,?,?,?,?,?,?,?)",
            (bid, z, x, 10, 0, 0, 32, 32, 1),
        )
        p = np.zeros((3, 32, 32), np.float32)
        p[:, 8:12, 8:12] = 1 if bid != "competitor" else 0
        if bid == "competitor":
            p[:, 20:24, 20:24] = 1
        path = tmp_path / f"{bid}.npz"
        np.savez(
            path,
            probability=p,
            valid=np.ones_like(p, bool),
            plane_indices=np.array([0, 1, 2]),
        )
        db.execute(
            "INSERT INTO fragments VALUES (?,?,?,?,?,?,?)",
            (bid, bid, str(path), 0, 0, 32, z),
        )
    db.commit()
    db.close()
    reconcile(tmp_path, link_threshold=0.8)
    rows = [
        json.loads(s) for s in (tmp_path / "identities.jsonl").read_text().splitlines()
    ]
    ids = {r["detection_id"]: r["cell_id"] for r in rows}
    assert ids["a"] == ids["b"] and ids["a"] != ids["competitor"]
    chunks = [
        json.loads(line)
        for line in (tmp_path / "mask_chunks.jsonl").read_text().splitlines()
    ]
    primary = [c for c in chunks if c["cell_id"] == ids["a"] and c["plane_index"] == 1]
    assert len(primary) == 1
    with np.load(tmp_path / primary[0]["path"]) as f:
        assert f["mask"].sum() == 16  # shared-plane appearances were fused once


def test_fragment_cache_is_bounded_and_export_is_identical(tmp_path):
    from astroseg.cascade.cache import FragmentCache
    from astroseg.cascade.export import export_masks

    test_reconciliation_does_not_merge_competing_cell(tmp_path)
    index = tmp_path / "mask_chunks.jsonl"
    original = {}
    for row in map(json.loads, index.read_text().splitlines()):
        with np.load(tmp_path / row["path"]) as arrays:
            original[row["path"]] = {key: arrays[key].copy() for key in arrays.files}
    export_masks(tmp_path, cache_bytes=0)
    for path, arrays in original.items():
        with np.load(tmp_path / path) as actual:
            assert all(np.array_equal(v, actual[k]) for k, v in arrays.items())
    cache = FragmentCache(16000)
    a = cache.get(tmp_path / "a.npz")
    assert cache.get(tmp_path / "a.npz") is a
    assert not a["probability"].flags.writeable
    cache.get(tmp_path / "b.npz")
    assert cache.bytes <= cache.max_bytes
    assert len(cache.entries) == 1 and cache.hits == 1
    assert cache.get(tmp_path / "a.npz") is not a


def test_duplicate_crop_cannot_inflate_association_support(tmp_path):
    import sqlite3

    from astroseg.cascade.predict import _agreement

    test_reconciliation_does_not_merge_competing_cell(tmp_path)
    with sqlite3.connect(tmp_path / "work.sqlite") as db:
        before = _agreement(db, "a", "b", 0.5)
        db.execute(
            "INSERT INTO fragments SELECT 'duplicate',box_id,path,x0,y0,size,center FROM fragments WHERE id='a'"
        )
        assert _agreement(db, "a", "b", 0.5) == before == (1.0, 48)


def test_invalid_configuration_and_extreme_boxes_fail_before_allocation():
    for values in (
        {"lr": float("nan")},
        {"size": 32.0},
        {"seed": -1},
        {"signal_max": True},
        {"batch_size": "2"},
    ):
        with pytest.raises(ValueError):
            TrainConfig(**values).validate()
    with pytest.raises(ValueError, match="10000"):
        crop_windows([0, 0, 10**15, 10**15], size=32, overlap=8)


def test_vectorized_detection_preserves_points_extents_and_empty_result():
    from astroseg.cascade.predict import decode

    scores = torch.full((1, 1, 8, 8), -20.0)
    scores[0, 0, 2, 3] = 3
    scores[0, 0, 6, 7] = 2
    out = dict(
        center_logits=scores,
        offsets=torch.full((1, 2, 8, 8), 0.25),
        extents=torch.ones(1, 4, 8, 8),
    )
    rows = list(decode(out))
    assert [r["target_xy"] for r in rows] == [[13.0, 9.0], [29.0, 25.0]]
    assert rows[0]["xyxy"] == [9.0, 5.0, 17.0, 13.0]
    assert list(decode(out, threshold=0.999)) == []


def test_training_reuses_bounded_readers_and_closes_handles(data, monkeypatch):
    import astroseg.cascade.data as module

    opened = []
    original = module.Reader

    def reader(*args, **kwargs):
        instance = original(*args, **kwargs)
        opened.append(instance)
        return instance

    monkeypatch.setattr(module, "Reader", reader)
    with Examples(data, "segmenter", size=32, overlap=8, margin=0) as dataset:
        for i in range(8):
            dataset[i]
        assert len(opened) == 1
        assert len(opened[0].reader.handles) <= 3
        assert not dataset.__getstate__()["_readers"]
    assert not opened[0].reader.handles
