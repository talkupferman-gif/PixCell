"""Slurm entry point for registered box detectors."""

import argparse
import hashlib
import json
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

try:
    import openslide
except Exception:  # pragma: no cover - Windows CI without OpenSlide DLLs
    openslide = SimpleNamespace(OpenSlide=None)

# The whole-cell families re-run this script inside their own runtime interpreter,
# which has no installed copy of the platform; resolve it from this release tree.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from box_windows import infer, slide_window, windows

from annotator_platform.services.detector_catalog import WHOLE_CELL, checkpoint_name


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_progress(directory, **payload):
    path = Path(directory) / "progress.json"
    tmp = Path(directory) / "progress.json.tmp"
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def planned_windows(snapshot, split):
    total = 0
    for tile in snapshot:
        if tile.get("split") != split:
            continue
        total += sum(1 for _ in windows(tile["rect"]))
    return total


def reviewed_windows(tile):
    classes = list(tile.get("classes") or [])
    for window in windows(tile["rect"]):
        x, y, w, h = window
        labels = []
        label_classes = []
        clipped = []
        for index, (a, b, c, d) in enumerate(tile["boxes"]):
            if a < x + w and b < y + h and c > x and d > y:
                if a < x or b < y or c > x + w or d > y + h:
                    clipped.append(
                        [max(0, a - x), max(0, b - y), min(w, c - x), min(h, d - y)]
                    )
                    continue
                labels.append([a - x, b - y, c - x, d - y])
                label_classes.append(int(classes[index]) if index < len(classes) else 0)
        yield window, labels, clipped, label_classes


def load_family(family, runtime, checkpoint):
    if family not in WHOLE_CELL:
        raise ValueError(f"Unknown detector family {family!r}")
    from whole_cell import load_detector

    return load_detector(family, runtime, checkpoint)


