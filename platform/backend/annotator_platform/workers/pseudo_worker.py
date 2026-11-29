import argparse, json, sys, traceback
from pathlib import Path


def run(folder):
    cfg = json.loads((folder / "config.json").read_text())
    source = Path(cfg["astroseg_path"])
    if (source / "src").is_dir():
        sys.path.insert(0, str(source / "src"))
    from astroseg.volume_pseudolabels import generate_pseudolabels

    result = generate_pseudolabels(
        cfg["checkpoint"],
        cfg["dataset_json"],
        folder / "output",
        cfg["confidence"],
        cfg.get("calibration"),
    )
    (folder / "result.json").write_text(
        json.dumps({"kind": "pseudo_labels", "dataset_json": str(result)})
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--job-dir", required=True)
    p.add_argument("--config", default="config.json")
    args = p.parse_args()
    folder = Path(args.job_dir).resolve()
    try:
        run(folder)
    except Exception:
        (folder / "error").write_text(traceback.format_exc())
        return 1
    (folder / "done").write_text("validated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
