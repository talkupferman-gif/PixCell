"""Create local synthetic fixtures (not biological training data)."""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def create(root, size=96):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    for split in ("train", "val", "test"):
        folder = root / split
        folder.mkdir(exist_ok=True)
        planes = []
        masks = []
        for z in range(3):
            mask = Image.new("L", (size, size))
            d = ImageDraw.Draw(mask)
            d.ellipse(
                (size // 2 - 5, size // 2 - 5, size // 2 + 5, size // 2 + 5), fill=255
            )
            d.line(
                [
                    (12, size // 2 - z * 2),
                    (size // 2, size // 2),
                    (size - 12, 18 + z * 2),
                ],
                fill=255,
                width=2,
            )
            np.save(folder / f"mask{z}.npy", (np.array(mask) > 0).astype(np.uint8))
            image = np.full((size, size, 3), 230, np.uint8)
            image[np.array(mask) > 0] = [60, 80, 100]
            # Distractor is present in the image and absent from this target's mask.
            image[10:16, 10:16] = [50, 70, 90]
            np.save(folder / f"plane{z}.npy", image)
            planes.append(dict(plane_id=f"p{z}", path=f"plane{z}.npy", z_um=None))
            masks.append(
                dict(
                    plane_id=f"p{z}",
                    origin_xy=[0, 0],
                    mask_path=f"mask{z}.npy",
                    complete=True,
                )
            )
        stack = dict(
            format="astroseg-cascade-stack",
            schema_version=1,
            stack_id=split,
            dimensions_xy=[size, size],
            pixel_size_um=None,
            order_confirmed=True,
            alignment_reviewed=True,
            depth_mode="unverified",
            planes=planes,
        )
        ann = dict(
            schema_version=1,
            stack_id=split,
            boxes=[
                dict(
                    id=f"b{z}",
                    cell_id="target",
                    plane_id=f"p{z}",
                    xyxy=[10, 10, size - 10, size - 10],
                    target_xy=[size // 2, size // 2],
                    grade=5,
                )
                for z in range(3)
            ],
            cells=[dict(cell_id="target", grade=5, planes=masks)],
            coverage=[
                dict(
                    plane_id=f"p{z}", kind="detector_complete", xyxy=[0, 0, size, size]
                )
                for z in range(3)
            ],
        )
        (folder / "stack.json").write_text(json.dumps(stack))
        (folder / "annotations.json").write_text(json.dumps(ann))
        entries.append(
            dict(
                manifest=f"{split}/stack.json",
                annotations=f"{split}/annotations.json",
                donor_id="synthetic_" + split,
                split=split,
            )
        )
    (root / "dataset.json").write_text(
        json.dumps(
            dict(format="astroseg-cascade-dataset", schema_version=1, stacks=entries),
            indent=2,
        )
    )
    return root / "dataset.json"


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output")
    args = p.parse_args()
    print(create(args.output))
