"""Lazy command adapters; legacy 2D commands do not require Zarr/OpenSlide."""

from __future__ import annotations

from pathlib import Path


def _inspect(args):
    from .volume_audit import inspect_stack

    print(inspect_stack(args.manifest, args.output, args.x, args.y, args.size))


def _train(args):
    from .volume_train import VolumeConfig, train_volume

    values = {}
    if args.config:
        import yaml

        values = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    if args.epochs is not None:
        values["epochs"] = args.epochs
    print(
        train_volume(
            args.dataset,
            args.output,
            VolumeConfig(**values),
            args.criteria,
            init_from=args.init_from,
            resume_from=args.resume_from,
            unlabeled_dataset=args.unlabeled_dataset,
        )
    )


def _predict(args):
    from .volume_predict import predict_folder, predict_stack

    kwargs = dict(
        calibration=args.calibration,
        tile_size=args.tile_size,
        overlap=args.overlap,
        threshold=args.threshold,
        search_radius_um=args.search_radius_um,
        max_morphology_voxels=args.max_morphology_voxels,
        qc_limit=args.qc_limit,
        batch_size=args.batch_size,
    )
    if args.command == "predict-folder":
        result = predict_folder(args.checkpoint, args.dataset, args.output, **kwargs)
    else:
        result = predict_stack(args.checkpoint, args.manifest, args.output, **kwargs)
    print(result)


def _evaluate(args):
    from .volume_evaluate import evaluate_volume

    print(
        evaluate_volume(
            args.manifest,
            args.prediction,
            args.output,
            args.criteria,
            args.calibrate,
            args.match_iou,
            args.max_voxels,
        )
    )


def add_volume_commands(sub):
    audit = sub.add_parser(
        "inspect-stack",
        help="Audit explicitly ordered focal planes and export an aligned sample",
    )
    audit.add_argument("--manifest", required=True)
    audit.add_argument("--output", required=True)
    audit.add_argument("--x", type=int)
    audit.add_argument("--y", type=int)
    audit.add_argument("--size", type=int, default=256)
    audit.set_defaults(func=_inspect)
    train = sub.add_parser(
        "train-volume", help="Train 2D/2.5D/anisotropic-3D pilot candidates"
    )
    train.add_argument("--dataset", required=True)
    train.add_argument("--output", required=True)
    train.add_argument("--config")
    train.add_argument("--epochs", type=int)
    train.add_argument("--init-from")
    train.add_argument("--resume-from")
    train.add_argument("--unlabeled-dataset")
    train.add_argument(
        "--criteria", help="Expert thresholds locked before candidate training"
    )
    train.set_defaults(func=_train)
    for name in ("predict-stack", "predict-folder"):
        pred = sub.add_parser(
            name, help="Stream focal-stack reconstruction with fingerprinted resumption"
        )
        pred.add_argument("--checkpoint", required=True)
        pred.add_argument(
            "--dataset" if name == "predict-folder" else "--manifest", required=True
        )
        pred.add_argument("--output", required=True)
        pred.add_argument("--calibration")
        pred.add_argument("--tile-size", type=int)
        pred.add_argument("--overlap", type=int, help="Defaults to 32 pixels, or half the tile for tiles up to 32 pixels")
        pred.add_argument("--threshold", type=float, default=0.5)
        pred.add_argument("--search-radius-um", type=float, default=2.0)
        pred.add_argument("--max-morphology-voxels", type=int, default=32_000_000)
        pred.add_argument(
            "--qc-limit",
            type=int,
            default=16,
            help="Bounded tile-overlay sample; use 0 to disable",
        )
        pred.add_argument(
            "--batch-size", type=int, default=1, help="Bounded GPU inference batch"
        )
        pred.set_defaults(func=_predict)
    evaluate = sub.add_parser(
        "evaluate-volume",
        help="Evaluate annotated pilots and calibrate validation links",
    )
    evaluate.add_argument("--manifest", required=True)
    evaluate.add_argument("--prediction", required=True)
    evaluate.add_argument("--output", required=True)
    evaluate.add_argument("--criteria")
    evaluate.add_argument(
        "--calibrate",
        help="Write checkpoint-specific calibration; validation split only",
    )
    evaluate.add_argument("--match-iou", type=float, default=0.5)
    evaluate.add_argument("--max-voxels", type=int, default=32_000_000)
    evaluate.set_defaults(func=_evaluate)
