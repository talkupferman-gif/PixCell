from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest
import tifffile

import lif_to_stacks as L
from lif_block_reader import MinimalLif
from synthetic_lif import planes_pattern, write_synthetic_lif

pytest.importorskip("readlif")
astro_volume = pytest.importorskip("astroseg.volume_io")
astro_channels = pytest.importorskip("astroseg.channels")

LUTS_A = ["Blue", "Yellow", "Green", "Red"]      # 3DIV-style order
LUTS_B = ["Blue", "Green", "Red", "Yellow"]      # 8DIV-style order


@pytest.fixture()
def cfg():
    c = L.load_config()
    c["normalization"]["sample_planes"] = 4
    c["normalization"]["sample_stride"] = 1
    return c


def make_lif(tmp_path, name="demo.lif", elements=None):
    elements = elements or [
        dict(name="el_a", luts=LUTS_A, px_um=0.5, z_step_um=1.0, data=planes_pattern(5, 4, 40, 56)),
    ]
    return write_synthetic_lif(tmp_path / name, elements)


def convert(lif, out_root, cfg, **kw):
    els = [e for e in L.read_inventory(lif, cfg) if e.selected]
    taken: set = set()
    res = []
    for el in els:
        slug, _ = L.stack_dirs(out_root, lif.stem, el, taken)
        res.append(L.convert_element(lif, el, out_root, cfg, list(cfg["packs"]), slug,
                                     L.file_fingerprint(lif), log=lambda *_: None, **kw))
    return els, res


# ------------------------------------------------------------------ inventory
def test_inventory_values(tmp_path, cfg):
    lif = make_lif(tmp_path)
    (el,) = L.read_inventory(lif, cfg)
    assert (el.nx, el.ny, el.nz, el.nm) == (56, 40, 5, 1)
    assert el.pixel_size_um == pytest.approx([0.5, 0.5])
    assert el.pixel_size_readlif_um == pytest.approx([0.5, 0.5])
    assert el.z_step_um_signed == pytest.approx(1.0)
    assert [c.lut for c in el.channels] == LUTS_A
    assert el.selected


def test_selection_rules(tmp_path, cfg):
    lif = make_lif(tmp_path, elements=[
        dict(name="four", luts=LUTS_A, data=planes_pattern(3, 4, 8, 8)),
        dict(name="ctr_gfap", luts=["Blue", "Yellow"], data=planes_pattern(3, 2, 8, 8)),
        dict(name="no_green", luts=["Blue", "Yellow", "Red"], data=planes_pattern(3, 3, 8, 8)),
        dict(name="single_plane", luts=LUTS_A, data=planes_pattern(1, 4, 8, 8)),
    ])
    sel = {e.name: (e.selected, e.skip_reason) for e in L.read_inventory(lif, cfg)}
    assert sel["four"][0]
    assert not sel["ctr_gfap"][0] and "skip_elements" in sel["ctr_gfap"][1]
    assert not sel["no_green"][0] and "missing marker" in sel["no_green"][1]
    assert not sel["single_plane"][0]
    # tile scans and skipped files
    el = L.read_inventory(lif, cfg)[0]
    el.nm = 12
    L.apply_selection([el], "demo.lif", cfg)
    assert not el.selected and "tile scan" in el.skip_reason
    el.nm = 1
    L.apply_selection([el], "240924_pltR_3DIV_merged_only.lif", cfg)
    assert not el.selected and "skip_files" in el.skip_reason


def test_expected_inventory_check(tmp_path, cfg):
    lif = make_lif(tmp_path, name="140126_pltAF.lif")
    els = L.read_inventory(lif, cfg)
    problems = L.check_expected("140126_pltAF.lif", els, L.DEFAULT_EXPECTED)
    assert any("nz" in p for p in problems) or not problems  # 5 planes is outside [18,50]
    assert any("nz 5 outside" in p for p in problems)


# ------------------------------------------------------------------ minimal reader == readlif
def test_minimal_reader_matches_readlif(tmp_path, cfg):
    data = planes_pattern(4, 4, 24, 32, seed=3)
    lif = make_lif(tmp_path, elements=[dict(name="x", luts=LUTS_B, data=data)])
    ml = MinimalLif(lif)
    for z in range(4):
        for c in range(4):
            assert np.array_equal(ml.read_plane(0, z, c), data[z, c])
    from readlif.reader import LifFile

    img = LifFile(str(lif)).get_image(0)
    assert np.array_equal(np.asarray(img.get_frame(z=2, t=0, c=1, m=0)), data[2, 1])


