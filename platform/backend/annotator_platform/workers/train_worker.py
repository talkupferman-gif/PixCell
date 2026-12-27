from __future__ import annotations
import argparse
import json
import sys
import traceback
from pathlib import Path


def run(job_dir):
    config = json.loads((job_dir / "config.json").read_text())
    (job_dir / "progress.json").write_text(
        json.dumps(
            {
                "phase": "training",
                "fraction": 0.05,
                "epochs": int(config.get("epochs") or 0) or None,
            }
        ),
        encoding="utf-8",
    )
    root = Path(config.get("astroseg_path") or "")
    if (root / "src").is_dir():
        sys.path.insert(0, str(root / "src"))
    from astroseg.volume_train import VolumeConfig, train_volume, load_volume_model
    from astroseg.volume_io import load_dataset, Annotations
    import torch

    if config.get("require_cuda") and not torch.cuda.is_available():
        raise RuntimeError("Slurm training requested a GPU, but PyTorch cannot use CUDA")

    dataset = config.get("dataset_json")
    if not dataset or not Path(dataset).is_file():
        raise ValueError(
            "A prepared, donor-split AstroSeg dataset_json is required; a snapshot alone is not a training dataset"
        )
    stacks = load_dataset(dataset)
    expected = str(Path(config["snapshot_path"]).resolve())
    train_stacks = [s for s in stacks if s.data["split"] == "train"]
    if not train_stacks:
        raise ValueError("Training donors missing")
    if not any(
        str(
            Path(
                Annotations(s.resolve(s.data["annotations"]), s.shape)
                .root.attrs.get("provenance", {})
                .get("snapshot", "")
            ).resolve()
        )
        == expected
        for s in train_stacks
    ):
        raise ValueError(
            "Training dataset provenance does not reference the selected frozen snapshot"
        )
    cfg = VolumeConfig(
        mode=config.get("mode", "2.5d"),
        window=1 if config.get("mode") == "2d" else 5,
        epochs=config.get("epochs", 100),
        batch_size=config.get("batch_size", 1),
        lr=config.get("learning_rate", 0.0003),
        seed=config.get("seed", 0),
        width=config.get("width", 24),
        queries=config.get("queries", 32),
        patch_size=config.get("patch_size", 128),
        consistency_weight=config.get("consistency_weight", 0.1)
        if config.get("semi_supervised") in {"consistency", "both"}
        else 0.0,
        pseudo_label_weight=config.get("pseudo_label_weight", 0.25)
        if config.get("semi_supervised") in {"pseudo_label", "both"}
        else 0.0,
        teacher_confidence=config.get("teacher_confidence", 0.9),
    )
    checkpoint = train_volume(
        dataset,
        str(job_dir / "output"),
        cfg,
        config.get("criteria"),
        init_from=config.get("init_from"),
        unlabeled_dataset=config.get("unlabeled_dataset"),
    )
    load_volume_model(checkpoint, torch.device("cpu"))
    (job_dir / "progress.json").write_text(
        json.dumps({"phase": "completed", "fraction": 1.0}),
        encoding="utf-8",
    )
    (job_dir / "result.json").write_text(
        json.dumps(
            {
                "kind": "train",
                "checkpoint": str(Path(checkpoint).resolve()),
                "name": config.get("name", "AstroSeg"),
                "snapshot_id": config.get("snapshot_id"),
                "architecture": cfg.mode,
            }
        )
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-dir", required=True)
    parser.add_argument("--config", default="config.json")
    args = parser.parse_args()
    job_dir = Path(args.job_dir).resolve()
    try:
        run(job_dir)
    except Exception:
        message = traceback.format_exc()
        (job_dir / "error").write_text(message)
        print(message, file=sys.stderr)
        return 1
    (job_dir / "done").write_text("validated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
