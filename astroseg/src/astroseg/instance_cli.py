"""CLI adapters for the side-project instance workflow."""

from __future__ import annotations

import json
from pathlib import Path


def _catalog(_args):
    from .instance_workflow import catalog

    print(json.dumps(catalog(), indent=2))


def _run(args):
    from .instance_workflow import run_instance_workflow

    review = None
    if args.depth_review:
        review = json.loads(Path(args.depth_review).read_text(encoding="utf-8"))
    print(
        run_instance_workflow(
            args.manifest,
            args.output,
            method=args.method,
            checkpoint=args.checkpoint,
            allow_real_tissue=args.allow_real_tissue,
            depth_review=review,
            min_area=args.min_area,
            min_distance=args.min_distance,
            min_iou=args.min_iou,
            max_morphology_voxels=args.max_morphology_voxels,
            seed=args.seed,
        )
    )


def add_instance_commands(sub):
    catalog = sub.add_parser(
        "instance-catalog",
        help="List side-project instance workflow methods",
    )
    catalog.set_defaults(func=_catalog)
    run = sub.add_parser(
        "instance-run",
        help="Write proposal instance masks and morphology from a converted stack",
    )
    run.add_argument("--manifest", required=True)
    run.add_argument("--output", required=True)
    run.add_argument(
        "--method",
        choices=("dapi_seeded_zlink", "volume"),
        default="dapi_seeded_zlink",
    )
    run.add_argument("--checkpoint")
    run.add_argument(
        "--allow-real-tissue",
        action="store_true",
        help="Required for real converted stacks; does not accept the proposals",
    )
    run.add_argument(
        "--depth-review",
        help="JSON with reviewer and evidence; does not edit the source stack.json",
    )
    run.add_argument("--min-area", type=int, default=8)
    run.add_argument("--min-distance", type=int, default=4)
    run.add_argument("--min-iou", type=float, default=0.2)
    run.add_argument("--max-morphology-voxels", type=int, default=32_000_000)
    run.add_argument("--seed", type=int, default=0)
    run.set_defaults(func=_run)
