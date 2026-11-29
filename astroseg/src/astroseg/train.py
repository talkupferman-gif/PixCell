"""Mixed-precision training with validation, EMA teacher, and config logging."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader

from .config import TrainConfig
from .data import AstrocyteDataset, collate
from .ema import EMATeacher
from .losses import SetInstanceLoss, consistency_loss
from .model import QueryAstroSeg


def _run_epoch(
    model: QueryAstroSeg,
    loader: DataLoader,
    criterion: SetInstanceLoss,
    device: torch.device,
    optimizer: torch.optim.Optimizer | None,
    scaler: torch.amp.GradScaler,
    teacher: EMATeacher | None = None,
    consistency_weight: float = 0.0,
) -> tuple[float, float]:
    training = optimizer is not None
    model.train(training)
    total = 0.0
    iou_total = 0.0
    steps = 0
    for batch in loader:
        batch = {key: value.to(device, non_blocking=True) for key, value in batch.items()}
        if training:
            optimizer.zero_grad(set_to_none=True)
        with torch.autocast(device_type=device.type, dtype=torch.float16, enabled=device.type == "cuda"):
            output = model(batch["image"])
            labeled = ~batch["unlabeled"]
            if labeled.any():
                labeled_output = {key: value[labeled] for key, value in output.items()}
                labeled_batch = {
                    "masks": batch["masks"][labeled],
                    "distance": batch["distance"][labeled],
                    "gradients": batch["gradients"][labeled],
                    "semantic": batch["semantic"][labeled],
                    "counts": batch["counts"][labeled],
                }
                loss = criterion(labeled_output, labeled_batch)
            else:
                loss = torch.zeros((), device=device)
            if teacher is not None and consistency_weight > 0 and batch["unlabeled"].any():
                with torch.no_grad():
                    teacher_out = teacher.model(batch["image"])
                loss = loss + consistency_weight * consistency_loss(output, teacher_out)
        if training and float(loss.detach()) > 0:
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(optimizer)
            scaler.update()
            if teacher is not None:
                teacher.update(model)
        total += float(loss.detach())
        iou_total += criterion.last_stats.mean_iou
        steps += 1
    return total / max(steps, 1), iou_total / max(steps, 1)


def train(
    manifest: str,
    run: str,
    config: TrainConfig | None = None,
    stain_matrix: str | None = None,
    **overrides: object,
) -> Path:
    cfg = config or TrainConfig()
    for key, value in overrides.items():
        if hasattr(cfg, key) and value is not None:
            setattr(cfg, key, value)
    torch.manual_seed(cfg.seed)
    np.random.seed(cfg.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    cache = cfg.feature_cache or None
    train_data = AstrocyteDataset(
        manifest,
        "train",
        cfg.patch_size,
        cfg.queries,
        stain_matrix=stain_matrix,
        seed=cfg.seed,
        use_macenko=cfg.use_macenko,
        augment=cfg.augment,
        feature_cache=cache,
        modality=cfg.modality,
        engineered_features=cfg.engineered_features,
    )
    train_loader = DataLoader(
        train_data,
        batch_size=cfg.batch_size,
        shuffle=True,
        collate_fn=collate,
        num_workers=0,
        pin_memory=device.type == "cuda",
    )
    try:
        val_data = AstrocyteDataset(
            manifest,
            "val",
            cfg.patch_size,
            cfg.queries,
            stain_matrix=stain_matrix,
            seed=cfg.seed + 1,
            use_macenko=cfg.use_macenko,
            augment=False,
            feature_cache=cache,
            modality=cfg.modality,
            engineered_features=cfg.engineered_features,
        )
        val_loader = DataLoader(val_data, batch_size=cfg.batch_size, shuffle=False, collate_fn=collate, num_workers=0)
    except ValueError:
        val_loader = None

    channels = train_data[0]["image"].shape[0]
    model = QueryAstroSeg(channels, width=cfg.width, queries=cfg.queries, deep=cfg.deep).to(device)
    teacher = EMATeacher(model, decay=cfg.ema_decay) if cfg.consistency_weight > 0 else None
    optimizer = torch.optim.AdamW(model.parameters(), lr=cfg.lr, weight_decay=1e-4)
    criterion = SetInstanceLoss(process_weight=cfg.process_weight, gradient_weight=cfg.gradient_weight)
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")
    destination = Path(run)
    destination.mkdir(parents=True, exist_ok=True)
    cfg.dump(destination / "config.yaml")
    best = float("inf")
    best_path = destination / "best.pt"
    history: list[dict[str, float]] = []
    for epoch in range(1, cfg.epochs + 1):
        train_data.set_epoch(epoch)
        train_loss, train_iou = _run_epoch(
            model,
            train_loader,
            criterion,
            device,
            optimizer,
            scaler,
            teacher=teacher,
            consistency_weight=cfg.consistency_weight,
        )
        if val_loader is not None:
            val_loss, val_iou = _run_epoch(model, val_loader, criterion, device, None, scaler)
        else:
            val_loss, val_iou = train_loss, train_iou
        matrix = train_data.stain_matrix
        if matrix is None:
            sample = train_data.rows[0].get("stain_matrix_path") or ""
            matrix = np.load(sample) if sample else None
        payload = {
            "model": model.state_dict(),
            "input_channels": channels,
            "queries": cfg.queries,
            "width": cfg.width,
            "deep": cfg.deep,
            "epoch": epoch,
            "loss": train_loss,
            "val_loss": val_loss,
            "train_iou": train_iou,
            "val_iou": val_iou,
            "stain_matrix": matrix,
            "patch_size": cfg.patch_size,
            "use_macenko": cfg.use_macenko,
            "modality": cfg.modality,
            "engineered_features": cfg.engineered_features,
            "config": cfg.__dict__,
        }
        torch.save(payload, destination / "last.pt")
        if val_loss <= best:
            best = val_loss
            torch.save(payload, best_path)
        history.append(
            {"epoch": epoch, "train_loss": train_loss, "val_loss": val_loss, "train_iou": train_iou, "val_iou": val_iou}
        )
        (destination / "history.json").write_text(json.dumps(history, indent=2), encoding="utf-8")
        print(
            f"epoch={epoch} train_loss={train_loss:.5f} val_loss={val_loss:.5f} "
            f"train_iou={train_iou:.3f} val_iou={val_iou:.3f}"
        )
    return best_path
