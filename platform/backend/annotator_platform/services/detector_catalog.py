"""Installed Stage-1 detector families and their seed checkpoints.

This module is the single source of truth for the detector family contract. The
API (request validation, registry listing), the Slurm worker (fine-tune output
names) and the UI (family labels, COCO-seed notice) all derive from it, so adding
a family means editing only this file plus the adapter in ``workers/whole_cell.py``.
It must stay free of heavy imports: the worker imports it before it re-executes
itself inside the detector runtime environment.
"""

FAMILY = "cellfinder-v1.2"

# family id -> (display name of the seed checkpoint, seed filename in whole-cell-v1/)
PRETRAINED = {
    "bbbc-yolov5": ("YOLOv5 · GFAP astrocytes (BBBC042)", "bbbc.pt"),
    "yolo11": ("YOLO11m · COCO seed (fine-tunable)", "yolo11m.pt"),
    "rtdetr": ("RT-DETR-L · COCO seed (fine-tunable)", "rtdetr-l.pt"),
    "rfdetr-small": ("RF-DETR Small · COCO seed (fine-tunable)", "rf-detr-small.pth"),
}
WHOLE_CELL = set(PRETRAINED)
DETECTOR_ARCHITECTURES = WHOLE_CELL | {FAMILY}

# Every family accepted by the run/train API, in UI order.
ALL_FAMILIES = (FAMILY, *PRETRAINED)

# Short family names for selectors and job lists.
LABELS = {
    FAMILY: "CellFinder v1.2",
    "bbbc-yolov5": "YOLOv5 (BBBC042 astrocytes)",
    "yolo11": "YOLO11",
    "rtdetr": "RT-DETR",
    "rfdetr-small": "RF-DETR Small",
}

# Seeds trained on COCO object classes: their boxes are exploratory on H-DAB tissue.
COCO_SEEDS = {"yolo11", "rtdetr", "rfdetr-small"}

# Fine-tuned child checkpoint file name written by the training job, per family.
CHECKPOINT_NAMES = {
    "bbbc-yolov5": "yolov5.pt",
    "yolo11": "yolo11.pt",
    "rtdetr": "rtdetr.pt",
    "rfdetr-small": "rfdetr.pth",
}
DEFAULT_CHECKPOINT_NAME = "cellfinder.pt"


def checkpoint_name(family: str) -> str:
    return CHECKPOINT_NAMES.get(family, DEFAULT_CHECKPOINT_NAME)
