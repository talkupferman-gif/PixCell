"""Independent training, validation, fine-tuning and epoch-boundary resume."""

from __future__ import annotations

import hashlib
import json
import math
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import torch
from torch.nn import functional as F
from torch.utils.data import DataLoader

from .data import Examples
from .io import atomic_json, load_dataset, stack_fingerprint
from .models import CellDetector, TargetVolumeNet


@dataclass
class TrainConfig:
    stage: str = "segmenter"
    width: int = 32
    size: int = 512
    depth: int = 3
    epochs: int = 50
    samples: int = 200
    val_samples: int = 40
    batch_size: int = 1
    lr: float = 0.0003
    seed: int = 17
    signal_max: float = 255.0
    overlap: int = 64
    margin: int = 16
    detector_scale: int = 1
    topology_weight: float = 0.15
    device: str = "auto"
    cpu_threads: int = 4

    def validate(self):
        for key in (
            "width",
            "size",
            "depth",
            "epochs",
            "samples",
            "val_samples",
            "batch_size",
            "seed",
            "overlap",
            "margin",
            "detector_scale",
            "cpu_threads",
        ):
            if type(getattr(self, key)) is not int:
                raise ValueError(f"{key} must be an integer")
        for key in ("lr", "signal_max", "topology_weight"):
            value = getattr(self, key)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{key} must be finite")
        if self.seed < 0:
            raise ValueError("seed must be nonnegative")
        if self.cpu_threads < 1:
            raise ValueError("cpu_threads must be positive")
        if (
            self.stage not in {"detector", "segmenter"}
            or self.width < 4
            or self.width % 4
        ):
            raise ValueError("Invalid stage or width (must be divisible by four)")
        if (
            self.size < 32
            or self.size > 4096
            or self.size % 8
            or self.depth < 1
            or self.depth % 2 != 1
        ):
            raise ValueError(
                "Size must be 32..4096 divisible by eight; depth must be odd"
            )
        if (
            min(
                self.epochs,
                self.samples,
                self.val_samples,
                self.batch_size,
                self.detector_scale,
            )
            < 1
            or self.lr <= 0
            or self.signal_max <= 0
        ):
            raise ValueError("Positive training settings required")
        if (
            not 0 <= self.overlap < self.size
            or self.margin < 0
            or self.topology_weight < 0
        ):
            raise ValueError("Invalid overlap/margin/topology weight")


def device_for(name):
    return (
        torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if name == "auto"
        else torch.device(name)
    )


def soft_skeleton(image, steps=10):
    def erode(x):
        return torch.minimum(
            -F.max_pool2d(-x, (3, 1), 1, (1, 0)), -F.max_pool2d(-x, (1, 3), 1, (0, 1))
        )

    sk = F.relu(image - F.max_pool2d(erode(image), 3, 1, 1))
    for _ in range(steps):
        image = erode(image)
        delta = F.relu(image - F.max_pool2d(erode(image), 3, 1, 1))
        sk = sk + F.relu(delta - sk * delta)
    return sk


def shape_loss(logits, target, known, topology_weight=0.0):
    if not known.any():
        return logits.sum() * 0
    weight = known.float()
    bce = (
        F.binary_cross_entropy_with_logits(logits, target, reduction="none") * weight
    ).sum() / weight.sum().clamp_min(1)
    p, t = logits.sigmoid() * weight, target * weight
    dice = 1 - (2 * (p * t).sum() + 1) / (p.sum() + t.sum() + 1)
    if topology_weight and t.any():
        # In-plane clDice avoids imposing isotropic connectivity on coarse focal z.
        sp, st = (
            soft_skeleton(p.reshape(-1, 1, *p.shape[-2:])),
            soft_skeleton(t.reshape(-1, 1, *t.shape[-2:])),
        )
        pp, tt = p.reshape_as(sp), t.reshape_as(st)
        prec = (sp * tt).sum() / sp.sum().clamp_min(1e-6)
        rec = (st * pp).sum() / st.sum().clamp_min(1e-6)
        dice = dice + topology_weight * (1 - 2 * prec * rec / (prec + rec + 1e-6))
    return bce + dice


