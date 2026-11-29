"""Read-only acquisition inspection; writes reports and a bounded aligned sample."""

from __future__ import annotations

import os
import platform
import shutil
import time
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from skimage.registration import phase_cross_correlation

from .volume_io import StackManifest, StackReader, atomic_json, zarr_module


def inspect_stack(manifest, output, x=None, y=None, size=256):
    stack = StackManifest.load(manifest)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    z, h, w = stack.shape
    x = max(0, (w - size) // 2) if x is None else x
    y = max(0, (h - size) // 2) if y is None else y
    report = {
        "schema_version": 1,
        "stack_id": stack.data["stack_id"],
        "fingerprint": stack.fingerprint(),
        "shape_zyx": list(stack.shape),
        "pixel_size_um": stack.data["pixel_size_um"],
        "z_um": stack.z.tolist(),
        "stain": stack.data.get("stain", "unconfirmed"),
        "counterstain": stack.data.get("counterstain", "unconfirmed"),
        "depth_mode": stack.data["depth_mode"],
        "depth_review": stack.data.get("depth_review"),
        "planes": [],
        "warnings": [],
        "release_gates": {
            "acquisition_expert_review": False,
            "annotation_round_trip": False,
            "human_accuracy": False,
        },
    }
    root = zarr_module().open_group(str(output / "sample.zarr"), mode="w")
    rgb_out = root.create_dataset(
        "rgb", shape=(z, size, size, 3), chunks=(1, size, size, 3), dtype="f4"
    )
    valid_out = root.create_dataset(
        "valid", shape=(z, size, size), chunks=(1, size, size), dtype="bool"
    )
    root.attrs.update(
        origin_xy=[x, y],
        pixel_size_um=stack.data["pixel_size_um"],
        z_um=stack.z.tolist(),
        stack_fingerprint=stack.fingerprint(),
        frame="reference",
        quantitative=True,
    )
    reference = None
    read_bytes, elapsed = 0, 0.0
    with StackReader(stack) as reader:
        for index, plane in enumerate(stack.data["planes"]):
            start = time.perf_counter()
            rgb, valid = reader.read(index, x, y, size)
            elapsed += time.perf_counter() - start
            read_bytes += rgb.nbytes
            rgb_out[index], valid_out[index] = rgb, valid
            entry = {
                "plane_id": plane["plane_id"],
                "z_um": plane["z_um"],
                "missing": plane["path"] is None,
                "translation_xy": plane.get("translation_xy", [0, 0]),
                "valid_fraction": float(valid.mean()),
            }
            if valid.any():
                grey = rgb.mean(-1)
                entry["focus_laplacian_variance"] = float(
                    ndi.laplace(grey)[valid].var()
                )
                if reference is None:
                    reference = grey
                elif grey.std() > 1e-6 and reference.std() > 1e-6:
                    shift, error, _ = phase_cross_correlation(
                        reference, grey, upsample_factor=10, normalization=None
                    )
                    entry["suggested_additional_translation_xy"] = [
                        -float(shift[1]),
                        -float(shift[0]),
                    ]
                    entry["registration_error"] = float(error)
                handle = reader.handles[index]
                if hasattr(handle, "properties"):
                    entry["scanner"] = {
                        key: str(value)
                        for key, value in handle.properties.items()
                        if any(
                            term in key.lower()
                            for term in (
                                "mpp",
                                "objective",
                                "vendor",
                                "focus",
                                "z-offset",
                            )
                        )
                    }
                    entry["pyramid_levels_are_not_depth"] = list(
                        handle.level_dimensions
                    )
                    scanner_x, scanner_y = (
                        handle.properties.get("openslide.mpp-x"),
                        handle.properties.get("openslide.mpp-y"),
                    )
                    if (
                        scanner_x
                        and scanner_y
                        and not np.allclose(
                            [float(scanner_x), float(scanner_y)],
                            stack.data["pixel_size_um"],
                            rtol=0.02,
                        )
                    ):
                        report["warnings"].append(
                            f"{plane['plane_id']}: scanner pixel spacing disagrees with manifest"
                        )
            report["planes"].append(entry)
    if stack.data["depth_mode"] != "optical_3d" or not stack.data.get("depth_review"):
        report["warnings"].append(
            "Physical 3D measurements are not approved: expert review must establish optical depth localization, not merely multiple focus settings."
        )
    gaps = np.diff(stack.z)
    if len(gaps) and not np.allclose(gaps, np.median(gaps), rtol=0.05):
        report["warnings"].append(
            "Nonuniform z spacing; positions must be retained explicitly."
        )
    if any(p["path"] is None for p in stack.data["planes"]):
        report["warnings"].append(
            "Missing planes are masked; reconstruction must not bridge them automatically."
        )
    import torch

    hardware = {
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "cuda_available": torch.cuda.is_available(),
        "gpus": [],
        "free_output_bytes": shutil.disk_usage(output).free,
        "sample_decode_MB_s": read_bytes / max(elapsed, 1e-9) / 1e6,
        "sample_read_seconds": elapsed,
        "scheduler_commands": {
            name: shutil.which(name) for name in ("sbatch", "srun", "qsub")
        },
    }
    for i in range(torch.cuda.device_count()):
        prop = torch.cuda.get_device_properties(i)
        hardware["gpus"].append({"name": prop.name, "memory_bytes": prop.total_memory})
    try:
        import psutil

        hardware["host_ram_bytes"] = psutil.virtual_memory().total
    except ImportError:
        hardware["host_ram_bytes"] = None
    report["hardware"] = hardware
    report["note"] = (
        "Focus and translation estimates are diagnostics, not evidence of axial resolution or automatic approval."
    )
    atomic_json(output / "audit.json", report)
    return output / "audit.json"
