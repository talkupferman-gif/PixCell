import json
import numpy as np
from PIL import Image


def test_real_export_and_loader(tmp_path):
    from annotator_platform.export.astroseg_export import export_snapshot_to_astroseg
    import zarr

    snap = tmp_path / "snapshot"
    (snap / "masks").mkdir(parents=True)
    mask = np.ones((8, 8), np.uint8) * 255
    np.save(snap / "masks" / "one.npy", (mask > 0).astype(np.uint8))
    (snap / "snapshot.json").write_text(
        json.dumps(
            {
                "coverage": [],
                "cells": [
                    {
                        "stable_id": "one",
                        "grade": 5,
                        "soma_status": "unknown",
                        "planes": [
                            {"plane_id": "p", "x": 3, "y": 4, "mask": "one.npy"}
                        ],
                    }
                ],
            }
        )
    )
    out = export_snapshot_to_astroseg(
        snap, tmp_path / "labels.zarr", (1, 32, 32), {"p": 0}
    )
    root = zarr.open_group(str(out), "r")
    assert root["cells"]["0"].attrs["grade"] == 5
    assert root["valid"][0, 4:12, 3:11].all()
    assert not root["valid"][0, 0, 0]
    from astroseg.volume_io import Annotations

    labels = Annotations(out, (1, 32, 32))
    assert labels.cells[0].attrs["cell_id"] == "one"