def loss_for(stage, out, batch, topology_weight=0.15):
    if stage == "detector":
        logits, y, valid = out["center_logits"][:, 0], batch["heat"], batch["valid"]
        p = logits.sigmoid()
        focal = F.binary_cross_entropy_with_logits(
            logits, y, reduction="none"
        ) * torch.where(y > 0, (1 - p) ** 2, p**2)
        center = (focal * valid * batch["weights"]).sum() / (
            (y * valid).sum().clamp_min(1)
        )
        reg = batch["regression"][:, None] * batch["weights"][:, None]
        box = (
            F.smooth_l1_loss(out["extents"], batch["extents"], reduction="none") * reg
        ).sum() / reg.sum().clamp_min(1)
        pos = (y[:, None] > 0) * valid[:, None]
        offset = (
            F.l1_loss(out["offsets"], batch["offsets"], reduction="none") * pos
        ).sum() / pos.sum().clamp_min(1)
        return center + 0.1 * box + offset
    total = out["mask_logits"].sum() * 0
    for i, grade in enumerate(batch["grade"].tolist()):
        if grade in {4, 5}:
            w = 1.0 if grade == 5 else 0.5
            total = total + w * shape_loss(
                out["mask_logits"][i],
                batch["mask"][i],
                batch["known"][i],
                topology_weight,
            )
            total = total + 0.25 * w * shape_loss(
                out["soma_logits"][i], batch["soma"][i], batch["soma_known"][i]
            )
        if grade in {1, 3, 4, 5}:
            valid = (batch["presence"][i] >= 0) & out["plane_valid"][i]
            if valid.any():
                total = total + 0.2 * F.binary_cross_entropy_with_logits(
                    out["presence_logits"][i][valid], batch["presence"][i][valid]
                )
    return total / len(batch["grade"])


def forward(model, stage, batch):
    return (
        model(batch["image"])
        if stage == "detector"
        else model(
            **{
                k: batch[k]
                for k in ("image", "target_xy", "valid", "z_relative", "z_known")
            }
        )
    )


def load_model(path, device="cpu", stage=None):
    ckpt = torch.load(path, map_location="cpu", weights_only=True)
    if (
        ckpt.get("format") != "astroseg-cascade-checkpoint"
        or ckpt.get("schema_version") != 1
    ):
        raise ValueError(
            "Incompatible checkpoint; legacy AstroSeg weights are not cascade weights"
        )
    cfg = TrainConfig(**ckpt["config"])
    cfg.validate()
    if torch.device(device).type == "cpu":
        torch.set_num_threads(cfg.cpu_threads)
    if stage and stage != cfg.stage:
        raise ValueError("Wrong checkpoint stage")
    model = (CellDetector if cfg.stage == "detector" else TargetVolumeNet)(cfg.width)
    model.load_state_dict(ckpt["model"], strict=True)
    return model.to(device).eval(), cfg, ckpt


def fingerprint(dataset):
    parts = []
    for e in load_dataset(dataset):
        parts.append(
            [
                e["donor_id"],
                e["split"],
                stack_fingerprint(e["manifest"]),
                e["annotations"].read_text(),
            ]
        )
        for cell in e["labels"].get("cells", []):
            for plane in cell.get("planes", []):
                for key in ("mask_path", "soma_path", "valid_path", "uncertain_path"):
                    if plane.get(key):
                        p = e["annotations"].parent / plane[key]
                        parts.append(
                            [
                                str(p.resolve()),
                                hashlib.sha256(p.read_bytes()).hexdigest(),
                            ]
                        )
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def train(dataset, output, cfg=None, *, init_from=None, resume=False):
    with ExitStack() as resources:
        return _train(
            dataset,
            output,
            cfg,
            init_from=init_from,
            resume=resume,
            resources=resources,
        )


