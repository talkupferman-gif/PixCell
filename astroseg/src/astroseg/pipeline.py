"""End-to-end fit helpers: engineered RGB packing → labels → train → predict."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import tifffile

from .channels import (
    DEFAULT_FLUO_INDICES,
    FluoIndices,
    load_engineered_rgb,
)
from .config import TrainConfig
from .data import build_manifest_from_dirs, read_manifest
from .inference import predict
from .labels import import_any_labels
from .stains import LITERATURE_STAINS, designate_stains, estimate_stain_matrix
from .train import train


def _default_h_dab_matrix() -> np.ndarray:
    return designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")


def _stem_key(name: str) -> str:
    stem = Path(name).stem
    if stem.endswith("_seg"):
        return stem[: -len("_seg")]
    return stem


def convert_label_directory(source: Path, output: Path, min_area: int = 1, thickness: float = 0.6) -> int:
    output.mkdir(parents=True, exist_ok=True)
    count = 0
    seen: set[str] = set()
    for path in sorted(source.glob("*.npy")) + sorted(source.glob("*.npz")):
        key = _stem_key(path.name)
        if key in seen:
            continue
        destination = output / f"{key}.npz"
        import_any_labels(path, destination, min_area=min_area, thickness_fraction=thickness)
        seen.add(key)
        count += 1
    if count == 0:
        raise FileNotFoundError(f"No label maps / Cellpose *_seg.npy / .npz in {source}")
    return count


def prepare_engineered_dataset(
    images: str | Path,
    labels: str | Path,
    output: str | Path,
    modality: str = "auto",
    stain_matrix: str | Path | None = None,
    min_area: int = 1,
    thickness: float = 0.6,
    fluo_indices: FluoIndices = DEFAULT_FLUO_INDICES,
    val_fraction: float = 0.2,
    seed: int = 0,
    donor_ids: dict[str, str] | None = None,
) -> Path:
    """Pack images to GFAP/aux/DAPI RGB, convert labels, write manifest.

    Fluorescence ``(C,H,W)`` TIFFs and brightfield RGB both become the same
    engineered ``H×W×3`` contract before training.
    """
    workspace = Path(output)
    image_out = workspace / "images_engineered"
    label_out = workspace / "labels"
    image_out.mkdir(parents=True, exist_ok=True)
    images_dir, labels_dir = Path(images), Path(labels)

    matrix = None
    matrix_path = workspace / "stain_matrix.npy"
    if stain_matrix is not None:
        matrix = np.load(stain_matrix)
        np.save(matrix_path, matrix)
    elif modality in {"brightfield", "auto"}:
        # Optional: estimate stain matrix from any uint8 RGB-looking files.
        sample_paths = [
            p
            for p in sorted(images_dir.iterdir())
            if p.suffix.lower() in {".tif", ".tiff", ".png", ".jpg", ".jpeg"}
        ][:4]
        try:
            stack = []
            for path in sample_paths:
                array = tifffile.imread(path) if path.suffix.lower() in {".tif", ".tiff"} else None
                if array is None:
                    continue
                if np.asarray(array).ndim == 3 and np.asarray(array).shape[-1] == 3:
                    stack.append(np.asarray(array)[..., :3])
            if stack:
                matrix = estimate_stain_matrix(np.stack(stack), stain_type="H-DAB", max_workers=2, seed=seed)
                np.save(matrix_path, matrix)
        except Exception:
            matrix = _default_h_dab_matrix()
            np.save(matrix_path, matrix)

    if matrix is None and matrix_path.exists():
        matrix = np.load(matrix_path)
    if matrix is None:
        matrix = _default_h_dab_matrix()
        np.save(matrix_path, matrix)

    written = 0
    for path in sorted(images_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".npy", ".bmp"}:
            continue
        if path.name.endswith("_seg.npy"):
            continue
        rgb = load_engineered_rgb(
            path,
            modality=modality,
            stain_matrix=matrix,
            fluo_indices=fluo_indices,
        )
        out_path = image_out / f"{path.stem}.tif"
        tifffile.imwrite(out_path, rgb.astype(np.float32))
        written += 1
    if written == 0:
        raise FileNotFoundError(f"No images found in {images_dir}")

    convert_label_directory(labels_dir, label_out, min_area=min_area, thickness=thickness)
    if labels_dir.resolve() != images_dir.resolve():
        # Also pick up Cellpose *_seg.npy stored next to the images.
        try:
            convert_label_directory(images_dir, label_out, min_area=min_area, thickness=thickness)
        except FileNotFoundError:
            pass

    return build_manifest_from_dirs(
        image_out,
        label_out,
        workspace / "manifest.csv",
        stain_matrix=matrix_path,
        val_fraction=val_fraction,
        seed=seed,
        donor_ids=donor_ids,
    )


def fit_from_dirs(
    images: str | Path,
    labels: str | Path,
    output: str | Path,
    config: TrainConfig | None = None,
    stain_matrix: str | Path | None = None,
    min_area: int = 1,
    thickness: float = 0.6,
    donor_ids: dict[str, str] | None = None,
    **overrides: object,
) -> Path:
    """Pack to shared RGB contract, build manifest, train, and predict one image."""
    cfg = config or TrainConfig()
    for key, value in overrides.items():
        if hasattr(cfg, key) and value is not None:
            setattr(cfg, key, value)
    workspace = Path(output)
    manifest = prepare_engineered_dataset(
        images,
        labels,
        workspace,
        modality=cfg.modality,
        stain_matrix=stain_matrix,
        min_area=min_area,
        thickness=thickness,
        val_fraction=cfg.val_fraction,
        seed=cfg.seed,
        donor_ids=donor_ids,
    )
    if cfg.feature_cache:
        Path(cfg.feature_cache).mkdir(parents=True, exist_ok=True)
    matrix_path = workspace / "stain_matrix.npy"
    checkpoint = train(
        str(manifest),
        str(workspace / "runs"),
        config=cfg,
        stain_matrix=str(matrix_path) if matrix_path.exists() else None,
    )
    rows = [row for row in read_manifest(manifest) if row["split"] == "train"]
    if rows:
        pred = workspace / "predictions" / f"{rows[0]['image_id']}.npz"
        overlay = workspace / "predictions" / f"{rows[0]['image_id']}_overlay.png"
        predict(
            str(checkpoint),
            rows[0]["image_path"],
            str(pred),
            stain_matrix=str(matrix_path) if matrix_path.exists() else None,
            tile_size=cfg.tile_size,
            tile_overlap=cfg.tile_overlap,
            overlay=str(overlay),
            modality="engineered",
        )
    return checkpoint


def make_smoke_dataset(root: str | Path, n_images: int = 4, size: int = 128, seed: int = 0) -> tuple[Path, Path]:
    """Synthesize fluorescence-like stacks + Cellpose-style label maps."""
    root = Path(root)
    images, labels = root / "images", root / "label_maps"
    images.mkdir(parents=True, exist_ok=True)
    labels.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    for index in range(n_images):
        label = np.zeros((size, size), dtype=np.int32)
        gfap = np.zeros((size, size), dtype=np.float32)
        dapi = np.zeros((size, size), dtype=np.float32)
        aux = rng.normal(0.05, 0.01, (size, size)).astype(np.float32)
        n_cells = int(rng.integers(2, 5))
        for cell_id in range(1, n_cells + 1):
            cy, cx = int(rng.integers(20, size - 20)), int(rng.integers(20, size - 20))
            yy, xx = np.ogrid[:size, :size]
            soma = (yy - cy) ** 2 + (xx - cx) ** 2 <= rng.integers(6, 10) ** 2
            process = ((np.abs(yy - cy) <= 2) & (np.abs(xx - cx) <= rng.integers(18, 28))) | (
                (np.abs(xx - cx) <= 2) & (np.abs(yy - cy) <= rng.integers(18, 28))
            )
            cell = soma | process
            label[cell & (label == 0)] = cell_id
            gfap[cell] = np.maximum(gfap[cell], 0.8)
            dapi[soma] = np.maximum(dapi[soma], 1.0)
        # Channel-first fluorescence stack + bright transmitted plane.
        transmitted = np.full((size, size), 0.7, dtype=np.float32)
        stack = np.stack((gfap, aux, dapi, transmitted))
        tifffile.imwrite(images / f"smoke_{index:02d}.tif", (stack * 1000).astype(np.uint16))
        np.save(labels / f"smoke_{index:02d}_seg.npy", {"masks": label})
    return images, labels


def smoke_test(output: str | Path = "runs/smoke", epochs: int = 2) -> Path:
    """Create synthetic fluorescence data and run fit end-to-end."""
    workspace = Path(output)
    images, labels = make_smoke_dataset(workspace / "data", n_images=4, size=128, seed=0)
    config = TrainConfig(
        epochs=epochs,
        batch_size=2,
        patch_size=64,
        queries=8,
        width=16,
        deep=False,
        use_macenko=False,
        augment=True,
        consistency_weight=0.0,
        val_fraction=0.25,
        tile_size=64,
        tile_overlap=16,
        modality="fluorescence",
        engineered_features=True,
        seed=0,
    )
    return fit_from_dirs(images, labels, workspace, config=config)
