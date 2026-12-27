"""Runs training/inference outside the API process through the existing scheduler."""

import argparse
import json
import sys
import traceback
from pathlib import Path


def run(job_dir):
    job_dir = Path(job_dir)
    c = json.loads((job_dir / "config.json").read_text())
    root = Path(c.get("astroseg_path", ""))
    if (root / "src").is_dir():
        sys.path.insert(0, str(root / "src"))
    import torch

    from astroseg.cascade.predict import (
        detect,
        reconcile,
        segment_boxes,
    )
    from astroseg.cascade.predict import (
        run as pipeline,
    )
    from astroseg.cascade.train import TrainConfig, load_model, train

    if c.get("require_cuda") and not torch.cuda.is_available():
        raise RuntimeError("Requested GPU is unavailable to PyTorch")
    action, cfg = c["action"], c.get("config", {})
    out = job_dir / "output"
    epochs = cfg.get("epochs")
    (job_dir / "progress.json").write_text(
        json.dumps(
            {
                "phase": action,
                "fraction": 0.05,
                "epochs": int(epochs) if epochs else None,
            }
        ),
        encoding="utf-8",
    )
    if action.startswith("train_"):
        stage = action.removeprefix("train_")
        config = TrainConfig(**{**cfg, "stage": stage})
        checkpoint = train(
            c["dataset"], out, config, init_from=c.get("init_from_model_checkpoint")
        )
        load_model(checkpoint, "cpu", stage)
        result = dict(
            kind="train",
            checkpoint=str(checkpoint.resolve()),
            architecture="cascade_" + stage,
            name="Cascade " + stage,
        )
    else:
        if action == "detect":
            result_path = detect(c["detector_checkpoint"], c["manifest"], out, **cfg)
        elif action == "segment":
            out.mkdir(parents=True, exist_ok=True)
            labels = json.loads(Path(c["annotations"]).read_text())
            stack = json.loads(Path(c["manifest"]).read_text())
            ids = {p["plane_id"]: i for i, p in enumerate(stack["planes"])}
            with (out / "input_boxes.jsonl").open("w") as f:
                for box in labels["boxes"]:
                    if box["grade"] in {3, 4, 5}:
                        f.write(
                            json.dumps({**box, "plane_index": ids[box["plane_id"]]})
                            + "\n"
                        )
            segment_boxes(
                c["segmenter_checkpoint"],
                c["manifest"],
                out / "input_boxes.jsonl",
                out / "segmentation",
                **cfg,
            )
            result_path = reconcile(out / "segmentation")
        else:
            result_path = pipeline(
                c["detector_checkpoint"],
                c["segmenter_checkpoint"],
                c["manifest"],
                out,
                **cfg,
            )
        result = dict(
            kind="cascade_predict",
            action=action,
            path=str(result_path.resolve()),
            stack_id=c["stack_id"],
        )
    (job_dir / "progress.json").write_text(
        json.dumps({"phase": "completed", "fraction": 1.0}),
        encoding="utf-8",
    )
    (job_dir / "result.json").write_text(json.dumps(result))
    (job_dir / "done").write_text("validated")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-dir", required=True)
    args = parser.parse_args()
    try:
        run(args.job_dir)
    except Exception:
        message = traceback.format_exc()
        (Path(args.job_dir) / "error").write_text(message)
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
