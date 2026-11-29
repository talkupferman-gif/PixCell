"""Hungarian-matched objectives with process weighting and Omnipose gradients."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import torch
from scipy.optimize import linear_sum_assignment
from torch import nn
from torch.nn import functional as F


def dice_loss(logits: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    probability, target = logits.sigmoid().flatten(1), target.flatten(1)
    return 1 - (2 * (probability * target).sum(1) + 1) / (probability.sum(1) + target.sum(1) + 1)


def focal_bce_with_logits(
    logits: torch.Tensor,
    target: torch.Tensor,
    gamma: float = 2.0,
    alpha: float = 0.25,
) -> torch.Tensor:
    """Focal BCE to emphasize hard / thin-process pixels."""
    probability = logits.sigmoid()
    ce = F.binary_cross_entropy_with_logits(logits, target, reduction="none")
    p_t = probability * target + (1 - probability) * (1 - target)
    alpha_t = alpha * target + (1 - alpha) * (1 - target)
    return (alpha_t * (1 - p_t).pow(gamma) * ce).mean()


@dataclass
class MatchStats:
    matched: int = 0
    targets: int = 0
    mean_iou: float = 0.0


class SetInstanceLoss(nn.Module):
    def __init__(
        self,
        semantic_weight: float = 1.0,
        mask_weight: float = 2.0,
        distance_weight: float = 1.0,
        gradient_weight: float = 0.5,
        process_weight: float = 2.0,
        focal_gamma: float = 2.0,
    ) -> None:
        super().__init__()
        self.semantic_weight = semantic_weight
        self.mask_weight = mask_weight
        self.distance_weight = distance_weight
        self.gradient_weight = gradient_weight
        self.process_weight = process_weight
        self.focal_gamma = focal_gamma
        self.last_stats = MatchStats()

    @staticmethod
    def match(prediction: torch.Tensor, target: torch.Tensor) -> tuple[np.ndarray, np.ndarray, float]:
        """Match queries to cells using detached soft-mask IoU; return mean IoU."""
        with torch.no_grad():
            pred, truth = prediction.sigmoid().flatten(1), target.flatten(1)
            intersection = pred @ truth.T
            union = pred.sum(1, keepdim=True) + truth.sum(1).unsqueeze(0) - intersection
            iou = intersection / union.clamp_min(1e-6)
            cost = (1 - iou).cpu().numpy()
            rows, cols = linear_sum_assignment(cost)
            mean_iou = float(iou[rows, cols].mean().item()) if len(rows) else 0.0
        return rows, cols, mean_iou

    def forward(self, output: dict[str, torch.Tensor], target: dict[str, torch.Tensor]) -> torch.Tensor:
        soma = target["semantic"][:, 0:1]
        process = target["semantic"][:, 1:2]
        semantic_logits = output["semantic_logits"]
        semantic = focal_bce_with_logits(semantic_logits[:, 0:1], soma, gamma=self.focal_gamma)
        semantic = semantic + self.process_weight * focal_bce_with_logits(
            semantic_logits[:, 1:2], process, gamma=self.focal_gamma, alpha=0.5
        )
        semantic = semantic + dice_loss(semantic_logits[:, 1], process[:, 0]).mean() * self.process_weight

        object_target = torch.zeros_like(output["objectness_logits"])
        mask_loss = torch.zeros((), device=semantic.device)
        distance_loss = torch.zeros((), device=semantic.device)
        gradient_loss = torch.zeros((), device=semantic.device)
        examples = 0
        matched = 0
        targets = 0
        iou_total = 0.0
        for batch_index, count in enumerate(target["counts"].tolist()):
            if not count:
                continue
            masks = target["masks"][batch_index, :count]
            fields = target["distance"][batch_index, :count]
            rows, columns, mean_iou = self.match(output["mask_logits"][batch_index], masks)
            rows_t = torch.as_tensor(rows, device=semantic.device)
            columns_t = torch.as_tensor(columns, device=semantic.device)
            object_target[batch_index, rows_t] = 1
            predicted_masks = output["mask_logits"][batch_index, rows_t]
            matched_truth = masks[columns_t]
            mask_loss = mask_loss + focal_bce_with_logits(predicted_masks, matched_truth, gamma=self.focal_gamma)
            mask_loss = mask_loss + dice_loss(predicted_masks, matched_truth).mean()
            distance_loss = distance_loss + F.smooth_l1_loss(
                output["distance"][batch_index, rows_t] * matched_truth,
                fields[columns_t],
            )
            if "gradients" in output and "gradients" in target:
                pred_g = output["gradients"][batch_index, rows_t]
                true_g = target["gradients"][batch_index, columns_t]
                gradient_loss = gradient_loss + F.smooth_l1_loss(pred_g * matched_truth[:, None], true_g)
            examples += 1
            matched += len(rows)
            targets += count
            iou_total += mean_iou
        objectness = F.binary_cross_entropy_with_logits(output["objectness_logits"], object_target)
        self.last_stats = MatchStats(
            matched=matched,
            targets=targets,
            mean_iou=iou_total / max(examples, 1),
        )
        return (
            self.semantic_weight * semantic
            + objectness
            + self.mask_weight * mask_loss / max(examples, 1)
            + self.distance_weight * distance_loss / max(examples, 1)
            + self.gradient_weight * gradient_loss / max(examples, 1)
        )


def consistency_loss(student: dict[str, torch.Tensor], teacher: dict[str, torch.Tensor]) -> torch.Tensor:
    """EMA teacher consistency on semantic probabilities and mean mask presence."""
    student_sem = student["semantic_logits"].sigmoid()
    teacher_sem = teacher["semantic_logits"].sigmoid().detach()
    student_mask = student["mask_logits"].sigmoid().mean(1)
    teacher_mask = teacher["mask_logits"].sigmoid().mean(1).detach()
    return F.mse_loss(student_sem, teacher_sem) + F.mse_loss(student_mask, teacher_mask)
