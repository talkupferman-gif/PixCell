"""Incremental mark-complete sync helpers."""

from __future__ import annotations

from annotator_platform.services.part1.sync_complete import _same_geometry, _xyxy


def test_xyxy_int_cast():
    assert _xyxy({"xyxy": [1.2, 3.4, 5.6, 7.8]}) == [1, 3, 5, 7]


def test_same_geometry_detects_change():
    meta = {"source_bbox_xyxy": [10, 20, 30, 40], "crop_size": 256}
    same = {"id": "a", "xyxy": [10, 20, 30, 40]}
    changed = {"id": "a", "xyxy": [10, 20, 31, 40]}
    assert _same_geometry(meta, same, 256) is True
    assert _same_geometry(meta, changed, 256) is False
    assert _same_geometry(meta, same, 128) is False
    assert _same_geometry({}, same, 256) is False
