"""Pilot metrics; no test-set threshold tuning or claim of biological validation."""

import numpy as np
import torch
from scipy.optimize import linear_sum_assignment
from skimage.morphology import skeletonize

from .data import Examples
from .io import atomic_json
from .predict import decode
from .train import device_for, forward, load_model


def evaluate(
    checkpoint,
    dataset,
    output,
    *,
    split="val",
    samples=100,
    threshold=0.5,
    device="auto",
):
    from pathlib import Path

    if split not in {"val", "test"} or samples < 1 or not 0 < threshold < 1:
        raise ValueError("Evaluate validation or held-out test donors")
    dev = device_for(device)
    model, cfg, ckpt = load_model(checkpoint, dev)
    data = Examples(
        dataset,
        cfg.stage,
        split=split,
        samples=samples,
        size=cfg.size,
        depth=cfg.depth,
        seed=cfg.seed,
        signal_max=cfg.signal_max,
        overlap=cfg.overlap,
        margin=cfg.margin,
        detector_scale=cfg.detector_scale,
    )
    if set(ckpt["donors"]["train"]) & {e["donor_id"] for e in data.entries}:
        raise ValueError("Evaluation donors appeared in checkpoint training")
    rows = []
    with data, torch.inference_mode():
        for i in range(len(data)):
            batch = {k: v[None].to(dev) for k, v in data[i].items()}
            pred = forward(model, cfg.stage, batch)
            if cfg.stage == "segmenter":
                if int(batch["grade"][0]) not in {4, 5}:
                    continue
                known = batch["known"][0].cpu().numpy()
                truth = (batch["mask"][0].cpu().numpy() > 0) & known
                mask = (
                    pred["mask_logits"][0].sigmoid().cpu().numpy() >= threshold
                ) & known
                if not known.any():
                    continue
                sk = np.stack([skeletonize(t) for t in truth])
                rows.append(
                    dict(
                        dice=float(
                            (2 * (mask & truth).sum() + 1)
                            / (mask.sum() + truth.sum() + 1)
                        ),
                        centerline_recall=float((mask & sk).sum() / max(sk.sum(), 1)),
                        valid_pixels=int(known.sum()),
                        gt_pixels=int(truth.sum()),
                        predicted_pixels=int(mask.sum()),
                    )
                )
            else:
                predictions = list(decode(pred, threshold))
                valid = batch["valid"][0].cpu().numpy()
                y, x = np.where((batch["heat"][0].cpu().numpy() > 0) & valid)
                offsets = batch["offsets"][0].cpu().numpy()
                truth = (
                    np.stack([x, y], 1) * 4 + offsets[:, y, x].T * 4
                    if len(x)
                    else np.empty((0, 2))
                )
                pp = np.array(
                    [
                        p["target_xy"]
                        for p in predictions
                        if valid[
                            min(int(p["target_xy"][1] / 4), valid.shape[0] - 1),
                            min(int(p["target_xy"][0] / 4), valid.shape[1] - 1),
                        ]
                    ]
                ).reshape(-1, 2)
                matches = 0
                if len(truth) and len(pp):
                    distances = np.linalg.norm(truth[:, None] - pp[None], axis=-1)
                    a, b = linear_sum_assignment(distances)
                    matches = int((distances[a, b] <= 8).sum())
                # Unlabeled territory must not count as a false positive.
                reviewed_predictions = len(pp)
                rows.append(
                    dict(
                        matches=matches,
                        targets=len(truth),
                        predictions_in_reviewed_regions=reviewed_predictions,
                    )
                )
    metrics = {}
    if cfg.stage == "segmenter" and rows:
        metrics = {
            k: float(np.mean([r[k] for r in rows]))
            for k in ("dice", "centerline_recall")
        }
    elif rows:
        matched = sum(r["matches"] for r in rows)
        metrics = dict(
            target_recall=matched / max(sum(r["targets"] for r in rows), 1),
            target_precision=matched
            / max(sum(r["predictions_in_reviewed_regions"] for r in rows), 1),
        )
    atomic_json(
        Path(output),
        dict(
            stage=cfg.stage,
            split=split,
            threshold=threshold,
            examples=len(rows),
            metrics=metrics,
            limitations="Crop metrics only; full-stack ownership, branch thickness, false joins and morphology require a locked expert pilot.",
            rows=rows,
        ),
    )
    return output