def run(directory):
    config = json.loads((directory / "config.json").read_text())
    output = directory / "output"
    output.mkdir(exist_ok=True)
    checkpoint = Path(config["checkpoint"])
    sha = digest(checkpoint)
    if config.get("sha256") and sha != config["sha256"]:
        raise ValueError("Registered checkpoint digest changed")
    family = config["family"]
    import os

    if config.get("force_cpu"):
        os.environ["PIXCELL_FORCE_CPU"] = "1"
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    if family in WHOLE_CELL:
        runtime = Path(config["runtime"])
        executable = runtime / "env/bin/python"
        if Path(sys.prefix) != runtime / "env":
            os.execv(executable, [str(executable), __file__, "--job-dir", str(directory)])
    if config.get("require_cuda") and config["action"] == "cellfinder_train":
        import torch

        if not torch.cuda.is_available():
            raise RuntimeError(
                "CUDA is required for detector fine-tuning but is not available on this node"
            )
    detector, revision, preprocessing = load_family(
        family, config["runtime"], checkpoint
    )
    provenance = dict(
        sha256=sha,
        code_revision=revision,
        preprocessing=preprocessing,
        window=1024,
        stride=768,
        scale=1,
        score_floor=0.05,
    )
    (output / "provenance.json").write_text(json.dumps(provenance))
    action = config["action"]
    if action == "register":
        result = dict(
            kind="train",
            architecture=config["family"],
            name=config["name"],
            checkpoint=str(checkpoint),
            metrics=provenance,
        )
    elif action == "cellfinder_detect":
        if config.get("resume_database") and not (output / "boxes.sqlite").exists():
            import sqlite3
            from contextlib import closing

            source = Path(config["resume_database"]).resolve().as_uri() + "?mode=ro"
            with (
                closing(sqlite3.connect(source, uri=True)) as old,
                closing(sqlite3.connect(output / "boxes.sqlite")) as new,
            ):
                old.backup(new)
        def write_detect_progress(done, total):
            fraction = float(done) / float(total) if total else 1.0
            write_progress(
                directory,
                phase="detecting",
                done=int(done),
                total=int(total),
                fraction=fraction,
            )

        write_detect_progress(0, max(1, sum(1 for _t, rect in config["tiles"] for _ in windows(rect))))
        with openslide.OpenSlide(config["slide"]) as slide:
            infer(
                slide,
                detector,
                config["tiles"],
                output / "boxes.sqlite",
                progress_cb=write_detect_progress,
            )
        result = dict(
            kind="cascade_predict", action=action, path=str(output / "boxes.sqlite")
        )
    elif action == "cellfinder_train":
        from box_evaluation import evaluate

        logs = directory / "logs"
        logs.mkdir(exist_ok=True)
        log_file = logs / "train.log"
        epochs = int(config["epochs"])
        train_windows = max(1, planned_windows(config["snapshot"], "train"))
        write_progress(
            directory,
            phase="scoring starting model",
            epoch=0,
            epochs=epochs,
            done=0,
            total=train_windows,
            fraction=0.05,
        )
        baseline = evaluate(detector, config["snapshot"], output / "parent")
        optimizer = detector.optimizer(config["lr"])
        loss = 0.0
        history = []
        augment = bool(config.get("augment", True))
        for epoch in range(epochs):
            count = 0
            seen = 0
            positives = 0
            for tile in config["snapshot"]:
                if tile["split"] != "train":
                    continue
                with openslide.OpenSlide(tile["slide"]) as slide:
                    for window, labels, clipped, label_classes in reviewed_windows(tile):
                        seen += 1
                        if family in WHOLE_CELL and clipped:
                            write_progress(
                                directory,
                                phase=f"epoch {epoch + 1}/{epochs}",
                                epoch=epoch + 1,
                                epochs=epochs,
                                done=seen,
                                total=train_windows,
                                last_loss=float(loss),
                                fraction=0.15 + 0.75 * ((epoch * train_windows + seen) / float(epochs * train_windows)),
                            )
                            continue
                        patch = slide_window(slide, window)
                        use_labels = labels
                        use_classes = label_classes
                        if augment and config.get("augment_flip", True) and (epoch + count) % 2:
                            # Horizontal flip of patch + boxes
                            import numpy as np

                            arr = np.asarray(patch)
                            if arr.ndim >= 2:
                                arr = arr[:, ::-1].copy()
                                w = arr.shape[1]
                                use_labels = [
                                    [w - c, b, w - a, d] for a, b, c, d in labels
                                ]
                                try:
                                    from PIL import Image

                                    patch = Image.fromarray(arr)
                                except Exception:
                                    patch = arr
                        loss = detector.train_step(
                            patch, use_labels, optimizer, clipped, use_classes
                        )
                        count += 1
                        positives += len(labels)
                        write_progress(
                            directory,
                            phase=f"epoch {epoch + 1}/{epochs}",
                            epoch=epoch + 1,
                            epochs=epochs,
                            done=seen,
                            total=train_windows,
                            last_loss=float(loss),
                            fraction=0.15 + 0.75 * ((epoch * train_windows + seen) / float(epochs * train_windows)),
                        )
            if not positives:
                raise ValueError(
                    "No usable positive windows. Include reviewed cells with space around their boxes."
                )
            line = f"epoch={epoch + 1} windows={count} last_loss={loss:.6f}"
            print(line, flush=True)
            history.append(dict(epoch=epoch + 1, windows=count, loss=float(loss)))
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        child = output / checkpoint_name(family)
        detector.save(child)
        del optimizer, detector
        write_progress(
            directory,
            phase="final check",
            epoch=epochs,
            epochs=epochs,
            done=train_windows,
            total=train_windows,
            last_loss=float(loss),
            fraction=0.95,
        )
        reloaded, _, _ = load_family(family, config["runtime"], child)
        evaluated = evaluate(reloaded, config["snapshot"], output / "child")
        metrics = {
            **provenance,
            "sha256": digest(child),
            "training_job": directory.name,
            "dataset_id": config.get("dataset_id"),
            "parent_validation": baseline,
            "validation": evaluated,
            "dataset_type": "synthetic",
            "history": history,
        }
        summary = dict(
            architecture=family,
            metrics=metrics,
            checkpoint=str(child),
            name_hint=config.get("name"),
            train_label=config.get("train_label"),
            hyperparameters=config.get("hyperparameters"),
        )
        (directory / "summary.json").write_text(json.dumps(summary, indent=2))
        result = dict(
            kind="train",
            architecture=family,
            name=config["name"],
            parent_model_id=config["model_id"],
            checkpoint=str(child),
            metrics=metrics,
        )
    else:
        raise ValueError("Unknown box detector action")
    (directory / "result.json").write_text(json.dumps(result))
    (directory / "done").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-dir", type=Path, required=True)
    directory = parser.parse_args().job_dir.resolve()
    try:
        run(directory)
    except Exception:
        (directory / "error").write_text(traceback.format_exc())
        raise
