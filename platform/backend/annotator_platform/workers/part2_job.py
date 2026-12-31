"""Part-2 Cellpose-SAM train and segment worker."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))


def write_progress(directory: Path, **payload) -> None:
    path = directory / "progress.json"
    tmp = directory / "progress.json.tmp"
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def _maybe_reexec(config: dict) -> None:
    runtime = config.get("runtime") or ""
    if not runtime:
        return
    executable = Path(runtime) / "env" / "bin" / "python"
    if executable.is_file() and Path(sys.prefix).resolve() != (Path(runtime) / "env").resolve():
        os.execv(str(executable), [str(executable), *sys.argv])


def _load_adapter():
    import importlib.util

    candidates = [
        ROOT.parent / "astroseg" / "src" / "astroseg" / "part2" / "cellpose_sam.py",
        ROOT / "astroseg" / "src" / "astroseg" / "part2" / "cellpose_sam.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("pixcell_part2_cellpose_sam", path)
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)
            return module
    raise FileNotFoundError("Part-2 Cellpose-SAM adapter is missing")


def _center_image(cell_path: Path) -> Path:
    meta = json.loads((cell_path / "meta.json").read_text(encoding="utf-8"))
    rel = (meta.get("planes") or {}).get("000")
    if not rel:
        raise FileNotFoundError("center plane missing")
    return cell_path / rel


def _center_mask(cell_path: Path) -> Path:
    from annotator_platform.services.cell_export import mask_file

    meta = json.loads((cell_path / "meta.json").read_text(encoding="utf-8"))
    return mask_file(cell_path, meta, "000")


def run_segment(directory: Path, config: dict) -> dict:
    adapter = _load_adapter()
    output = directory / "output"
    proposals = output / "proposals"
    proposals.mkdir(parents=True, exist_ok=True)
    cells = config.get("cells") or []
    done = 0
    for cell in cells:
        folder = Path(cell["path"])
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        planes = meta.get("planes") or {}
        if not planes:
            raise FileNotFoundError("cell planes missing")
        dest = proposals / cell["id"]
        dest.mkdir(parents=True, exist_ok=True)
        for plane, rel in planes.items():
            image = adapter.load_crop(folder / rel)
            mask = adapter.segment_crop(image, checkpoint=config.get("checkpoint"))
            np.save(dest / f"{plane}.npy", (np.asarray(mask) > 0).astype(np.uint8))
        done += 1
        write_progress(directory, phase="segmenting", fraction=done / max(1, len(cells)), cells_done=done)
    result = dict(kind="part2_predict", cells=done, architecture="cellpose-sam")
    (directory / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (directory / "done").write_text("ok", encoding="utf-8")
    return result


def run_train(directory: Path, config: dict) -> dict:
    adapter = _load_adapter()
    snapshot = config.get("snapshot") or {}
    records = snapshot.get("cells") or []
    train_pairs = []
    val_records = []
    for row in records:
        folder = Path(row["path"])
        image = adapter.load_crop(_center_image(folder))
        mask_path = _center_mask(folder)
        if not mask_path.is_file():
            continue
        truth = np.load(mask_path, allow_pickle=False) > 0
        if row.get("split") == "val":
            val_records.append((image, truth, folder))
        else:
            train_pairs.append((image, truth.astype(np.uint8)))
    write_progress(directory, phase="training", fraction=0.2)
    checkpoint = adapter.train_from_pairs(
        train_pairs,
        directory / "output",
        parent=config.get("checkpoint"),
        epochs=int(config.get("epochs") or 3),
        learning_rate=float(config.get("lr") or 1e-5),
        seed=int(config.get("seed") or 27),
    )
    ious = []
    dices = []
    eval_rows = val_records or [(img, truth, None) for img, truth in train_pairs]
    for image, truth, _folder in eval_rows:
        pred = adapter.segment_crop(image, checkpoint=checkpoint)
        iou, dice = adapter.iou_dice(pred, truth)
        ious.append(iou)
        dices.append(dice)
    metrics = dict(
        dataset_type="real-tissue",
        iou=float(np.mean(ious) if ious else 0.0),
        dice=float(np.mean(dices) if dices else 0.0),
        n_train=len(train_pairs),
        n_val=len(val_records),
        split_basis=snapshot.get("split_basis"),
        donor_split_verified=bool(snapshot.get("donor_split_verified")),
        seed=int(config.get("seed") or 27),
        stub=bool(adapter.stub_enabled()),
    )
    result = dict(
        kind="train",
        name=config.get("name") or "part2",
        architecture="cellpose-sam",
        checkpoint=str(checkpoint),
        metrics=metrics,
    )
    (directory / "output").mkdir(exist_ok=True)
    (directory / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (directory / "summary.json").write_text(
        json.dumps(
            dict(
                architecture="cellpose-sam",
                metrics=metrics,
                checkpoint=str(checkpoint),
                name_hint=config.get("name"),
                train_label=config.get("train_label"),
                hyperparameters=config.get("hyperparameters"),
            ),
            indent=2,
        ),
        encoding="utf-8",
    )
    (directory / "done").write_text("ok", encoding="utf-8")
    write_progress(directory, phase="completed", fraction=1.0)
    return result


def run(directory: Path) -> None:
    directory = Path(directory)
    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    _maybe_reexec(config)
    if config.get("force_cpu"):
        os.environ["PIXCELL_FORCE_CPU"] = "1"
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    action = config.get("action")
    try:
        if action == "part2_segment":
            run_segment(directory, config)
        elif action == "part2_train":
            run_train(directory, config)
        else:
            raise ValueError(f"Unknown Part-2 action {action}")
    except Exception:
        (directory / "error").write_text(traceback.format_exc(), encoding="utf-8")
        raise


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-dir", default=".")
    args = parser.parse_args()
    run(Path(args.job_dir).resolve())


if __name__ == "__main__":
    main()
