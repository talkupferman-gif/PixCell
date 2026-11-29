"""CPU export of immutable, explicitly split snapshots into an AstroSeg dataset."""

import argparse, json, sys, traceback
from pathlib import Path


def run(job_dir):
    cfg = json.loads((job_dir / "config.json").read_text())
    root = Path(cfg["astroseg_path"])
    if (root / "src").is_dir():
        sys.path.insert(0, str(root / "src"))
    from astroseg.volume_io import StackManifest, load_dataset, atomic_json
    from annotator_platform.export.astroseg_export import export_snapshot_to_astroseg

    output = job_dir / "output"
    output.mkdir(exist_ok=True)
    manifests = []
    seen = set()
    donors = {}
    # Validate all split assignments before writing any annotation artifacts.
    sources = []
    for item in cfg["items"]:
        stack = StackManifest.load(item["manifest_json"])
        if stack.data["stack_id"] in seen:
            raise ValueError(
                "Select one snapshot per source stack; overlapping regions do not make separate datasets"
            )
        seen.add(stack.data["stack_id"])
        if item["split"] not in {"train", "val", "test"}:
            raise ValueError("Invalid split")
        previous = donors.setdefault(stack.data["donor_id"], item["split"])
        if previous != item["split"]:
            raise ValueError("Donor leakage")
        sources.append((item, stack))
    if "train" not in donors.values() or "val" not in donors.values():
        raise ValueError("Independent training and validation donors required")
    for number, (item, stack) in enumerate(sources):
        folder = output / f"stack_{number:04d}"
        folder.mkdir()
        annotations = export_snapshot_to_astroseg(
            Path(item["snapshot_path"]),
            folder / "annotations.zarr",
            stack.shape,
            {p["plane_id"]: i for i, p in enumerate(stack.data["planes"])},
        )
        data = {
            **stack.data,
            "split": item["split"],
            "annotations": str(annotations.resolve()),
            "planes": [
                {**p, "path": str(stack.resolve(p["path"])) if p["path"] else None}
                for p in stack.data["planes"]
            ],
        }
        if data.get("stain_matrix"):
            data["stain_matrix"] = str(stack.resolve(data["stain_matrix"]))
        atomic_json(folder / "stack.json", data)
        manifests.append(str((folder / "stack.json").resolve()))
    atomic_json(output / "dataset.json", {"schema_version": 1, "stacks": manifests})
    load_dataset(output / "dataset.json")
    (job_dir / "result.json").write_text(
        json.dumps(
            {
                "kind": "dataset",
                "dataset_json": str((output / "dataset.json").resolve()),
            }
        )
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--job-dir", required=True)
    p.add_argument("--config", default="config.json")
    a = p.parse_args()
    folder = Path(a.job_dir).resolve()
    try:
        run(folder)
    except Exception:
        (folder / "error").write_text(traceback.format_exc())
        return 1
    (folder / "done").write_text("validated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
