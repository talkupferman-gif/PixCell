from __future__ import annotations
import argparse
import json
import sys
import traceback
from pathlib import Path


def run(job_dir):
    cfg = json.loads((job_dir / "config.json").read_text())
    root = Path(cfg.get("astroseg_path") or "")
    if (root / "src").is_dir():
        sys.path.insert(0, str(root / "src"))
    from astroseg.volume_predict import predict_stack
    from astroseg.volume_io import StackManifest

    manifest = cfg.get("manifest_json")
    if not manifest or not Path(manifest).is_file():
        raise ValueError("A reviewed AstroSeg manifest_json is required")
    stack = StackManifest.load(manifest)
    if stack.data["stack_id"] != cfg["stack_id"]:
        raise ValueError("Manifest stack_id does not match target stack")
    if cfg.get("scope") == "work_regions":
        from astroseg.volume_regions import predict_regions

        regions = predict_regions(
            cfg["checkpoint_path"],
            manifest,
            cfg["regions"],
            job_dir / "output",
            calibration=cfg.get("calibration"),
        )
        (job_dir / "result.json").write_text(
            json.dumps(
                {
                    "kind": "predict_regions",
                    "stack_id": cfg["stack_id"],
                    "model_id": cfg["model_id"],
                    "paths": [r["path"] for r in regions],
                }
            )
        )
        return
    report = predict_stack(
        cfg["checkpoint_path"],
        manifest,
        str(job_dir / "output"),
        calibration=cfg.get("calibration"),
    )
    (job_dir / "result.json").write_text(
        json.dumps(
            {
                "kind": "predict",
                "stack_id": cfg["stack_id"],
                "model_id": cfg["model_id"],
                "path": str(Path(report).parent / "cells.zarr"),
                "format": "astroseg-zarr",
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