def _train(dataset, output, cfg, *, init_from, resume, resources):
    cfg = cfg or TrainConfig()
    cfg.validate()
    torch.manual_seed(cfg.seed)
    device = device_for(cfg.device)
    if device.type == "cpu":
        torch.set_num_threads(cfg.cpu_threads)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    dataset_hash = fingerprint(dataset)
    entries = load_dataset(dataset)
    donors = {
        s: sorted({e["donor_id"] for e in entries if e["split"] == s})
        for s in ("train", "val", "test")
    }
    if not donors["train"] or not donors["val"]:
        raise ValueError("Independent training and validation donors required")
    params = {
        k: getattr(cfg, k)
        for k in (
            "size",
            "depth",
            "seed",
            "signal_max",
            "overlap",
            "margin",
            "detector_scale",
        )
    }
    datasets = [
        resources.enter_context(
            Examples(dataset, cfg.stage, split=s, samples=n, **params)
        )
        for s, n in (("train", cfg.samples), ("val", cfg.val_samples))
    ]
    loaders = [
        DataLoader(ds, batch_size=cfg.batch_size, num_workers=0) for ds in datasets
    ]
    model = (CellDetector if cfg.stage == "detector" else TargetVolumeNet)(
        cfg.width
    ).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=cfg.lr)
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")
    first, best, history = 0, float("inf"), []
    ckpt = None
    if resume and init_from:
        raise ValueError("Choose resume or fine-tuning, not both")
    if (output / "last.pt").exists() and not resume:
        raise ValueError("Output contains a run; use resume or a new directory")
    if resume or init_from:
        model, old_cfg, ckpt = load_model(
            output / "last.pt" if resume else init_from, device, cfg.stage
        )
        for key in ("width", "signal_max", "depth", "detector_scale"):
            if getattr(old_cfg, key) != getattr(cfg, key):
                raise ValueError(f"Checkpoint {key} mismatch")
        old_donors = ckpt.get("donors", {})
        if set(old_donors.get("train", [])) & (
            set(donors["val"]) | set(donors["test"])
        ):
            raise ValueError("Parent training donors leak into evaluation")
        if set(donors["train"]) & (
            set(old_donors.get("val", [])) | set(old_donors.get("test", []))
        ):
            raise ValueError(
                "Previously held-out donors cannot become fine-tuning donors"
            )
        donors = {
            split: sorted(set(donors[split]) | set(old_donors.get(split, [])))
            for split in donors
        }
        optimizer = torch.optim.AdamW(model.parameters(), lr=cfg.lr)
        if resume:
            comparable = lambda c: {
                k: v for k, v in c.items() if k not in {"epochs", "device"}
            }
            if ckpt["dataset_hash"] != dataset_hash or comparable(
                ckpt["config"]
            ) != comparable(asdict(cfg)):
                raise ValueError("Resume data/configuration changed")
            optimizer.load_state_dict(ckpt["optimizer"])
            scaler.load_state_dict(ckpt["scaler"])
            first, best, history = ckpt["epoch"] + 1, ckpt["best"], ckpt["history"]
            torch.set_rng_state(ckpt["rng"])
            if device.type == "cuda" and ckpt.get("cuda_rng"):
                torch.cuda.set_rng_state_all(ckpt["cuda_rng"])
    for epoch in range(first, cfg.epochs):
        datasets[0].epoch = epoch
        epoch_losses = []
        for training, loader in zip((True, False), loaders):
            model.train(training)
            losses = []
            for batch in loader:
                batch = {k: v.to(device) for k, v in batch.items()}
                with (
                    torch.set_grad_enabled(training),
                    torch.autocast(device.type, enabled=device.type == "cuda"),
                ):
                    out = forward(model, cfg.stage, batch)
                    loss = loss_for(cfg.stage, out, batch, cfg.topology_weight)
                if not torch.isfinite(loss):
                    raise RuntimeError("Non-finite training loss")
                if training:
                    optimizer.zero_grad(set_to_none=True)
                    scaler.scale(loss).backward()
                    scaler.unscale_(optimizer)
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
                    scaler.step(optimizer)
                    scaler.update()
                losses.append(float(loss.detach()))
            epoch_losses.append(float(np.mean(losses)))
        improved = epoch_losses[1] < best
        best = min(best, epoch_losses[1])
        history.append(
            dict(epoch=epoch, train_loss=epoch_losses[0], val_loss=epoch_losses[1])
        )
        ckpt = dict(
            format="astroseg-cascade-checkpoint",
            schema_version=1,
            model=model.state_dict(),
            config=asdict(cfg),
            optimizer=optimizer.state_dict(),
            scaler=scaler.state_dict(),
            epoch=epoch,
            best=best,
            history=history,
            dataset_hash=dataset_hash,
            donors=donors,
            rng=torch.get_rng_state(),
            cuda_rng=torch.cuda.get_rng_state_all() if device.type == "cuda" else [],
            parent=str(init_from) if init_from else None,
        )
        torch.save(ckpt, output / "last.tmp")
        (output / "last.tmp").replace(output / "last.pt")
        if improved:
            torch.save(ckpt, output / "best.tmp")
            (output / "best.tmp").replace(output / "best.pt")
        atomic_json(output / "history.json", history)
        print(json.dumps(history[-1]), flush=True)
    return output / "best.pt"
