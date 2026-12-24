"""Command-line entry points for AstroSeg stage-0 and training."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import tifffile


def _cmd_sample(args: argparse.Namespace) -> None:
    from .sampling import sample_wsi

    kept = sample_wsi(
        args.slide,
        args.output,
        count=args.count,
        size=args.size,
        offset=args.offset,
        workers=args.workers,
        seed=args.seed,
    )
    print(f"Wrote {kept} patches to {args.output}")


def _load_rgb_stack(directory: Path, limit: int | None = None) -> np.ndarray:
    paths = sorted(directory.glob("*.tif")) + sorted(directory.glob("*.tiff"))
    if not paths:
        raise FileNotFoundError(f"No TIFF patches in {directory}")
    if limit is not None:
        paths = paths[:limit]
    return np.stack([tifffile.imread(path)[..., :3] for path in paths], axis=0)


def _cmd_estimate_stains(args: argparse.Namespace) -> None:
    from .stains import estimate_stain_matrix

    images = _load_rgb_stack(Path(args.patches), limit=args.limit)
    matrix = estimate_stain_matrix(
        images,
        stain_type=args.stain_type,
        max_workers=args.workers,
        seed=args.seed,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    np.save(output, matrix)
    print(f"Saved {matrix.shape} stain matrix to {output}\n{matrix}")


def _cmd_deconvolve(args: argparse.Namespace) -> None:
    from .stains import apply_colour_deconvolution, intensity_from_od

    matrix = np.load(args.matrix)
    source = Path(args.image)
    rgb = tifffile.imread(source)[..., :3]
    concentrations = apply_colour_deconvolution(rgb, matrix)
    if args.as_intensity:
        concentrations = intensity_from_od(concentrations)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix.lower() in {".tif", ".tiff"}:
        tifffile.imwrite(output, concentrations.astype(np.float32))
    else:
        np.save(output, concentrations.astype(np.float32))
    print(f"Wrote deconvolved image to {output}")


def _cmd_prepare(args: argparse.Namespace) -> None:
    """Sample WSI patches, estimate an ordered stain matrix, optionally deconvolve a probe image."""
    from .sampling import sample_patches
    from .stains import estimate_stain_matrix

    destination = Path(args.output)
    patch_dir = destination / "patches"
    patch_dir.mkdir(parents=True, exist_ok=True)
    patches = sample_patches(
        args.slide,
        n=args.count,
        size=args.size,
        offset=args.offset,
        max_workers=args.workers,
        seed=args.seed,
    )
    if len(patches) == 0:
        raise RuntimeError("No valid tissue patches sampled; relax thresholds or enlarge offset")
    for index, patch in enumerate(patches):
        tifffile.imwrite(patch_dir / f"patch_{index:05d}.tif", patch)
    matrix = estimate_stain_matrix(patches, stain_type=args.stain_type, max_workers=args.workers, seed=args.seed)
    np.save(destination / "stain_matrix.npy", matrix)
    print(f"Prepared {len(patches)} patches and stain matrix at {destination}")


def _cmd_train(args: argparse.Namespace) -> None:
    from .config import TrainConfig
    from .train import train

    config = TrainConfig.load(args.config)
    train(
        args.manifest,
        args.run,
        config=config,
        stain_matrix=args.stain_matrix,
        epochs=args.epochs,
        batch_size=args.batch_size,
        patch_size=args.patch_size,
        queries=args.queries,
        width=args.width,
        seed=args.seed,
    )


def _cmd_predict(args: argparse.Namespace) -> None:
    from .inference import predict

    predict(
        args.checkpoint,
        args.image,
        args.output,
        threshold=args.threshold,
        stain_matrix=args.stain_matrix,
        tile_size=args.tile_size,
        tile_overlap=args.tile_overlap,
        overlay=args.overlay,
    )


def _cmd_import_labels(args: argparse.Namespace) -> None:
    from .labels import import_any_labels

    source = Path(args.source)
    if source.is_dir():
        output_dir = Path(args.output)
        output_dir.mkdir(parents=True, exist_ok=True)
        paths = sorted(source.glob("*.npy")) + sorted(source.glob("*.npz"))
        if not paths:
            raise FileNotFoundError(f"No .npy/.npz labels in {source}")
        seen: set[str] = set()
        for path in paths:
            stem = path.stem[:-4] if path.stem.endswith("_seg") else path.stem
            if stem in seen:
                continue
            destination = output_dir / f"{stem}.npz"
            import_any_labels(path, destination, min_area=args.min_area, thickness_fraction=args.thickness)
            seen.add(stem)
            print(f"Wrote {destination}")
        print(f"Converted {len(seen)} label files into {output_dir}")
        return
    destination = Path(args.output)
    import_any_labels(source, destination, min_area=args.min_area, thickness_fraction=args.thickness)
    print(f"Wrote {destination}")


def _cmd_prepare_dataset(args: argparse.Namespace) -> None:
    from .pipeline import prepare_engineered_dataset

    manifest = prepare_engineered_dataset(
        args.images,
        args.labels,
        args.output,
        modality=args.modality,
        stain_matrix=args.stain_matrix,
        min_area=args.min_area,
        thickness=args.thickness,
        val_fraction=args.val_fraction,
        seed=args.seed,
        donor_ids=json.loads(Path(args.donors).read_text(encoding='utf-8')) if args.donors else None,
    )
    print(f"Prepared engineered dataset. Manifest: {manifest}")


def _cmd_build_manifest(args: argparse.Namespace) -> None:
    from .data import build_manifest_from_dirs

    path = build_manifest_from_dirs(
        args.images,
        args.labels,
        args.output,
        stain_matrix=args.stain_matrix,
        val_fraction=args.val_fraction,
        seed=args.seed,
        donor_ids=json.loads(Path(args.donors).read_text(encoding='utf-8')) if args.donors else None,
    )
    print(f"Wrote manifest {path}")


def _cmd_fit(args: argparse.Namespace) -> None:
    from .config import TrainConfig
    from .pipeline import fit_from_dirs

    config = TrainConfig.load(args.config)
    checkpoint = fit_from_dirs(
        args.images,
        args.labels,
        args.output,
        config=config,
        stain_matrix=args.stain_matrix,
        min_area=args.min_area,
        thickness=args.thickness,
        donor_ids=json.loads(Path(args.donors).read_text(encoding='utf-8')) if args.donors else None,
        epochs=args.epochs,
        batch_size=args.batch_size,
        patch_size=args.patch_size,
        queries=args.queries,
        width=args.width,
        seed=args.seed,
        stain_type=args.stain_type,
        val_fraction=args.val_fraction,
        modality=args.modality,
    )
    print(f"Fit complete. Best checkpoint: {checkpoint}")


def _cmd_smoke(args: argparse.Namespace) -> None:
    from .pipeline import smoke_test

    checkpoint = smoke_test(args.output, epochs=args.epochs)
    print(f"Smoke test OK. Checkpoint: {checkpoint}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="astroseg", description="Brightfield astrocyte segmentation")
    sub = parser.add_subparsers(dest="command", required=True)

    sample = sub.add_parser("sample", help="Sample tissue patches from a WSI")
    sample.add_argument("--slide", required=True)
    sample.add_argument("--output", required=True)
    sample.add_argument("--count", type=int, default=1000)
    sample.add_argument("--size", type=int, default=512)
    sample.add_argument("--offset", type=int, default=10_000)
    sample.add_argument("--workers", type=int, default=4)
    sample.add_argument("--seed", type=int, default=0)
    sample.set_defaults(func=_cmd_sample)

    estimate = sub.add_parser("estimate-stains", help="Estimate H&E / H-DAB matrix from RGB patches")
    estimate.add_argument("--patches", required=True)
    estimate.add_argument("--output", required=True)
    estimate.add_argument("--stain-type", choices=("H&E", "H-DAB"), default="H-DAB")
    estimate.add_argument("--limit", type=int, default=None)
    estimate.add_argument("--workers", type=int, default=4)
    estimate.add_argument("--seed", type=int, default=0)
    estimate.set_defaults(func=_cmd_estimate_stains)

    deconv = sub.add_parser("deconvolve", help="Apply a stain matrix to one RGB TIFF")
    deconv.add_argument("--image", required=True)
    deconv.add_argument("--matrix", required=True)
    deconv.add_argument("--output", required=True)
    deconv.add_argument("--as-intensity", action="store_true", default=True)
    deconv.add_argument("--as-od", action="store_true", help="Keep optical-density concentrations")
    deconv.set_defaults(func=_cmd_deconvolve)

    prepare = sub.add_parser("prepare", help="Sample WSI patches and estimate an ordered stain matrix")
    prepare.add_argument("--slide", required=True)
    prepare.add_argument("--output", required=True)
    prepare.add_argument("--stain-type", choices=("H&E", "H-DAB"), default="H-DAB")
    prepare.add_argument("--count", type=int, default=200)
    prepare.add_argument("--size", type=int, default=512)
    prepare.add_argument("--offset", type=int, default=10_000)
    prepare.add_argument("--workers", type=int, default=4)
    prepare.add_argument("--seed", type=int, default=0)
    prepare.set_defaults(func=_cmd_prepare)

    train_parser = sub.add_parser("train", help="Train QueryAstroSeg from a manifest")
    train_parser.add_argument("--manifest", required=True)
    train_parser.add_argument("--run", required=True)
    train_parser.add_argument("--config", default=None, help="YAML config (see configs/default.yaml)")
    train_parser.add_argument("--epochs", type=int, default=None)
    train_parser.add_argument("--batch-size", type=int, default=None)
    train_parser.add_argument("--patch-size", type=int, default=None)
    train_parser.add_argument("--queries", type=int, default=None)
    train_parser.add_argument("--width", type=int, default=None)
    train_parser.add_argument("--stain-matrix", default=None)
    train_parser.add_argument("--seed", type=int, default=None)
    train_parser.set_defaults(func=_cmd_train)

    predict_parser = sub.add_parser("predict", help="Run overlap-capable inference")
    predict_parser.add_argument("--checkpoint", required=True)
    predict_parser.add_argument("--image", required=True)
    predict_parser.add_argument("--output", required=True)
    predict_parser.add_argument("--threshold", type=float, default=0.5)
    predict_parser.add_argument("--stain-matrix", default=None)
    predict_parser.add_argument("--tile-size", type=int, default=None)
    predict_parser.add_argument("--tile-overlap", type=int, default=64)
    predict_parser.add_argument("--overlay", default=None, help="Optional QC PNG path")
    predict_parser.set_defaults(func=_cmd_predict)

    import_labels = sub.add_parser(
        "import-labels",
        help="Convert 2D maps or Cellpose *_seg.npy into masks/somas .npz",
    )
    import_labels.add_argument("--source", required=True, help="One label file or a directory")
    import_labels.add_argument("--output", required=True, help="Output .npz path, or directory if source is a folder")
    import_labels.add_argument("--min-area", type=int, default=1, help="Drop instances smaller than this many pixels")
    import_labels.add_argument(
        "--thickness",
        type=float,
        default=0.6,
        help="Soma = EDT >= thickness * max(EDT) inside each mask (heuristic)",
    )
    import_labels.set_defaults(func=_cmd_import_labels)

    prepare_ds = sub.add_parser(
        "prepare-dataset",
        help="Pack fluorescence/brightfield into GFAP/aux/DAPI RGB and build manifest",
    )
    prepare_ds.add_argument("--images", required=True)
    prepare_ds.add_argument("--labels", required=True, help="Label dir (2D maps, Cellpose *_seg.npy, or .npz)")
    prepare_ds.add_argument("--output", required=True)
    prepare_ds.add_argument(
        "--modality",
        choices=("auto", "fluorescence", "brightfield", "engineered"),
        default="auto",
    )
    prepare_ds.add_argument("--stain-matrix", default=None)
    prepare_ds.add_argument("--min-area", type=int, default=1)
    prepare_ds.add_argument("--thickness", type=float, default=0.6)
    prepare_ds.add_argument("--val-fraction", type=float, default=0.2)
    prepare_ds.add_argument("--seed", type=int, default=0)
    prepare_ds.add_argument('--donors', help='JSON mapping image stems to real donor IDs')
    prepare_ds.set_defaults(func=_cmd_prepare_dataset)

    manifest = sub.add_parser("build-manifest", help="Pair image/label directories into manifest.csv")
    manifest.add_argument("--images", required=True)
    manifest.add_argument("--labels", required=True, help="Directory of .npz labels")
    manifest.add_argument("--output", required=True)
    manifest.add_argument("--stain-matrix", default=None)
    manifest.add_argument("--val-fraction", type=float, default=0.2)
    manifest.add_argument("--seed", type=int, default=0)
    manifest.add_argument('--donors', help='JSON mapping image stems to real donor IDs')
    manifest.set_defaults(func=_cmd_build_manifest)

    fit = sub.add_parser("fit", help="Import 2D labels, build manifest, train, and predict")
    fit.add_argument("--images", required=True, help="Directory of RGB TIFF/PNG/NPY images")
    fit.add_argument("--labels", required=True, help="Directory of 2D label-map .npy (or .npz)")
    fit.add_argument("--output", required=True, help="Workspace for labels/manifest/runs/predictions")
    fit.add_argument("--config", default=None)
    fit.add_argument("--epochs", type=int, default=None)
    fit.add_argument("--batch-size", type=int, default=None)
    fit.add_argument("--patch-size", type=int, default=None)
    fit.add_argument("--queries", type=int, default=None)
    fit.add_argument("--width", type=int, default=None)
    fit.add_argument("--stain-type", choices=("H&E", "H-DAB"), default="H-DAB")
    fit.add_argument("--stain-matrix", default=None)
    fit.add_argument("--min-area", type=int, default=1)
    fit.add_argument("--thickness", type=float, default=0.6)
    fit.add_argument("--val-fraction", type=float, default=None)
    fit.add_argument("--seed", type=int, default=None)
    fit.add_argument('--donors', help='JSON mapping image stems to real donor IDs')
    fit.add_argument(
        "--modality",
        choices=("auto", "fluorescence", "brightfield", "engineered"),
        default=None,
    )
    fit.set_defaults(func=_cmd_fit)

    smoke = sub.add_parser("smoke-test", help="Synthetic end-to-end pipeline check")
    smoke.add_argument("--output", default="runs/smoke")
    smoke.add_argument("--epochs", type=int, default=2)
    smoke.set_defaults(func=_cmd_smoke)

    from .volume_cli import add_volume_commands
    add_volume_commands(sub)
    from .instance_cli import add_instance_commands
    add_instance_commands(sub)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "as_od", False):
        args.as_intensity = False
    args.func(args)


if __name__ == "__main__":
    main()
