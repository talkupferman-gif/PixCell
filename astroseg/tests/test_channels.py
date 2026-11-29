"""Tests for fluorescence-like channel packing and Cellpose import."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import tifffile

from astroseg.channels import (
    brightfield_to_fluorescence_rgb,
    fluorescence_stack_to_rgb,
    load_engineered_rgb,
    pack_planes,
)
from astroseg.features import engineered_features
from astroseg.labels import import_any_labels, load_cellpose_label_map, load_instance_labels
from astroseg.stains import LITERATURE_STAINS, designate_stains


def test_pack_planes_order() -> None:
    gfap = np.zeros((8, 8), np.float32)
    gfap[2:6, 2:6] = 1.0
    dapi = np.zeros((8, 8), np.float32)
    dapi[3:5, 3:5] = 0.5
    rgb = pack_planes(gfap, None, dapi)
    assert rgb.shape == (8, 8, 3)
    assert rgb[..., 1].max() == 0  # aux zeros
    assert rgb[..., 0].sum() > rgb[..., 2].sum()  # GFAP covers more pixels than DAPI
    assert rgb[4, 4, 0] > 0 and rgb[4, 4, 2] > 0


def test_fluorescence_stack_drops_transmitted() -> None:
    gfap = np.zeros((32, 32), np.float32)
    gfap[10:20, 10:20] = 100
    aux = np.ones((32, 32), np.float32) * 5
    dapi = np.zeros((32, 32), np.float32)
    dapi[12:16, 12:16] = 80
    transmitted = np.full((32, 32), 200, np.float32)
    stack = np.stack((gfap, aux, dapi, transmitted))
    rgb = fluorescence_stack_to_rgb(stack)
    assert rgb.shape == (32, 32, 3)
    assert rgb[15, 15, 0] > 0.5  # GFAP


def test_brightfield_maps_dab_to_red() -> None:
    matrix = designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")
    rgb = np.full((32, 32, 3), 240, dtype=np.uint8)
    # Approximate brown DAB patch.
    rgb[8:24, 8:24] = (140, 100, 60)
    packed = brightfield_to_fluorescence_rgb(rgb, stain_matrix=matrix)
    assert packed.shape == (32, 32, 3)
    assert packed[16, 16, 0] >= packed[0, 0, 0]


def test_cellpose_import(tmp_path: Path) -> None:
    labels = np.zeros((40, 40), dtype=np.uint16)
    labels[5:15, 5:15] = 1
    labels[20:30, 20:35] = 2
    seg = tmp_path / "cell_seg.npy"
    np.save(seg, {"masks": labels})
    assert load_cellpose_label_map(seg).max() == 2
    out = tmp_path / "cell.npz"
    import_any_labels(seg, out, min_area=5)
    masks, somas = load_instance_labels(str(out))
    assert masks.shape[0] == 2
    assert somas.shape == masks.shape


def test_engineered_features_channel_count() -> None:
    rgb = pack_planes(np.random.rand(64, 64), np.random.rand(64, 64), np.random.rand(64, 64))
    feats = engineered_features(rgb, scales=(1, 2))
    # 3 planes + (1+4*2)*2 texture groups for two scales on gfap and dapi
    assert feats.shape[0] == 3 + 2 * (1 + 4 * 2)
    assert feats.shape[-2:] == (64, 64)


def test_load_engineered_from_fluorescence_tiff(tmp_path: Path) -> None:
    stack = np.zeros((4, 48, 48), dtype=np.uint16)
    stack[0, 10:30, 10:30] = 500
    stack[2, 15:25, 15:25] = 400
    stack[3] = 1000
    path = tmp_path / "fluo.tif"
    tifffile.imwrite(path, stack)
    rgb = load_engineered_rgb(path, modality="fluorescence")
    assert rgb.shape == (48, 48, 3)
    assert 0 <= rgb.min() <= rgb.max() <= 1
