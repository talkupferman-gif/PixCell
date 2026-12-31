"""Part-2 Cellpose-SAM checkpoint resolution, loaded without importing astroseg."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ADAPTER = (
    Path(__file__).resolve().parents[2]
    / "astroseg"
    / "src"
    / "astroseg"
    / "part2"
    / "cellpose_sam.py"
)


def _adapter():
    spec = importlib.util.spec_from_file_location("pixcell_part2_cellpose_sam", ADAPTER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_placeholder_checkpoint_is_not_usable(tmp_path: Path):
    adapter = _adapter()
    stub = tmp_path / "cpsam"
    stub.write_bytes(b"cpsam-seed-placeholder")
    assert adapter.weights_usable(stub) is False


def test_resolve_skips_placeholder_and_uses_cached_seed(tmp_path: Path, monkeypatch):
    adapter = _adapter()
    cache = tmp_path / "models"
    cache.mkdir()
    weights = cache / "cpsam_v2"
    weights.write_bytes(b"w" * 1_000_000)
    monkeypatch.setenv("CELLPOSE_LOCAL_MODELS_PATH", str(cache))
    stub = tmp_path / "placeholder"
    stub.write_bytes(b"cpsam-seed-placeholder")
    assert adapter.resolve_pretrained_model(stub) == str(weights)


def test_resolve_keeps_real_checkpoint(tmp_path: Path, monkeypatch):
    adapter = _adapter()
    monkeypatch.setenv("CELLPOSE_LOCAL_MODELS_PATH", str(tmp_path / "missing"))
    real = tmp_path / "trained"
    real.write_bytes(b"w" * 1_000_000)
    assert adapter.resolve_pretrained_model(real) == str(real)
