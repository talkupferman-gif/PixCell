"""Run with python -m astroseg.cascade (existing astroseg CLI is unchanged)."""

import argparse

from .io import read_json


def main():
    parser = argparse.ArgumentParser(
        description="Two-stage native-resolution focal-stack pipeline"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for stage in ("detector", "segmenter"):
        p = commands.add_parser("train-" + stage)
        p.add_argument("dataset")
        p.add_argument("output")
        p.add_argument("--config")
        p.add_argument("--init-from")
        p.add_argument("--resume", action="store_true")
    p = commands.add_parser("detect")
    p.add_argument("checkpoint")
    p.add_argument("manifest")
    p.add_argument("output")
    p.add_argument("--threshold", type=float, default=0.3)
    p.add_argument("--halo", type=int, default=None)
    p.add_argument("--device", default="auto")
    p = commands.add_parser("segment")
    p.add_argument("checkpoint")
    p.add_argument("manifest")
    p.add_argument("boxes")
    p.add_argument("output")
    p.add_argument("--device", default="auto")
    p = commands.add_parser("extract")
    p.add_argument("manifest")
    p.add_argument("boxes")
    p.add_argument("output")
    p.add_argument("--size", type=int, default=512)
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--overlap", type=int, default=64)
    p.add_argument("--margin", type=int, default=16)
    p = commands.add_parser("reconcile")
    p.add_argument("output")
    p.add_argument("--link-threshold", type=float)
    p.add_argument("--target-distance", type=float, default=24.0)
    p = commands.add_parser("predict-stack")
    p.add_argument("detector")
    p.add_argument("segmenter")
    p.add_argument("manifest")
    p.add_argument("output")
    p.add_argument("--threshold", type=float, default=0.3)
    p.add_argument("--halo", type=int, default=None)
    p.add_argument("--link-threshold", type=float)
    p.add_argument("--device", default="auto")
    p = commands.add_parser("evaluate")
    p.add_argument("checkpoint")
    p.add_argument("dataset")
    p.add_argument("output")
    p.add_argument("--split", choices=["val", "test"], default="val")
    p.add_argument("--samples", type=int, default=100)
    args = parser.parse_args()
    from . import predict

    if args.command.startswith("train-"):
        from .train import TrainConfig, train

        cfg = read_json(args.config) if args.config else {}
        cfg["stage"] = args.command.removeprefix("train-")
        result = train(
            args.dataset,
            args.output,
            TrainConfig(**cfg),
            init_from=args.init_from,
            resume=args.resume,
        )
    elif args.command == "detect":
        result = predict.detect(
            args.checkpoint,
            args.manifest,
            args.output,
            threshold=args.threshold,
            halo=args.halo,
            device=args.device,
        )
    elif args.command == "extract":
        result = predict.extract_crops(
            args.manifest,
            args.boxes,
            args.output,
            size=args.size,
            depth=args.depth,
            overlap=args.overlap,
            margin=args.margin,
        )
    elif args.command == "segment":
        result = predict.segment_boxes(
            args.checkpoint, args.manifest, args.boxes, args.output, device=args.device
        )
    elif args.command == "reconcile":
        result = predict.reconcile(
            args.output,
            link_threshold=args.link_threshold,
            target_distance=args.target_distance,
        )
    elif args.command == "evaluate":
        from .evaluate import evaluate

        result = evaluate(
            args.checkpoint,
            args.dataset,
            args.output,
            split=args.split,
            samples=args.samples,
        )
    else:
        result = predict.run(
            args.detector,
            args.segmenter,
            args.manifest,
            args.output,
            threshold=args.threshold,
            halo=args.halo,
            link_threshold=args.link_threshold,
            device=args.device,
        )
    print(result)


if __name__ == "__main__":
    main()
