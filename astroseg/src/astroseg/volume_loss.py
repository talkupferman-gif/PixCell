"""Masked set matching, per-cell soft skeleton overlap and identity supervision."""

from __future__ import annotations

import numpy as np
import torch
from torch.nn import functional as F
from scipy.optimize import linear_sum_assignment


def soft_skeleton(value, iterations=8):
    # Slice-wise skeleton preserves lateral branches under anisotropic sampling.
    shape = value.shape
    value = value.reshape(-1, 1, *shape[-2:])

    def erode(x):
        return torch.minimum(
            -F.max_pool2d(-x, (3, 1), 1, (1, 0)), -F.max_pool2d(-x, (1, 3), 1, (0, 1))
        )

    opened = F.max_pool2d(erode(value), 3, 1, 1)
    skeleton = F.relu(value - opened)
    for _ in range(iterations):
        value = erode(value)
        delta = F.relu(value - F.max_pool2d(erode(value), 3, 1, 1))
        skeleton = skeleton + F.relu(delta - skeleton * delta)
    return skeleton.reshape(shape)


def _legacy_volume_loss(
    output, targets, connectivity_weight=0.5, association_weight=0.1
):
    from .volume_grades import NEGATIVE_GRADES, PRESENCE_GRADES, SHAPE_GRADES, WEIGHT

    total = output["mask_logits"].sum() * 0
    stats = {"matched_iou": 0.0, "connectivity_loss": 0.0, "association_loss": 0.0}
    for batch, target in enumerate(targets):
        logits = output["mask_logits"][batch].float()
        device = logits.device
        valid = target["valid"].to(device).float()
        truth = target["masks"].to(device).float()
        somas = target["somas"].to(device).float()
        known = target["soma_known"].to(device)
        if "grades" in target and len(target["grades"]):
            grades = target["grades"].to(device).long()
        else:
            grades = torch.full((len(truth),), 5, device=device, dtype=torch.long)
        q, count = len(logits), len(truth)
        if count > q:
            raise ValueError("Annotation count exceeds query capacity")
        if not valid.any():
            continue
        # Grade 1 negatives must not erase overlapping positives.
        negative = torch.zeros_like(valid)
        positive_union = torch.zeros_like(valid)
        for i in range(count):
            g = int(grades[i].item())
            if g in NEGATIVE_GRADES:
                negative = torch.maximum(negative, truth[i] * valid)
            if g in PRESENCE_GRADES:
                positive_union = torch.maximum(positive_union, truth[i] * valid)
        negative = negative * (1 - positive_union)

        probability = logits.sigmoid() * valid
        ground = truth * valid
        with torch.no_grad():
            intersection = probability.flatten(1) @ ground.flatten(1).T
            union = (
                probability.flatten(1).sum(1)[:, None]
                + ground.flatten(1).sum(1)[None]
                - intersection
            )
            iou = intersection / union.clamp_min(1e-6)
            # Prefer matching presence/shape grades; negatives stay unmatched positives.
            cost = (1 - iou).cpu().numpy()
            for j in range(count):
                if int(grades[j].item()) in NEGATIVE_GRADES:
                    cost[:, j] = 1e3
            rows, cols = linear_sum_assignment(cost)
            keep = [
                (r, c)
                for r, c in zip(rows, cols)
                if int(grades[c].item()) in PRESENCE_GRADES
            ]
            rows = np.array([r for r, _ in keep], dtype=int)
            cols = np.array([c for _, c in keep], dtype=int)
        object_target = torch.zeros(q, device=device)
        if len(rows):
            object_target[rows] = 1
        loss = F.binary_cross_entropy_with_logits(
            output["objectness_logits"][batch].float(), object_target
        )
        if negative.any():
            # Push all queries away from rejected proposal regions.
            punish = (probability * negative).sum() / negative.sum().clamp_min(1)
            loss += punish
        semantics = output["semantic_logits"][batch].float().permute(1, 0, 2, 3)
        shape_truth = (
            truth[[i for i in range(count) if int(grades[i].item()) in SHAPE_GRADES]]
            if count
            else truth[:0]
        )
        union_mask = shape_truth.any(0).float() if len(shape_truth) else positive_union
        soma = somas.any(0).float() if count else torch.zeros_like(valid)
        # Unknown somas only mask their own cell pixels, preserving known background.
        unknown = (
            truth[~known].any(0) if count else torch.zeros_like(valid, dtype=torch.bool)
        )
        soma_valid = valid * (~unknown)
        loss += (
            F.binary_cross_entropy_with_logits(semantics[0], soma, reduction="none")
            * soma_valid
        ).sum() / soma_valid.sum().clamp_min(1)
        loss += (
            F.binary_cross_entropy_with_logits(
                semantics[1], union_mask, reduction="none"
            )
            * valid
        ).sum() / valid.sum().clamp_min(1)
        if len(rows):
            weights = torch.tensor(
                [WEIGHT.get(int(grades[c].item()), 1.0) for c in cols],
                device=device,
            )
            shape_mask = torch.tensor(
                [int(grades[c].item()) in SHAPE_GRADES for c in cols],
                device=device,
            )
            p, t = probability[rows], ground[cols]
            ce = F.binary_cross_entropy_with_logits(
                logits[rows], truth[cols], reduction="none"
            )
            pt = torch.where(
                truth[cols].bool(), logits[rows].sigmoid(), 1 - logits[rows].sigmoid()
            )
            # Grade 3: presence matched via objectness; skip precise shape CE/Dice/skel.
            if shape_mask.any():
                sm = shape_mask.float()[:, None, None, None]
                w = weights.float()[:, None, None, None]
                loss += (
                    2
                    * (ce * (1 - pt).pow(2) * valid * sm * w).sum()
                    / (valid.sum() * shape_mask.sum()).clamp_min(1)
                )
                dice = 1 - (2 * (p * t).flatten(1).sum(1) + 1) / (
                    p.flatten(1).sum(1) + t.flatten(1).sum(1) + 1
                )
                loss += (
                    dice * weights * shape_mask.float()
                ).sum() / shape_mask.sum().clamp_min(1)
                ps, ts = soft_skeleton(p), soft_skeleton(t)
                precision = (ps * t).flatten(1).sum(1) / ps.flatten(1).sum(1).clamp_min(
                    1e-6
                )
                recall = (ts * p).flatten(1).sum(1) / ts.flatten(1).sum(1).clamp_min(
                    1e-6
                )
                connectivity = 1 - (2 * precision * recall + 1e-6) / (
                    precision + recall + 1e-6
                )
                loss += connectivity_weight * (
                    (connectivity * weights * shape_mask.float()).sum()
                    / shape_mask.sum().clamp_min(1)
                )
                stats["connectivity_loss"] += float(
                    (connectivity * shape_mask.float()).mean().detach()
                )
            stats["matched_iou"] += float(iou[rows, cols].mean())
        # Positive pairs: the same annotated cell in different planes. Negatives:
        # different cell IDs in this slab. Pool only supported, unambiguous voxels.
        embeddings = output["embeddings"][batch].float()
        vectors, identities = [], []
        overlap = (
            truth.sum(0) > 1 if count else torch.zeros_like(valid, dtype=torch.bool)
        )
        for identity in range(count):
            for plane in range(truth.shape[1]):
                mask = ground[identity, plane] * (~overlap[plane])
                if mask.any():
                    vectors.append(
                        F.normalize(
                            (embeddings[plane] * mask).sum((-2, -1)) / mask.sum(), dim=0
                        )
                    )
                    identities.append(identity)
        if len(vectors) > 1:
            vectors = torch.stack(vectors)
            similarity = vectors @ vectors.T / 0.1
            ids = torch.tensor(identities, device=device)
            eye = torch.eye(len(ids), device=device, dtype=torch.bool)
            positive = (ids[:, None] == ids[None]) & ~eye
            anchors = positive.any(1)
            if anchors.any():
                logprob = similarity - torch.logsumexp(
                    similarity.masked_fill(eye, -1e4), 1, keepdim=True
                )
                association = -(logprob * positive).sum(1) / positive.sum(1).clamp_min(
                    1
                )
                association = association[anchors].mean()
                loss += association_weight * association
                stats["association_loss"] += float(association.detach())
        total += loss
    return total / max(1, len(targets)), {
        k: v / max(1, len(targets)) for k, v in stats.items()
    }


def volume_loss(output, targets, connectivity_weight=0.5, association_weight=0.1):
    from .volume_supervision import volume_loss as implementation

    return implementation(output, targets, connectivity_weight, association_weight)
