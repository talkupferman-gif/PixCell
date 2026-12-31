"""Box-only inference and fine-tune adapters for whole-cell detector families."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import torch
from torchvision.ops import box_convert, nms


class AstrocyteYOLO:
    """BBBC042 YOLOv5 checkpoint used for GFAP astrocytes."""

    def __init__(self, runtime, checkpoint, device):
        os.environ["YOLOV5_CONFIG_DIR"] = str(runtime / "yolo-config")
        sys.path.insert(0, str(runtime / "yolov5"))
        from models.experimental import attempt_load
        from yolov5_loss import ComputeLoss

        self.device = device
        # Keep unfused weights so ComputeLoss can fine-tune.
        self.model = attempt_load(str(checkpoint), map_location=device, fuse=False)
        self.model.train()
        self.model.to(device)
        if not hasattr(self.model, "hyp") or self.model.hyp is None:
            self.model.hyp = dict(
                box=0.05,
                cls=0.5,
                cls_pw=1.0,
                obj=1.0,
                obj_pw=1.0,
                iou_t=0.2,
                anchor_t=4.0,
                fl_gamma=0.0,
                label_smoothing=0.0,
            )
        self.model.nc = 1
        self.model.names = {0: "astrocyte"}
        self._loss = ComputeLoss(self.model)
        self.model.eval()

    @torch.inference_mode()
    def predict(self, image, floor=0.05):
        from PIL import Image

        width, height = image.size
        pixels = np.array(image.convert("RGB").resize((640, 640), Image.Resampling.BILINEAR))
        tensor = torch.from_numpy(pixels).permute(2, 0, 1).to(self.device).float() / 255
        rows = self.model(tensor.unsqueeze(0))[0][0]
        scores = rows[:, 4] * rows[:, 5]
        keep = scores >= floor
        boxes = box_convert(rows[keep, :4], "cxcywh", "xyxy")
        scores = scores[keep]
        indices = nms(boxes, scores, 0.65)
        boxes = boxes[indices] * boxes.new_tensor([width, height, width, height]) / 640
        # Seed YOLOv5 checkpoints stay one-class; every hit is a whole-cell proposal.
        classes = [0] * len(indices)
        return list(
            zip(boxes.cpu().tolist(), scores[indices].cpu().tolist(), classes)
        )

    def optimizer(self, lr):
        self.model.requires_grad_(True).train()
        return torch.optim.AdamW(
            [p for p in self.model.parameters() if p.requires_grad], lr=lr
        )

    def train_step(self, image, xyxy, optimizer, clipped=(), classes=None):
        from PIL import Image

        del clipped  # YOLOv5 loss uses full contained boxes only.
        del classes  # Seed head stays one-class; fragments still train as boxes.
        self.model.train()
        width, height = image.size
        pixels = np.array(image.convert("RGB").resize((640, 640), Image.Resampling.BILINEAR))
        tensor = torch.from_numpy(pixels).permute(2, 0, 1).to(self.device).float() / 255
        targets = []
        for a, b, c, d in xyxy:
            cx = ((a + c) / 2) / width
            cy = ((b + d) / 2) / height
            bw = max(c - a, 1) / width
            bh = max(d - b, 1) / height
            targets.append([0, 0, cx, cy, bw, bh])
        target = (
            torch.zeros((0, 6), device=self.device)
            if not targets
            else torch.tensor(targets, dtype=torch.float32, device=self.device)
        )
        preds = self.model(tensor.unsqueeze(0))
        loss, _ = self._loss(preds, target)
        if not torch.isfinite(loss):
            raise ValueError("Non-finite detector loss")
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(self.model.parameters(), 1)
        optimizer.step()
        return float(loss.detach().cpu())

    def save(self, path):
        path = Path(path)
        torch.save({"model": self.model}, path)


class UltralyticsBoxDetector:
    """Predict with the seed or child. Train a single cell class with native losses."""
    def __init__(self, checkpoint, device, kind):
        from ultralytics import YOLO, RTDETR

        self.device = device
        self.checkpoint = checkpoint
        self.kind = kind
        self.factory = YOLO if kind == "yolo11" else RTDETR
        self.wrapper = self.factory(str(checkpoint))

    @torch.inference_mode()
    def predict(self, image, floor=0.05):
        result = self.wrapper.predict(
            source=image.convert("RGB"),
            conf=floor,
            verbose=False,
            device=self.device,
        )[0]
        if result.boxes is None or len(result.boxes) == 0:
            return []
        boxes = result.boxes.xyxy.cpu().tolist()
        scores = result.boxes.conf.cpu().tolist()
        cls_ids = result.boxes.cls.cpu().tolist() if result.boxes.cls is not None else [0] * len(boxes)
        mapped = [1 if int(c) == 1 else 0 for c in cls_ids]
        return list(zip(boxes, scores, mapped))

    def optimizer(self, lr):
        from copy import deepcopy
        from ultralytics.cfg import get_cfg

        # Inference can fuse layers in place, so start training from the saved parent.
        source = self.factory(str(self.checkpoint)).model
        from ultralytics.nn.tasks import DetectionModel, RTDETRDetectionModel

        network = RTDETRDetectionModel if self.kind == "rtdetr" else DetectionModel
        try:
            self.net = network(deepcopy(source.yaml), nc=2, verbose=False)
            self.net.nc = 2
            self.net.names = {0: "whole_cell", 1: "fragment"}
            self.net.load(source)
            self.train_nc = 2
        except Exception:
            self.net = network(deepcopy(source.yaml), nc=1, verbose=False)
            self.net.nc = 1
            self.net.names = {0: "cell"}
            self.net.load(source)
            self.train_nc = 1
        self.net.args = get_cfg()
        self.net.to(self.device).train()
        return torch.optim.AdamW(self.net.parameters(), lr=lr)

    def train_step(self, image, xyxy, optimizer, clipped=(), classes=None):
        pixels, boxes = training_input(image, xyxy, 640, self.device)
        ids = list(classes or [0] * len(xyxy))
        if getattr(self, "train_nc", 1) < 2:
            ids = [0] * len(xyxy)
        cls = boxes.new_tensor(ids, dtype=torch.float32).reshape(-1, 1)
        batch = dict(img=pixels, bboxes=boxes, cls=cls,
                     batch_idx=boxes.new_zeros(len(boxes), dtype=torch.long))
        loss, _ = self.net.loss(batch)
        return update(loss.sum(), self.net, optimizer)

    def save(self, path):
        self.net.criterion = None
        args = vars(self.net.args).copy()
        self.net.args = args
        torch.save({"model": self.net.cpu().float().eval(), "train_args": args}, path)


def training_input(image, xyxy, size, device):
    from torchvision.transforms import functional as F

    width, height = image.size
    tensor = F.resize(F.to_tensor(image.convert("RGB")), [size, size]).to(device)
    boxes = torch.as_tensor(xyxy, device=device, dtype=torch.float32).reshape(-1, 4)
    boxes = box_convert(boxes, "xyxy", "cxcywh") / boxes.new_tensor([width,height,width,height])
    return tensor.unsqueeze(0), boxes


def update(loss, net, optimizer):
    if not torch.isfinite(loss):
        raise ValueError("Non-finite box training loss")
    optimizer.zero_grad(set_to_none=True)
    loss.backward()
    torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
    optimizer.step()
    return loss.detach().item()


class RFDetr:
    def __init__(self, checkpoint, device):
        from rfdetr import RFDETRSmall

        self.device = device
        self.model = RFDETRSmall(pretrain_weights=str(checkpoint), device=device)
        self.net = self.model.model.model

    @torch.inference_mode()
    def predict(self, image, floor=0.05):
        result = self.model.predict(image.convert("RGB"), threshold=floor)
        if self.net.class_embed.weight.shape[0] == 2:
            result = result[result.class_id == 1]
            classes = [0] * len(result.xyxy)
        else:
            classes = [1 if int(c) == 1 else 0 for c in result.class_id.tolist()]
        return list(zip(result.xyxy.tolist(), result.confidence.tolist(), classes))

    def optimizer(self, lr):
        from rfdetr.models import build_criterion_and_postprocessors

        base = self.model.model
        base.args.num_classes = 1
        base.reinitialize_detection_head(2)
        self.criterion, _ = build_criterion_and_postprocessors(base.args)
        self.criterion.to(self.device)
        self.net.train()
        return torch.optim.AdamW(self.net.parameters(), lr=lr)

    def train_step(self, image, xyxy, optimizer, clipped=(), classes=None):
        from torchvision.transforms.functional import normalize
        del classes

        pixels, boxes = training_input(image, xyxy, self.model.model.resolution, self.device)
        pixels = normalize(pixels, self.model.means, self.model.stds)
        targets = [dict(boxes=boxes, labels=boxes.new_ones(len(boxes), dtype=torch.long))]
        terms = self.criterion(self.net(pixels, targets), targets)
        weights = self.criterion.weight_dict
        loss = sum(terms[k] * weights[k] for k in terms if k in weights)
        return update(loss, self.net, optimizer)

    def save(self, path):
        torch.save({"model": self.net.state_dict()}, path)


def load_detector(family, runtime, checkpoint):
    import os

    force_cpu = os.environ.get("PIXCELL_FORCE_CPU", "").strip() in {"1", "true", "yes"}
    device = "cpu" if force_cpu or not torch.cuda.is_available() else "cuda"
    runtime = Path(runtime)
    checkpoint = Path(checkpoint)
    if family == "bbbc-yolov5":
        return AstrocyteYOLO(runtime, checkpoint, device), "yolov5-v6.1", "rgb-640-unit"
    if family == "yolo11":
        return (
            UltralyticsBoxDetector(checkpoint, device, "yolo11"),
            "ultralytics-yolo11",
            "rgb-640-ultralytics",
        )
    if family == "rtdetr":
        return (
            UltralyticsBoxDetector(checkpoint, device, "rtdetr"),
            "ultralytics-rtdetr",
            "rgb-640-ultralytics",
        )
    if family == "rfdetr-small":
        return RFDetr(checkpoint, device), "rfdetr-1.3.0", "rfdetr-small-rgb"
    raise ValueError(f"Unknown detector family {family}")
