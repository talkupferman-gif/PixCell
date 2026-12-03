"""Platform checks for converted LIF stacks (packed engineered RGB, optical z-stacks).

Covers: registration through the REST API (bulk register script), pixel size/z_um round trip, tile/info/thumbnail/
pyramid endpoints for strip and tiled-pyramid planes, bounded memory in SlideService, OpenSlide compatibility
(detector/evaluation workers call openslide directly), detector tile grids for small and large planes.
Set LIF_TEST_LARGE=1 to also run 6616x2984 planes (the biggest merged mosaic).
"""
from __future__ import annotations

import json
import os
import resource
import sys
from pathlib import Path

import numpy as np
import pytest
import tifffile

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "lif_conversion"
sys.path.insert(0, str(TOOLS))
import lif_to_stacks as L  # noqa: E402
import register_converted_stacks as R  # noqa: E402

LARGE = os.environ.get("LIF_TEST_LARGE") == "1"
SIZES = [(512, 512), (1024, 1024)] + ([(6616, 2984)] if LARGE else [])


def make_plane(w, h, seed):
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (max(8, h // 16), max(8, w // 16), 3), dtype=np.uint8)
    img = np.kron(small, np.ones((16, 16, 1), dtype=np.uint8))[:h, :w]
    img[..., 1] = 0  # G = zeros like the packs
    return np.ascontiguousarray(img)


def write_converted_stack(root: Path, lif: str, element: str, pack: str, w: int, h: int, nz: int, px: float,
                          layout: str, donor="UNASSIGNED_x"):
    d = root / lif / element / pack
    d.mkdir(parents=True, exist_ok=True)
    z_step = 0.36 if px < 0.3 else 1.04
    planes = []
    for k in range(nz):
        L.write_plane_tiff(d / f"plane_{k:04d}.tif", make_plane(w, h, k), layout, (px, px))
        planes.append({"plane_id": f"z{k:04d}", "path": f"plane_{k:04d}.tif", "z_um": round(k * z_step, 6)})
    manifest = {
        "schema_version": 1, "stack_id": f"{lif}__{element}__{pack}", "donor_id": donor,
        "specimen_id": f"{donor}_{element}", "split": "train", "pixel_size_um": [px, px],
        "dimensions_xy": [w, h], "planes": planes, "modality": "engineered", "depth_mode": "optical_3d",
        "pack": pack, "source_lif": f"{lif}.lif", "source_element": element, "z_step_um": z_step,
        "channels": {"R": "gfap", "G": "zeros", "B": "dapi"}, "z_flipped": False, "ids_are_placeholders": True,
    }
    (d / "stack.json").write_text(json.dumps(manifest))
    (d / "COMPLETE.json").write_text(json.dumps({"converter_version": L.CONVERTER_VERSION, "n_planes": nz,
                                                  "tiff_layout": layout}))
    return d, manifest


@pytest.fixture()
def converted(fixture_dir):
    """Converted tree under the permitted root (conftest.fixture_dir)."""
    return fixture_dir


def reg(client, auth_header, root, **kw):
    return R.register(client, auth_header, root, log=lambda *_: None, **kw)


@pytest.mark.parametrize("layout", ["strip", "tiled_pyramid"])
def test_register_and_serve(client, auth_header, converted, layout):
    for (w, h) in SIZES:
        write_converted_stack(converted, f"lif{w}", "el", "astro", w, h, 3, 0.4456 if w < 6000 else 0.5682, layout)
    report = reg(client, auth_header, converted)
    assert report["problems"] == []
    projects = client.get("/api/projects", headers=auth_header).json()
    assert len(projects) == len(SIZES)
    for proj in projects:
        detail = client.get(f"/api/projects/{proj['id']}", headers=auth_header).json()
        (stack,) = detail["stacks"]
        s = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()
        w = int(s["name"].split("__")[0].removeprefix("lif"))
        expected_px = 0.4456 if w < 6000 else 0.5682
        # pixel size from the manifest, never the 0.25 default
        assert s["pixel_size_x_um"] == pytest.approx(expected_px) and s["pixel_size_y_um"] == pytest.approx(expected_px)
        assert [p["order_index"] for p in s["planes"]] == [0, 1, 2]
        zs = [p["z_um"] for p in s["planes"]]
        assert all(b > a for a, b in zip(zs, zs[1:]))
        assert all(p["width"] == w for p in s["planes"])
        plane = s["planes"][1]
        # tile
        t = client.get(f"/api/planes/{plane['id']}/tile", params=dict(level=0, x=0, y=0, width=256, height=256),
                       headers=auth_header)
        assert t.status_code == 200 and t.headers["content-type"].startswith("image/")
        # info
        info = client.get(f"/api/planes/{plane['id']}/info", headers=auth_header)
        assert info.status_code == 200
        body = info.json()
        assert body.get("width", w) == w
        # idempotent re-registration
    again = reg(client, auth_header, converted)
    assert again["problems"] == []
    assert all(v == "exists" for p in again["projects"].values() for v in p["stacks"].values())


def test_register_two_packs_group_by_lif(client, auth_header, converted):
    for pack in ("astro", "microglia"):
        write_converted_stack(converted, "plateA", "csf", pack, 512, 512, 2, 0.5682, "tiled_pyramid", donor="DX")
    report = reg(client, auth_header, converted, group_by="lif")
    assert list(report["projects"]) == ["LIF plateA"]
    assert len(report["projects"]["LIF plateA"]["stacks"]) == 2


def test_dry_run_registers_nothing(client, auth_header, converted):
    write_converted_stack(converted, "p", "e", "astro", 512, 512, 2, 0.5, "strip")
    reg(client, auth_header, converted, dry_run=True)
    assert client.get("/api/projects", headers=auth_header).json() == []


def test_incomplete_stacks_are_skipped(client, auth_header, converted):
    d, _ = write_converted_stack(converted, "p", "e", "astro", 512, 512, 2, 0.5, "strip")
    (d / "COMPLETE.json").unlink()
    reg(client, auth_header, converted)
    assert client.get("/api/projects", headers=auth_header).json() == []


def test_slide_service_memory_is_bounded(converted):
    """Serve many tiles from many 59 MB-class planes; resident growth must stay bounded by the handle limit."""
    from annotator_platform.services.slides import SlideService

    w, h = (6616, 2984) if LARGE else (2048, 1536)
    d, m = write_converted_stack(converted, "mem", "e", "astro", w, h, 12, 0.5682, "tiled_pyramid")
    svc = SlideService()
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    for k in range(12):
        svc.read_tile(d / f"plane_{k:04d}.tif", 0, w // 3, h // 3, 512, 512)
        svc.thumbnail(d / f"plane_{k:04d}.tif")
    growth = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 - before
    plane_mb = w * h * 3 / 2**20
    assert growth < plane_mb * 3 + 100, f"RSS grew {growth:.0f} MB for {plane_mb:.0f} MB planes"


def test_pillow_fallback_memory_for_strip_planes(converted):
    """Document the cost of the Pillow fallback: each cached strip plane is held fully in RAM."""
    from annotator_platform.services.slides import SlideService

    w, h = (6616, 2984) if LARGE else (2048, 1536)
    d, m = write_converted_stack(converted, "pil", "e", "astro", w, h, 10, 0.5682, "strip")
    svc = SlideService()
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    for k in range(10):
        svc.read_tile(d / f"plane_{k:04d}.tif", 0, 0, 0, 256, 256)
    growth = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 - before
    plane_mb = w * h * 3 / 2**20
    # bounded by slide_handle_limit (8) full planes, and clearly not O(number of planes)
    assert growth < plane_mb * 9 + 100
    print(f"Pillow fallback RSS growth for 10 planes of {plane_mb:.0f} MB: {growth:.0f} MB")


def test_openslide_compat_documented(converted):
    """Detector/evaluation workers call openslide directly: tiled layouts must open, strip layouts do not."""
    openslide = pytest.importorskip("openslide")
    d1, _ = write_converted_stack(converted, "os1", "e", "astro", 1024, 1024, 2, 0.5, "tiled_pyramid")
    with openslide.OpenSlide(str(d1 / "plane_0000.tif")) as s:
        assert tuple(s.dimensions) == (1024, 1024)
        assert float(s.properties["openslide.mpp-x"]) == pytest.approx(0.5, rel=1e-3)
    d2, _ = write_converted_stack(converted, "os2", "e", "astro", 1024, 1024, 2, 0.5, "strip")
    with pytest.raises(Exception):
        openslide.OpenSlide(str(d2 / "plane_0000.tif"))


@pytest.mark.parametrize("w,h,tile,overlap,expected", [
    (512, 512, 4096, 512, 1),
    (1024, 1024, 4096, 512, 1),
    (3400, 5155, 4096, 512, 2),
    (6616, 2984, 4096, 512, 2),
    (6616, 2984, 2048, 256, 4 * 2),
    (1024, 1024, 512, 64, 9),
])
def test_detector_tile_grid(w, h, tile, overlap, expected):
    from annotator_platform.services.detection_tiles import build_tile_grid

    grid = build_tile_grid(w, h, tile, overlap)
    assert len(grid) == expected
    assert all(t.x >= 0 and t.y >= 0 and t.x + t.width <= w and t.y + t.height <= h for t in grid)
    cover = np.zeros((h, w), bool)
    for t in grid:
        cover[t.y:t.y + t.height, t.x:t.x + t.width] = True
    assert cover.all()


def test_project_detector_settings_can_be_set_per_project(client, auth_header, converted):
    write_converted_stack(converted, "p", "e", "astro", 1024, 1024, 2, 0.5, "tiled_pyramid")
    reg(client, auth_header, converted, detector_tile_size=1024, detector_overlap=128)
    (proj,) = client.get("/api/projects", headers=auth_header).json()
    d = client.get(f"/api/projects/{proj['id']}", headers=auth_header).json()
    assert (d["detector_tile_size"], d["detector_overlap"]) == (1024, 128)
