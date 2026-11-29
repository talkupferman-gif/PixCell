"""Grade-aware shape, presence and protected negative supervision."""

import torch
from torch.nn import functional as F
from scipy.optimize import linear_sum_assignment
from .volume_loss import soft_skeleton


def volume_loss(output, targets, connectivity_weight=0.5, association_weight=0.1):
    total = output["mask_logits"].sum() * 0
    stats = {"matched_iou": 0.0, "connectivity_loss": 0.0, "association_loss": 0.0}
    for batch, target in enumerate(targets):
        logits = output["mask_logits"][batch].float()
        device = logits.device
        truth = target["masks"].to(device).float()
        somas = target["somas"].to(device).float()
        known = target["soma_known"].to(device)
        grades = target.get("grades", torch.full((len(truth),), 5)).to(device).long()
        valid = target["valid"].to(device).bool()
        uncertain = target.get("uncertain", torch.zeros_like(valid)).to(device).bool()
        support = target.get("support", valid).to(device).bool() & ~uncertain
        shape = (grades == 4) | (grades == 5)
        present = grades >= 3

        def union(which):
            return (
                truth[which].bool().any(0) if which.any() else torch.zeros_like(valid)
            )

        partial = union(grades == 3)
        ignored = union((grades == 0) | (grades == 2))
        positive = union(shape)
        domain = ((valid & ~(partial | ignored)) | (positive & support)) & support
        negative = union(grades == 1) & support & ~union(present)
        ids = torch.where(present & (truth * support).flatten(1).any(1))[0]
        if len(ids) > len(logits):
            raise ValueError("Positive instances exceed query capacity")
        probability = logits.sigmoid()
        rows = []
        columns = []
        if len(ids):
            with torch.no_grad():
                p = (probability * support).flatten(1)
                t = (truth[ids] * support).flatten(1)
                inter = p @ t.T
                iou = inter / (p.sum(1)[:, None] + t.sum(1)[None] - inter).clamp_min(
                    1e-6
                )
                rows, cols = linear_sum_assignment((1 - iou).cpu().numpy())
                columns = ids[torch.as_tensor(cols, device=device)]
                stats["matched_iou"] += float(iou[rows, cols].mean())
        loss = logits.sum() * 0
        if len(rows):
            loss += F.softplus(-output["objectness_logits"][batch, rows].float()).mean()
        if (
            support.any()
            and torch.equal(domain, support)
            and not partial.any()
            and not ignored.any()
        ):
            unmatched = torch.ones(len(logits), device=device, dtype=torch.bool)
            unmatched[rows] = False
            if unmatched.any():
                loss += F.softplus(
                    output["objectness_logits"][batch, unmatched].float()
                ).mean()
        semantic = output["semantic_logits"][batch].float().permute(1, 0, 2, 3)
        weights = torch.ones_like(valid, dtype=torch.float32)
        weights[union(grades == 4) & ~union(grades == 5)] = 0.5
        if domain.any():
            soma = (
                somas[shape & known].bool().any(0).float()
                if (shape & known).any()
                else torch.zeros_like(weights)
            )
            sd = domain & ~union(shape & ~known)
            loss += (
                F.binary_cross_entropy_with_logits(
                    semantic[1], positive.float(), reduction="none"
                )
                * domain
                * weights
            ).sum() / domain.sum().clamp_min(1)
            loss += (
                F.binary_cross_entropy_with_logits(semantic[0], soma, reduction="none")
                * sd
                * weights
            ).sum() / sd.sum().clamp_min(1)
        if negative.any():
            loss += (F.softplus(semantic[1]) * negative).sum() / negative.sum()
            loss += (probability * negative).sum() / (negative.sum() * len(logits))
        for row, column in zip(rows, columns):
            if int(grades[column]) not in (4, 5):
                continue
            weight = 1.0 if int(grades[column]) == 5 else 0.5
            t = truth[column] * support
            p = probability[row] * domain
            ce = (
                F.binary_cross_entropy_with_logits(
                    logits[row], truth[column], reduction="none"
                )
                * domain
            ).sum() / domain.sum().clamp_min(1)
            dice = 1 - (2 * (p * t).sum() + 1) / (p.sum() + t.sum() + 1)
            ps, ts = soft_skeleton(p), soft_skeleton(t * domain)
            precision = (ps * t).sum() / ps.sum().clamp_min(1e-6)
            recall = (ts * p).sum() / ts.sum().clamp_min(1e-6)
            topology = 1 - (2 * precision * recall + 1e-6) / (precision + recall + 1e-6)
            loss += (
                weight
                * (2 * ce + dice + connectivity_weight * topology)
                / max(1, int(shape.sum()))
            )
            stats["connectivity_loss"] += float(topology.detach()) / max(
                1, int(shape.sum())
            )
        # Trusted same-cell embeddings connect planes without learning ignored masks.
        embedding = output["embeddings"][batch].float()
        vectors = []
        identities = []
        overlap = truth[shape].sum(0) > 1 if shape.any() else torch.zeros_like(valid)
        for identity in torch.where(shape)[0]:
            for plane in range(valid.shape[0]):
                mask = truth[identity, plane] * domain[plane] * (~overlap[plane])
                if mask.any():
                    vectors.append(
                        F.normalize(
                            (embedding[plane] * mask).sum((-2, -1)) / mask.sum(), dim=0
                        )
                    )
                    identities.append(int(identity))
        if len(vectors) > 1:
            vectors = torch.stack(vectors)
            similarity = vectors @ vectors.T / 0.1
            labels = torch.tensor(identities, device=device)
            eye = torch.eye(len(labels), device=device, dtype=torch.bool)
            pairs = (labels[:, None] == labels[None]) & ~eye
            anchors = pairs.any(1)
            if anchors.any():
                logprob = similarity - torch.logsumexp(
                    similarity.masked_fill(eye, -1e4), 1, keepdim=True
                )
                association = (-(logprob * pairs).sum(1) / pairs.sum(1).clamp_min(1))[
                    anchors
                ].mean()
                loss += association_weight * association
                stats["association_loss"] += float(association.detach())
        scale = float(target.get("loss_scale", 1.0))
        if not 0 <= scale <= 1:
            raise ValueError("Invalid annotation supervision scale")
        total += loss * scale
    return total / max(1, len(targets)), {
        k: v / max(1, len(targets)) for k, v in stats.items()
    }
