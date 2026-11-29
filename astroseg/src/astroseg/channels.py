"""Shared fluorescence-like RGB contract for brightfield and true fluorescence.

Channel packing (always ``H×W×3`` float in ``[0, 1]``):

* R = GFAP / DAB (astrocyte structural marker)
* G = GFP / auxiliary (or zeros when absent)
* B = DAPI / hematoxylin (nuclei)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import tifffile

from .stains import LITERATURE_STAINS, apply_colour_deconvolution, designate_stains


@dataclass(frozen=True)
class FluoIndices:
    """0-based channel indices into a channel-first fluorescence stack."""

    gfap: int = 0
    auxiliary: int = 1
    dapi: int = 2


# Default for Astrocytes_Photos-style ``(4,H,W)`` stacks: ch0–2 fluorescence, ch3 transmitted.
DEFAULT_FLUO_INDICES = FluoIndices(gfap=0, auxiliary=1, dapi=2)


def percentile_normalize_plane(plane: np.ndarray, low: float = 1.0, high: float = 99.8,
                               min_od_range: float = 0.0) -> np.ndarray:
    """Normalize one 2D plane to ``[0, 1]`` with robust percentiles and a noise floor."""
    values = np.asarray(plane, dtype=np.float32)
    lo, hi = np.percentile(values, (low, high))

    # If the signal range is smaller than the physical noise floor, do not amplify it.
    # Return a black plane instead.
    if hi <= lo or (hi - lo) < min_od_range:
        return np.zeros_like(values, dtype=np.float32)

    return np.clip((values - lo) / (hi - lo), 0, 1).astype(np.float32)

def pack_planes(gfap: np.ndarray, auxiliary: np.ndarray | None, dapi: np.ndarray) -> np.ndarray:
    """Stack GFAP / aux / DAPI as an ``H×W×3`` fluorescence-like RGB image in ``[0, 1]``."""
    gfap_n = percentile_normalize_plane(gfap)
    dapi_n = percentile_normalize_plane(dapi)
    if auxiliary is None:
        aux_n = np.zeros_like(gfap_n, dtype=np.float32)
    else:
        aux_n = percentile_normalize_plane(auxiliary)
    if gfap_n.shape != dapi_n.shape or gfap_n.shape != aux_n.shape:
        raise ValueError("GFAP, auxiliary, and DAPI planes must share spatial shape")
    return np.stack((gfap_n, aux_n, dapi_n), axis=-1).astype(np.float32)


def _as_channel_first(array: np.ndarray) -> np.ndarray:
    array = np.asarray(array)
    if array.ndim == 2:
        return array[None]
    if array.ndim != 3:
        raise ValueError(f"Expected 2D or 3D image; got {array.shape}")
    # Channel-first if leading axis is small; channel-last if trailing axis is small.
    if array.shape[0] <= 8 and array.shape[0] < min(array.shape[-2:]):
        return array
    if array.shape[-1] <= 8 and array.shape[-1] < min(array.shape[:2]):
        return np.moveaxis(array, -1, 0)
    return array


def detect_transmitted_channel(stack: np.ndarray) -> int | None:
    """Heuristic: transmitted-light plane has the highest mean intensity."""
    stack = _as_channel_first(stack)
    if stack.shape[0] < 4:
        return None
    means = stack.reshape(stack.shape[0], -1).mean(axis=1)
    return int(np.argmax(means))


def fluorescence_stack_to_rgb(
    stack: np.ndarray,
    indices: FluoIndices = DEFAULT_FLUO_INDICES,
    drop_transmitted: bool = True,
) -> np.ndarray:
    """Convert a channel-first fluorescence TIFF into packed GFAP/aux/DAPI RGB."""
    stack = _as_channel_first(stack).astype(np.float32, copy=False)
    channels = list(range(stack.shape[0]))
    transmitted: int | None = None
    if drop_transmitted and stack.shape[0] >= 4:
        transmitted = detect_transmitted_channel(stack)
        if transmitted is not None:
            channels = [c for c in channels if c != transmitted]

    requested = (indices.gfap, indices.auxiliary, indices.dapi)
    # Remap if any requested index is missing (out of range or dropped transmitted).
    need_remap = any(i not in channels for i in requested) or max(requested) >= stack.shape[0]
    if need_remap:
        if len(channels) >= 3:
            indices = FluoIndices(gfap=channels[0], auxiliary=channels[1], dapi=channels[2])
        elif len(channels) == 2:
            return pack_planes(stack[channels[0]], None, stack[channels[1]])
        else:
            raise ValueError(f"Need at least 2 fluorescence channels; got {stack.shape[0]}")

    if indices.gfap == indices.dapi and len(channels) >= 2:
        return pack_planes(stack[channels[0]], None, stack[channels[1]])
    aux = stack[indices.auxiliary] if indices.auxiliary != indices.gfap else None
    return pack_planes(stack[indices.gfap], aux, stack[indices.dapi])


def brightfield_to_fluorescence_rgb(
        rgb: np.ndarray,
        stain_matrix: np.ndarray | None = None,
        stain_type: str = "H-DAB",
) -> np.ndarray:
    """Map brightfield RGB → fluorescence-like RGB via colour deconvolution."""
    image = np.asarray(rgb)[..., :3]
    if image.max() <= 1:
        image = image * 255.0
    if stain_matrix is None:
        stain_matrix = designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")
        if stain_type == "H&E":
            stain_matrix = designate_stains(LITERATURE_STAINS[[0, 1]], stain_type="H&E")

    concentrations = apply_colour_deconvolution(image, stain_matrix)

    # Clamp negative optical densities (caused by matrix projection artifacts) to 0
    concentrations = np.maximum(concentrations, 0.0)

    # Normalize with an absolute OD noise floor of 0.15.
    # This prevents empty red background patches from glowing.
    hema_sig = percentile_normalize_plane(concentrations[..., 0], min_od_range=0.15)
    counter_sig = percentile_normalize_plane(concentrations[..., 1], min_od_range=0.15)

    # Hardcode the green (residual) channel to completely black as requested
    residual_sig = np.zeros_like(hema_sig)

    # R=counterstain (DAB), G=residual (Black), B=hema
    return np.stack((counter_sig, residual_sig, hema_sig), axis=-1).astype(np.float32)

def load_engineered_rgb(
    path: str | Path,
    modality: str = "auto",
    stain_matrix: np.ndarray | None = None,
    fluo_indices: FluoIndices = DEFAULT_FLUO_INDICES,
) -> np.ndarray:
    """Load an image and return fluorescence-like ``H×W×3`` RGB in ``[0, 1]``.

    ``modality``:
      - ``fluorescence``: channel-first multi-plane TIFF/NPY
      - ``brightfield``: photographic RGB → stain deconvolution packing
      - ``engineered``: already packed GFAP/aux/DAPI RGB
      - ``auto``: choose from array shape
    """
    path = Path(path)
    if path.suffix.lower() == ".npy":
        array = np.load(path, allow_pickle=False)
    elif path.suffix.lower() in {".tif", ".tiff"}:
        array = tifffile.imread(path)
    else:
        from skimage.io import imread

        array = imread(path)
    array = np.asarray(array)
    resolved = modality
    if modality == "auto":
        channel_first = array.ndim == 3 and array.shape[0] <= 8 and array.shape[0] < min(array.shape[-2:])
        channel_last = array.ndim == 3 and array.shape[-1] in {3, 4}
        if channel_first and array.shape[0] != 3:
            resolved = "fluorescence"
        elif channel_first and array.shape[0] == 3:
            # Could already be engineered CHW; convert to HWC engineered.
            resolved = "engineered_chw"
        elif channel_last:
            resolved = "brightfield" if array.dtype == np.uint8 or array.max() > 1.5 else "engineered"
        elif array.ndim == 2:
            raise ValueError("Single-channel images need an explicit second plane for DAPI/GFAP packing")
        else:
            resolved = "fluorescence"

    if resolved == "fluorescence":
        return fluorescence_stack_to_rgb(array, indices=fluo_indices)
    if resolved == "engineered_chw":
        stacked = _as_channel_first(array)
        return pack_planes(stacked[0], stacked[1] if stacked.shape[0] > 1 else None, stacked[min(2, stacked.shape[0] - 1)])
    if resolved == "engineered":
        rgb = array[..., :3].astype(np.float32)
        if rgb.max() > 1.5:
            rgb = rgb / 255.0
        return np.clip(rgb, 0, 1).astype(np.float32)
    if resolved == "brightfield":
        return brightfield_to_fluorescence_rgb(array, stain_matrix=stain_matrix)
    raise ValueError(f"Unknown modality {modality!r}")


def engineered_to_uint8(rgb: np.ndarray) -> np.ndarray:
    """Convert ``[0,1]`` engineered RGB to uint8 for TIFF export / previews."""
    return np.clip(np.asarray(rgb) * 255.0, 0, 255).astype(np.uint8)


def batch_convert_brightfield_to_if(
    input_dir: str | Path,
    output_dir: str | Path,
    stain_matrix: np.ndarray,
    stain_type: str = "H-DAB"
) -> None:
    """Batch convert a directory of brightfield TIFFs to engineered IF format."""
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    for patch_file in input_dir.glob("*.tif"):
        rgb = tifffile.imread(patch_file)
        engineered = brightfield_to_fluorescence_rgb(rgb, stain_matrix=stain_matrix, stain_type=stain_type)
        if_image = engineered_to_uint8(engineered)
        tifffile.imwrite(output_dir / patch_file.name, if_image)


if __name__ == "__main__":
    # This allows you to run the conversion directly by executing this file
    workspace = Path("wsi_workspace")
    in_dir = workspace / "patches"
    out_dir = workspace / "patches_if"
    matrix_path = workspace / "stain_matrix.npy"

    if in_dir.exists() and matrix_path.exists():
        matrix = np.load(matrix_path)
        print(f"Converting brightfield patches from {in_dir} to IF format in {out_dir}...")
        batch_convert_brightfield_to_if(in_dir, out_dir, matrix)
        print(f"Conversion complete. IF images saved to {out_dir}")
    else:
        print(f"Error: Could not find {in_dir} or {matrix_path}. Ensure the prepare command ran successfully.")