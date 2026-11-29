"""CellFinder v1.2 box adapter. Model windows always span 1024 level-zero pixels."""

from pathlib import Path
from types import ModuleType, SimpleNamespace
import sys

import numpy as np
import torch
import yaml
from torchvision.ops import box_convert, generalized_box_iou, sigmoid_focal_loss
from scipy.optimize import linear_sum_assignment

REVISION = "362a8e521bcd7313d5cb280bcd4cfc12977c1e9f"
PREPROCESS = "native-rgb-per-channel-minmax-v1"
WINDOW = 1024


class CellFinder:
    def __init__(self, runtime, checkpoint):
        runtime = Path(runtime)
        # Import the detector subpackage without importing the optional WSI mask pipeline.
        source = runtime / "upstream" / "cellSAM"
        package = ModuleType("_astroseg_cellsam")
        package.__path__ = [str(source)]
        sys.modules[package.__name__] = package
        sys.path.insert(0, str(runtime / "sam"))
        from _astroseg_cellsam.AnchorDETR.models import build_inference_model

        args = SimpleNamespace(
            **yaml.safe_load((source / "modelconfig.yaml").read_text())
        )
        self.net, self.post = build_inference_model(args)
        weights = torch.load(checkpoint, map_location="cpu", weights_only=True)
        weights = weights.get("state_dict", weights)
        prefix = "cellfinder.decode_head."
        state = {
            k[len(prefix) :]: v for k, v in weights.items() if k.startswith(prefix)
        }
        self.net.load_state_dict(state, strict=True)
        self.net.cuda().eval()

    def tensor(self, image):
        pixels = (
            torch.from_numpy(np.array(image.convert("RGB")))
            .cuda()
            .permute(2, 0, 1)
            .float()
        )
        if pixels.shape[1:] != (WINDOW, WINDOW):
            raise ValueError("Expected a padded 1024-pixel model window")

        # Upstream SAM and ImageNet channelwise affine transforms followed by
        # min-max normalization. Keep their epsilon and constant-channel handling.
        def channels(values):
            return pixels.new_tensor(values)[:, None, None]

        pixels = (pixels - channels([123.675, 116.28, 103.53])) / channels(
            [58.395, 57.12, 57.375]
        )
        pixels = (pixels - channels([0.485, 0.456, 0.406])) / channels(
            [0.229, 0.224, 0.225]
        )
        low = pixels.amin((1, 2), keepdim=True)
        pixels = (pixels - low) / (pixels.amax((1, 2), keepdim=True) - low + 1e-6)
        if pixels[1].max() == 0:
            pixels[1] = pixels[2]
        if pixels[2].max() == 0:
            pixels[2] = pixels[1]
        return pixels.unsqueeze(0)

    @torch.inference_mode()
    def predict(self, image, floor=0.05):
        self.net.eval()
        outputs = self.net(self.tensor(image))
        # Both upstream score channels are ranked by its PostProcess. Keep one score per query.
        scores = outputs["pred_logits"][0].sigmoid().amax(-1)
        keep = scores >= floor
        boxes = box_convert(outputs["pred_boxes"][0][keep], "cxcywh", "xyxy") * WINDOW
        return list(zip(boxes.cpu().tolist(), scores[keep].cpu().tolist()))

    def optimizer(self, lr):
        self.net.backbone.requires_grad_(False)
        return torch.optim.AdamW(
            [p for p in self.net.parameters() if p.requires_grad], lr=lr
        )

    def train_step(self, image, xyxy, optimizer, clipped=()):
        self.net.train()
        outputs = self.net(self.tensor(image))
        logits, boxes = outputs["pred_logits"][0], outputs["pred_boxes"][0]
        target = (
            torch.as_tensor(xyxy, dtype=boxes.dtype, device=boxes.device).reshape(-1, 4)
            / WINDOW
        )
        labels = torch.zeros_like(logits)
        supervised = torch.ones(len(boxes), dtype=torch.bool, device=boxes.device)
        for a, b, c, d in clipped:
            px, py = boxes[:, 0] * WINDOW, boxes[:, 1] * WINDOW
            supervised &= ~((px >= a) & (px <= c) & (py >= b) & (py <= d))
        regression = boxes.sum() * 0
        if len(target):
            target_c = box_convert(target, "xyxy", "cxcywh")
            distance = torch.cdist(boxes, target_c, p=1)
            giou = generalized_box_iou(box_convert(boxes, "cxcywh", "xyxy"), target)
            cost = 5 * distance - 2 * giou - logits[:, 1:2].sigmoid()
            rows, cols = linear_sum_assignment(cost.detach().cpu().numpy())
            labels[rows, 1] = 1
            supervised[rows] = True
            regression = (5 * distance[rows, cols] + 2 * (1 - giou[rows, cols])).sum()
        loss = (
            sigmoid_focal_loss(logits[supervised], labels[supervised], reduction="sum")
            + regression
        ) / max(1, len(target))
        if not torch.isfinite(loss):
            raise ValueError("Non-finite detector loss")
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(self.net.parameters(), 1)
        optimizer.step()
        return loss.item()

    def save(self, path):
        torch.save(
            {
                "cellfinder.decode_head." + k: v.cpu()
                for k, v in self.net.state_dict().items()
            },
            path,
        )


FAMILIES = {"cellfinder-v1.2": CellFinder}