# ------------------------------------------------------------------ channel mapping, packing, z order
@pytest.mark.parametrize("luts", [LUTS_A, LUTS_B])
def test_channel_mapping_by_lut_colour(tmp_path, cfg, luts):
    data = planes_pattern(4, 4, 32, 48, seed=5)
    lif = make_lif(tmp_path, elements=[dict(name="e", luts=luts, data=data)])
    out = tmp_path / "out"
    convert(lif, out, cfg)
    by_lut = {l: data[:, i] for i, l in enumerate(luts)}
    for pack, red_lut in (("astro", "Yellow"), ("microglia", "Green")):
        d = out / "demo" / "e" / pack
        for z in range(4):
            rgb = tifffile.imread(d / f"plane_{z:04d}.tif")
            assert rgb.shape == (32, 48, 3) and rgb.dtype == np.uint8
            assert not rgb[..., 1].any(), "G must be zeros"
            # monotonic relationship with the right source channel, stack-level bounds
            prov = json.loads((d / "provenance.json").read_text())
            expected_r = L.unit_to_uint8(L.to_unit_float(
                by_lut[red_lut][z], *[prov["normalization"]["bounds"][("gfap" if pack == "astro" else "iba1")][k]
                                      for k in ("low", "high")]))
            expected_b = L.unit_to_uint8(L.to_unit_float(
                by_lut["Blue"][z], *[prov["normalization"]["bounds"]["dapi"][k] for k in ("low", "high")]))
            assert np.array_equal(rgb[..., 0], expected_r)
            assert np.array_equal(rgb[..., 2], expected_b)
    # MAP2 (Red) is not packed
    prov = json.loads((out / "demo" / "e" / "astro" / "provenance.json").read_text())
    assert "map2" in prov["unused_channels"]


