"""Versioned positive-only pseudo-label datasets with teacher provenance."""

from pathlib import Path
import numpy as np
from .volume_io import load_dataset, file_digest, atomic_json, zarr_module
from .volume_train import load_volume_model


def generate_pseudolabels(
    checkpoint, dataset, output, confidence=0.9, calibration=None
):
    import torch
    from .volume_predict import predict_stack

    if not 0.5 < confidence < 1:
        raise ValueError("Pseudo-label confidence must be in (.5,1)")
    _, state, cfg = load_volume_model(checkpoint, torch.device("cpu"))
    stacks = load_dataset(dataset)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    manifests = []
    counts = {}
    for number, stack in enumerate(stacks):
        if (
            stack.data["split"] != "train"
            or stack.data["donor_id"] not in state["training_donors"]
        ):
            raise ValueError("Pseudo-labels are restricted to declared training donors")
        work = output / f"stack_{number:04d}"
        options = {"tile_size": cfg.patch_size, "overlap": min(32, cfg.patch_size // 4)}
        if calibration:
            import json

            contract = json.loads(Path(calibration).read_text())["inference_contract"]
            options.update(
                {k: contract[k] for k in ("tile_size", "overlap", "threshold")}
            )
        predict_stack(checkpoint, stack.path, work, calibration=calibration, **options)
        prediction = zarr_module().open_group(str(work / "cells.zarr"), "r")
        labels = zarr_module().open_group(str(work / "pseudo.zarr"), "w-")
        labels.attrs.update(dict(prediction.attrs))
        labels.attrs.update(
            complete=False,
            origin="pseudo",
            teacher_sha256=file_digest(checkpoint),
            confidence_threshold=confidence,
            positive_only=True,
            loss_scale=0.25,
        )
        valid = labels.create_dataset(
            "valid",
            shape=stack.shape,
            chunks=(1, 256, 256),
            dtype="bool",
            fill_value=False,
        )
        labels.create_dataset(
            "uncertain",
            shape=stack.shape,
            chunks=(1, 256, 256),
            dtype="bool",
            fill_value=False,
        )
        cells = labels.create_group("cells")
        count = 0
        from .volume_io import Annotations

        human = (
            Annotations(stack.resolve(stack.data["annotations"]), stack.shape)
            if stack.data.get("annotations")
            else None
        )
        for cell in prediction["cells"].values():
            if cell.attrs.get("confidence", 0) < confidence or cell.attrs.get(
                "uncertain", True
            ):
                continue
            z0, y, x = cell.attrs["bbox_zyx"]
            group = cells.create_group(str(count))
            group.attrs.update(dict(cell.attrs))
            group.attrs.update(
                grade=0,
                supervision_grade=4,
                origin="pseudo",
                human_reviewed=False,
                soma_known=False,
            )
            dest = group.create_dataset(
                "mask",
                shape=cell["mask"].shape,
                chunks=cell["mask"].chunks,
                dtype="bool",
                fill_value=False,
            )
            supported_voxels = 0
            for zi in range(dest.shape[0]):
                for top in range(0, dest.shape[1], 256):
                    for left in range(0, dest.shape[2], 256):
                        mask = np.asarray(
                            cell["mask"][zi, top : top + 256, left : left + 256]
                        )
                        if human:
                            target = human.crop([z0 + zi], y + top, x + left, 256)
                            mask &= ~(
                                target["human_occupied"][
                                    0, : mask.shape[0], : mask.shape[1]
                                ]
                                | target["uncertain"][
                                    0, : mask.shape[0], : mask.shape[1]
                                ]
                            )
                        dest[
                            zi, top : top + mask.shape[0], left : left + mask.shape[1]
                        ] = mask
                        supported_voxels += int(mask.sum())
                        valid[
                            z0 + zi,
                            y + top : y + top + mask.shape[0],
                            x + left : x + left + mask.shape[1],
                        ] |= mask
            if supported_voxels:
                count += 1
            else:
                del cells[str(count)]
        labels.attrs["complete"] = True
        counts[stack.data["stack_id"]] = count
        data = {
            **stack.data,
            "annotations": str((work / "pseudo.zarr").resolve()),
            "planes": [
                {**p, "path": str(stack.resolve(p["path"])) if p["path"] else None}
                for p in stack.data["planes"]
            ],
        }
        if data.get("stain_matrix"):
            data["stain_matrix"] = str(stack.resolve(data["stain_matrix"]))
        atomic_json(work / "pseudo-stack.json", data)
        manifests.append(str((work / "pseudo-stack.json").resolve()))
    atomic_json(output / "dataset.json", {"schema_version": 1, "stacks": manifests})
    atomic_json(
        output / "provenance.json",
        {
            "teacher_sha256": file_digest(checkpoint),
            "counts": counts,
            "human_reviewed": False,
            "note": "Zero labels is a valid outcome; lower-confidence areas never become background.",
        },
    )
    return output / "dataset.json"