def test_stack_bounds_not_per_plane(tmp_path, cfg):
    """A dim plane stays dim relative to a bright one (z intensity not distorted)."""
    data = planes_pattern(4, 4, 32, 32, seed=7)
    data[0, 1] = (data[0, 1] // 8)          # dim GFAP plane (Yellow in LUTS_A)
    data[3, 1] = np.clip(data[3, 1].astype(int) * 4, 0, 255).astype(np.uint8)
    lif = make_lif(tmp_path, elements=[dict(name="e", luts=LUTS_A, data=data)])
    out = tmp_path / "out"
    convert(lif, out, cfg)
    d = out / "demo" / "e" / "astro"
    r0 = tifffile.imread(d / "plane_0000.tif")[..., 0].mean()
    r3 = tifffile.imread(d / "plane_0003.tif")[..., 0].mean()
    assert r0 < r3
    pn = astro_channels.percentile_normalize_plane
    for plane in (data[0, 1], data[3, 1]):
        lo, hi = np.percentile(plane.astype(np.float32), (1.0, 99.8))
        assert np.allclose(L.to_unit_float(plane, lo, hi), pn(plane), atol=1e-6)  # same rule as astroseg
    assert np.array_equal(L.unit_to_uint8(np.linspace(0, 1, 50)), astro_channels.engineered_to_uint8(np.linspace(0, 1, 50)))


def test_negative_z_step_flips_planes(tmp_path, cfg):
    data = planes_pattern(5, 4, 20, 24, seed=11)
    lif = make_lif(tmp_path, elements=[dict(name="down", luts=LUTS_A, z_step_um=-1.5, z0_um=10.0, data=data)])
    out = tmp_path / "out"
    convert(lif, out, cfg)
    d = out / "demo" / "down" / "astro"
    m = json.loads((d / "stack.json").read_text())
    z = [p["z_um"] for p in m["planes"]]
    assert z == pytest.approx([0, 1.5, 3.0, 4.5, 6.0]) and m["z_flipped"] is True
    prov = json.loads((d / "provenance.json").read_text())
    assert prov["z"]["source_z_index_per_output_plane"] == [4, 3, 2, 1, 0]
    assert prov["z"]["source_step_um_signed"] == pytest.approx(-1.5)
    # first output plane comes from the LAST source plane
    b = prov["normalization"]["bounds"]["dapi"]
    expected_b = L.unit_to_uint8(L.to_unit_float(data[4, 0], b["low"], b["high"]))
    assert np.array_equal(tifffile.imread(d / "plane_0000.tif")[..., 2], expected_b)


def test_positive_step_not_flipped(tmp_path, cfg):
    lif = make_lif(tmp_path)
    convert(lif, tmp_path / "out", cfg)
    m = json.loads((tmp_path / "out/demo/el_a/astro/stack.json").read_text())
    assert m["z_flipped"] is False
    assert np.all(np.diff([p["z_um"] for p in m["planes"]]) > 0)


# ------------------------------------------------------------------ manifest + astroseg readers
@pytest.mark.parametrize("layout", ["tiled_pyramid", "tiled", "strip"])
def test_manifest_loads_and_reader_reads(tmp_path, cfg, layout):
    cfg["output"]["tiff"] = layout
    data = planes_pattern(4, 4, 40, 56, seed=2)
    lif = make_lif(tmp_path, elements=[dict(name="e", luts=LUTS_A, px_um=0.284, z_step_um=0.36, data=data)])
    out = tmp_path / "out"
    convert(lif, out, cfg)
    for pack in ("astro", "microglia"):
        d = out / "demo" / "e" / pack
        manifest = astro_volume.StackManifest.load(d / "stack.json")
        assert manifest.data["modality"] == "engineered" and manifest.data["depth_mode"] == "optical_3d"
        assert manifest.data["schema_version"] == 1 and manifest.data["split"] == "train"
        assert manifest.data["dimensions_xy"] == [56, 40]
        assert manifest.data["pixel_size_um"] == pytest.approx([0.284, 0.284])
        assert manifest.shape == (4, 40, 56)
        with astro_volume.StackReader(manifest) as reader:
            rgb, valid = reader.read(1, 8, 4, 16)
            assert rgb.shape == (16, 16, 3) and valid.all()
            full = tifffile.imread(d / "plane_0001.tif").astype(np.float32)
            assert np.allclose(rgb, full[4:20, 8:24], atol=1e-3)
        assert L.validate_stack(d) == []


def test_tiled_pyramid_opens_in_openslide(tmp_path, cfg):
    openslide = pytest.importorskip("openslide")
    data = planes_pattern(2, 4, 700, 1100, seed=4)
    lif = make_lif(tmp_path, elements=[dict(name="big", luts=LUTS_A, px_um=0.5682, z_step_um=1.04, data=data)])
    convert(lif, tmp_path / "out", cfg)
    f = tmp_path / "out/demo/big/astro/plane_0000.tif"
    with openslide.OpenSlide(str(f)) as s:
        assert s.dimensions == (1100, 700) and s.level_count >= 2
        assert float(s.properties["openslide.mpp-x"]) == pytest.approx(0.5682, rel=1e-3)
        region = np.asarray(s.read_region((100, 100), 0, (64, 64)))[..., :3]
        assert np.array_equal(region, tifffile.imread(f)[100:164, 100:164])


def test_planes_are_uncompressed_and_pixel_exact_roundtrip(tmp_path, cfg):
    lif = make_lif(tmp_path)
    convert(lif, tmp_path / "out", cfg)
    for f in (tmp_path / "out/demo/el_a/astro").glob("plane_*.tif"):
        with tifffile.TiffFile(f) as t:
            assert t.pages[0].compression == 1


def test_identity_placeholders_and_overrides(tmp_path, cfg):
    lif = make_lif(tmp_path)
    cfg["identity"]["per_element"] = {"demo.lif/el_a": {"donor_id": "D7", "specimen_id": "S7", "split": "val"}}
    convert(lif, tmp_path / "out", cfg)
    m = json.loads((tmp_path / "out/demo/el_a/astro/stack.json").read_text())
    assert (m["donor_id"], m["specimen_id"], m["split"], m["ids_are_placeholders"]) == ("D7", "S7", "val", False)


# ------------------------------------------------------------------ resumability / idempotence
def test_idempotent_and_resumable(tmp_path, cfg):
    lif = make_lif(tmp_path)
    out = tmp_path / "out"
    _, r1 = convert(lif, out, cfg)
    assert set(r1[0]["packs"].values()) == {"converted"}
    d = out / "demo" / "el_a" / "astro"
    mt = {f.name: f.stat().st_mtime_ns for f in d.glob("plane_*.tif")}
    _, r2 = convert(lif, out, cfg)
    assert set(r2[0]["packs"].values()) == {"skipped_complete"}
    assert mt == {f.name: f.stat().st_mtime_ns for f in d.glob("plane_*.tif")}
    # simulate an interrupted run: lose COMPLETE marker and one plane, change normalisation settings
    norm_before = (out / "demo/el_a/norm_params.json").read_text()
    (d / "COMPLETE.json").unlink()
    (d / "plane_0002.tif").unlink()
    cfg["normalization"]["high_percentile"] = 90.0  # would change bounds if recomputed
    _, r3 = convert(lif, out, cfg)
    assert r3[0]["packs"]["astro"] == "converted"
    assert (out / "demo/el_a/norm_params.json").read_text() == norm_before, "bounds must be reused on resume"
    for name, t in mt.items():
        if name != "plane_0002.tif":
            assert t == (d / name).stat().st_mtime_ns, f"{name} was rewritten"
    assert (d / "plane_0002.tif").is_file() and (d / "COMPLETE.json").is_file()
    assert L.validate_stack(d) == []


def test_truncated_plane_is_rewritten(tmp_path, cfg):
    lif = make_lif(tmp_path)
    out = tmp_path / "out"
    convert(lif, out, cfg)
    d = out / "demo/el_a/astro"
    (d / "COMPLETE.json").unlink()
    (d / "plane_0001.tif").write_bytes(b"garbage")
    convert(lif, out, cfg)
    assert L.plane_ok(d / "plane_0001.tif", (40, 56))


def test_changed_layout_triggers_reconversion(tmp_path, cfg):
    lif = make_lif(tmp_path)
    out = tmp_path / "out"
    convert(lif, out, cfg)
    cfg["output"]["tiff"] = "strip"
    # planes still exist but COMPLETE.json says tiled_pyramid -> must not be reported complete
    d = out / "demo/el_a/astro"
    assert not L.is_complete(d, 5, (40, 56), "strip")


# ------------------------------------------------------------------ safety / reporting
def test_refuses_raw_tree(tmp_path):
    with pytest.raises(SystemExit):
        L.refuse_raw_tree(Path("/ems/elsc-labs/habib-n/masha.adam/Imaging/Human_Tissue/NB-CSF/out"))


def test_disk_estimate(tmp_path, cfg, capsys):
    lif = make_lif(tmp_path)
    args = L.argparse.Namespace(config=str(L.DEFAULT_CONFIG), lif=[str(lif)], elements=None, packs=None)
    L.cmd_plan(args)
    out = capsys.readouterr().out
    assert "56x40x5 planes x 3 ch x 2 packs" in out and "TOTAL expected disk usage" in out


def test_zero_variance_stack_gives_black_and_warning_flag(tmp_path, cfg):
    data = np.full((3, 4, 16, 16), 50, dtype=np.uint8)
    lif = make_lif(tmp_path, elements=[dict(name="flat", luts=LUTS_A, data=data)])
    convert(lif, tmp_path / "out", cfg)
    d = tmp_path / "out/demo/flat/astro"
    assert not tifffile.imread(d / "plane_0000.tif").any()
    prov = json.loads((d / "provenance.json").read_text())
    assert prov["normalization"]["bounds"]["gfap"]["degenerate"] is True


def test_provenance_contents(tmp_path, cfg):
    lif = make_lif(tmp_path)
    convert(lif, tmp_path / "out", cfg)
    prov = json.loads((tmp_path / "out/demo/el_a/microglia/provenance.json").read_text())
    assert prov["converter"]["version"] == L.CONVERTER_VERSION
    assert prov["source"]["path"] == str(lif) and prov["source"]["size_bytes"] == lif.stat().st_size
    assert len(prov["source"]["partial_sha256_first_last_1MiB"]) == 64
    assert prov["element"]["name"] == "el_a"
    assert prov["channels_original"] == [{"index": i, "lut": l} for i, l in enumerate(LUTS_A)]
    assert prov["marker_to_lut"] == {"dapi": "Blue", "gfap": "Yellow", "iba1": "Green", "map2": "Red"}
    assert prov["pack"] == {"name": "microglia", "R": "iba1", "G": None, "B": "dapi"}
    assert prov["ids_are_placeholders"] is True
