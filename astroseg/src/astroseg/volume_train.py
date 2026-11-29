"""Candidate training; frozen train-only normalization and validation-only selection."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import time
from datetime import datetime, timezone

import numpy as np
import torch
from torch.utils.data import DataLoader

from .volume_data import VolumeDataset, fit_normalization, volume_collate
from .volume_io import atomic_json, file_digest, load_dataset
from .volume_supervision import volume_loss
from .volume_semisupervised import UnlabeledVolumeDataset, teacher_loss
from .volume_model import VolumeQueryNet


@dataclass
class VolumeConfig:
    mode: str = "2.5d"
    window: int = 5
    patch_size: int = 128
    context_scale: int = 4
    width: int = 24
    queries: int = 32
    batch_size: int = 1
    epochs: int = 100
    samples_per_stack: int = 40
    val_samples_per_stack: int = 10
    lr: float = 0.0003
    seed: int = 0
    connectivity_weight: float = 0.5
    association_weight: float = 0.1
    # Fine-tune / semi-supervised extensions (annotation platform).
    consistency_weight: float = 0.0
    ema_decay: float = 0.999
    pseudo_label_weight: float = 0.0
    teacher_confidence: float = 0.8

    def validate(self):
        if (
            self.mode not in {"2d", "2.5d", "3d"}
            or self.window < 1
            or self.window % 2 != 1
        ):
            raise ValueError("Invalid candidate mode/window")
        if self.mode == "2d" and self.window != 1:
            raise ValueError("Set window=1 for the 2d baseline")
        if self.mode != "2d" and self.window < 3:
            raise ValueError("Volume candidates require at least three focal planes")
        if (
            min(
                self.width,
                self.queries,
                self.batch_size,
                self.epochs,
                self.samples_per_stack,
                self.val_samples_per_stack,
                self.context_scale,
            )
            < 1
            or self.patch_size < 16
            or self.lr <= 0
        ):
            raise ValueError("Invalid training dimensions or learning rate")
        if self.consistency_weight < 0 or self.pseudo_label_weight < 0:
            raise ValueError("Semi-supervised weights must be non-negative")
        if not (0.0 <= self.ema_decay < 1.0):
            raise ValueError("ema_decay must be in [0, 1)")


def save_checkpoint(path, payload):
    path = Path(path)
    temp = path.with_suffix(".tmp")
    torch.save(payload, temp)
    temp.replace(path)


def load_volume_model(path, device):
    state = torch.load(path, map_location=device, weights_only=False)
    if state.get("format") != "astroseg-volume-v1":
        raise ValueError(
            "Expected a volume-v1 checkpoint; existing 2D checkpoints use predict"
        )
    cfg = VolumeConfig(**state["config"])
    cfg.validate()
    model = VolumeQueryNet(cfg.width, cfg.queries, cfg.mode).to(device)
    model.load_state_dict(state["model"])
    model.eval()
    return model, state, cfg


def train_volume(
    dataset,
    output,
    config=None,
    criteria=None,
    init_from=None,
    resume_from=None,
    unlabeled_dataset=None,
):
    """Train a volume candidate.

    Parameters
    ----------
    init_from:
        Compatible volume-v1 checkpoint to fine-tune. Writes a *new* run dir and
        records parent provenance. Distinct from resume_from.
    resume_from:
        Interrupted run directory containing last.pt to continue the same run.
        Must equal ``output`` when set.
    unlabeled_dataset:
        Optional dataset JSON of train-donor unlabeled stacks for consistency /
        pseudo-label semi-supervised terms (never val/test donors).
    """
    cfg = config or VolumeConfig()
    cfg.validate()
    if not 0.5 < cfg.teacher_confidence < 1:
        raise ValueError("teacher_confidence must be in (.5,1)")
    if (
        cfg.consistency_weight > 0 or cfg.pseudo_label_weight > 0
    ) and not unlabeled_dataset:
        raise ValueError(
            "Semi-supervised learning requires an explicit unlabeled training dataset"
        )
    started_at = datetime.now(timezone.utc)
    criteria_sha = None
    criteria_data = None
    if criteria:
        from .volume_benchmark import read_criteria

        criteria_data, criteria_sha, locked = read_criteria(criteria)
        if locked > started_at:
            raise ValueError("Expert criteria lock timestamp is in the future")
    output = Path(output)
    if resume_from is not None:
        resume_from = Path(resume_from)
        if resume_from.resolve() != output.resolve():
            raise ValueError("resume_from must be the same directory as output")
        if not (output / "last.pt").exists():
            raise FileNotFoundError("resume_from requires last.pt in the run directory")
    elif (output / "last.pt").exists() or (output / "best.pt").exists():
        raise FileExistsError(
            "Choose a new run directory; checkpoints are not overwritten"
        )
    if init_from is not None and resume_from is not None:
        raise ValueError(
            "Specify either init_from (fine-tune) or resume_from, not both"
        )
    stacks = load_dataset(dataset)
    training = [s for s in stacks if s.data["split"] == "train"]
    validation = [s for s in stacks if s.data["split"] == "val"]
    if not training or not validation:
        raise ValueError("Distinct train and validation donors are required")
    modes = {s.data["modality"] for s in training + validation}
    depths = {s.data["depth_mode"] for s in training + validation}
    if len(modes) != 1 or len(depths) != 1:
        raise ValueError("A run requires a common channel contract and depth_mode")
    if "unverified" in depths or any(
        s.data["depth_mode"] == "optical_3d" and not s.data.get("depth_review")
        for s in training + validation
    ):
        raise ValueError(
            "Expert depth review is required before physical 3D training; use projection mode if appropriate"
        )
    train_donors = {s.data["donor_id"] for s in training}
    unlabeled_stacks = []
    if unlabeled_dataset:
        for stack in load_dataset(unlabeled_dataset):
            if stack.data["split"] != "train":
                raise ValueError("Unlabeled data must use split=train")
            if stack.data["donor_id"] not in train_donors:
                raise ValueError(
                    "Unlabeled stacks must belong to training donors; refuse val/test leakage"
                )
            unlabeled_stacks.append(stack)
    torch.manual_seed(cfg.seed)
    np.random.seed(cfg.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    inherited = None
    if init_from is not None:
        _, inherited, _ = load_volume_model(init_from, device)
    if resume_from is not None:
        _, inherited, _ = load_volume_model(output / "last.pt", device)
    stats = (
        inherited["normalization"]
        if inherited
        else fit_normalization(training, cfg.seed)
    )
    common = dict(
        stats=stats,
        patch_size=cfg.patch_size,
        window=cfg.window,
        queries=cfg.queries,
        seed=cfg.seed,
        context_scale=cfg.context_scale,
    )
    train_data = VolumeDataset(
        training, samples_per_stack=cfg.samples_per_stack, augment=True, **common
    )
    val_data = VolumeDataset(
        validation, samples_per_stack=cfg.val_samples_per_stack, **common
    )
    generator = torch.Generator().manual_seed(cfg.seed)
    train_loader = DataLoader(
        train_data,
        batch_size=cfg.batch_size,
        shuffle=True,
        collate_fn=volume_collate,
        generator=generator,
    )
    val_loader = DataLoader(
        val_data, batch_size=cfg.batch_size, collate_fn=volume_collate
    )
    parent_checkpoint = None
    start_epoch = 0
    model = VolumeQueryNet(cfg.width, cfg.queries, cfg.mode).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=cfg.lr, weight_decay=1e-4)
    if resume_from is not None:
        state = torch.load(output / "last.pt", map_location=device, weights_only=False)
        if state.get("format") != "astroseg-volume-v1":
            raise ValueError("Cannot resume non volume-v1 checkpoint")
        model.load_state_dict(state["model"])
        optimizer.load_state_dict(state["optimizer"])
        start_epoch = int(state.get("epoch", 0))
        parent_checkpoint = state.get("parent_checkpoint")
    elif init_from is not None:
        parent, parent_state, parent_cfg = load_volume_model(init_from, device)
        if (
            parent_cfg.mode != cfg.mode
            or parent_cfg.window != cfg.window
            or parent_cfg.width != cfg.width
            or parent_cfg.queries != cfg.queries
        ):
            raise ValueError(
                "Fine-tune checkpoint is incompatible with the requested architecture"
            )
        if parent_state.get("modality") not in modes:
            raise ValueError("Fine-tune checkpoint modality does not match dataset")
        held_out = {
            s.data["donor_id"] for s in stacks if s.data["split"] in {"val", "test"}
        }
        if set(parent_state["training_donors"]) & held_out:
            raise ValueError(
                "Fine-tuning would reuse a parent training donor as held-out data"
            )
        if parent_state.get("depth_mode") not in depths:
            raise ValueError("Fine-tune depth contract changed")
        model.load_state_dict(parent.state_dict())
        parent_checkpoint = str(Path(init_from).resolve())
        del parent
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")
    teacher = None
    if cfg.consistency_weight > 0 or cfg.pseudo_label_weight > 0:
        import copy

        teacher = copy.deepcopy(model)
        teacher.eval()
        for param in teacher.parameters():
            param.requires_grad_(False)
    output.mkdir(parents=True, exist_ok=True)
    atomic_json(output / "config.json", asdict(cfg))
    atomic_json(output / "normalization.json", stats)
    if criteria_data:
        atomic_json(output / "expert-criteria.json", criteria_data)
    if parent_checkpoint:
        atomic_json(
            output / "fine_tune.json",
            {"parent_checkpoint": parent_checkpoint, "kind": "fine_tune"},
        )
    history, best = [], float("inf")
    if resume_from is not None:
        previous = torch.load(
            output / "last.pt", map_location=device, weights_only=False
        )
        for key, value in previous["config"].items():
            if key != "epochs" and asdict(cfg).get(key) != value:
                raise ValueError("Resume configuration changed: " + key)
        if previous["training_donors"] != sorted(train_donors):
            raise ValueError("Resume donor membership changed")
        history = __import__("json").loads((output / "history.json").read_text())
        best = min(row["val_loss"] for row in history)
        if "rng_state" in previous:
            torch.set_rng_state(previous["rng_state"].cpu())
            generator.set_state(previous["sampler_state"].cpu())
            if device.type == "cuda" and previous.get("cuda_rng_state"):
                torch.cuda.set_rng_state_all(previous["cuda_rng_state"])
        if "scaler" in previous:
            scaler.load_state_dict(previous["scaler"])
        if teacher is not None and previous.get("teacher"):
            teacher.load_state_dict(previous["teacher"])
    fingerprints = {s.data["stack_id"]: s.fingerprint() for s in training + validation}
    if resume_from is not None and previous["dataset_fingerprints"] != fingerprints:
        raise ValueError("Resume dataset or annotations changed")
    unlabeled_loader = None
    unlabeled_generator = torch.Generator().manual_seed(cfg.seed + 1)
    if resume_from is not None and previous.get("unlabeled_sampler_state") is not None:
        unlabeled_generator.set_state(previous["unlabeled_sampler_state"].cpu())
    if unlabeled_stacks and (cfg.consistency_weight > 0 or cfg.pseudo_label_weight > 0):
        unlabeled_data = UnlabeledVolumeDataset(
            unlabeled_stacks,
            samples_per_stack=max(1, cfg.samples_per_stack // 2),
            augment=True,
            **common,
        )
        unlabeled_loader = DataLoader(
            unlabeled_data,
            batch_size=cfg.batch_size,
            shuffle=True,
            collate_fn=volume_collate,
            generator=unlabeled_generator,
        )
    for epoch in range(start_epoch, cfg.epochs):
        train_data.set_epoch(epoch)
        if unlabeled_loader is not None:
            unlabeled_data.set_epoch(epoch)
        start = time.perf_counter()
        record = {"epoch": epoch + 1}
        unlabeled_iter = (
            iter(unlabeled_loader) if unlabeled_loader is not None else None
        )
        for name, loader in [("train", train_loader), ("val", val_loader)]:
            model.train(name == "train")
            losses, metrics = [], []
            with torch.set_grad_enabled(name == "train"):
                for batch in loader:
                    inputs = {
                        key: value.to(device)
                        for key, value in batch.items()
                        if key != "targets"
                    }
                    optimizer.zero_grad(set_to_none=True)
                    with torch.autocast(
                        device_type=device.type,
                        dtype=torch.float16,
                        enabled=device.type == "cuda",
                    ):
                        result = model(**inputs)
                    # Geometry/matching losses run in float32 under mixed precision.
                    loss, measured = volume_loss(
                        result,
                        batch["targets"],
                        cfg.connectivity_weight,
                        cfg.association_weight,
                    )
                    if (
                        name == "train"
                        and teacher is not None
                        and unlabeled_iter is not None
                        and (cfg.consistency_weight > 0 or cfg.pseudo_label_weight > 0)
                    ):
                        try:
                            ubatch = next(unlabeled_iter)
                        except StopIteration:
                            unlabeled_iter = iter(unlabeled_loader)
                            ubatch = next(unlabeled_iter)
                        uinputs = {
                            key: value.to(device)
                            for key, value in ubatch.items()
                            if key != "targets"
                        }
                        with torch.no_grad():
                            teach = teacher(**uinputs)
                        noisy = {
                            **uinputs,
                            "image": (
                                uinputs["image"]
                                + torch.randn_like(uinputs["image"]) * 0.03
                            ).clamp(0, 1),
                        }
                        student = model(**noisy)
                        cons, pseudo = teacher_loss(
                            student,
                            teach,
                            uinputs["pixel_valid"],
                            cfg.teacher_confidence,
                            cfg.pseudo_label_weight,
                        )
                        loss = loss + cfg.consistency_weight * cons + pseudo
                        measured = {
                            **measured,
                            "consistency_loss": float(cons.detach()),
                            "pseudo_label_loss": float(pseudo.detach()),
                        }
                    if not torch.isfinite(loss):
                        raise FloatingPointError("Nonfinite volume loss")
                    if name == "train":
                        scaler.scale(loss).backward()
                        scaler.unscale_(optimizer)
                        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                        scaler.step(optimizer)
                        scaler.update()
                        if teacher is not None:
                            with torch.no_grad():
                                for t_param, s_param in zip(
                                    teacher.parameters(), model.parameters()
                                ):
                                    t_param.data.mul_(cfg.ema_decay).add_(
                                        s_param.data, alpha=1.0 - cfg.ema_decay
                                    )
                    losses.append(float(loss.detach()))
                    metrics.append(measured)
            record[name + "_loss"] = float(np.mean(losses))
            for key in metrics[0]:
                record[name + "_" + key] = float(np.mean([m[key] for m in metrics]))
        record["seconds"] = time.perf_counter() - start
        record["peak_cuda_bytes"] = (
            torch.cuda.max_memory_allocated() if device.type == "cuda" else 0
        )
        history.append(record)
        state = {
            "format": "astroseg-volume-v1",
            "model": model.state_dict(),
            "optimizer": optimizer.state_dict(),
            "unlabeled_sampler_state": unlabeled_generator.get_state(),
            "teacher": teacher.state_dict() if teacher is not None else None,
            "scaler": scaler.state_dict(),
            "rng_state": torch.get_rng_state(),
            "sampler_state": generator.get_state(),
            "cuda_rng_state": torch.cuda.get_rng_state_all()
            if device.type == "cuda"
            else None,
            "config": asdict(cfg),
            "normalization": stats,
            "epoch": epoch + 1,
            "modality": next(iter(modes)),
            "depth_mode": next(iter(depths)),
            "training_donors": sorted({s.data["donor_id"] for s in training}),
            "validation_donors": sorted({s.data["donor_id"] for s in validation}),
            "dataset_fingerprints": fingerprints,
            "started_at": started_at.isoformat(),
            "criteria_sha256": criteria_sha,
            "parent_checkpoint": parent_checkpoint,
            "grade_policy": "astroseg.volume_grades",
            "release_gates": {
                "human_accuracy": False,
                "expert_thresholds_locked": False,
            },
            "metrics": record,
        }
        save_checkpoint(output / "last.pt", state)
        if record["val_loss"] < best:
            best = record["val_loss"]
            save_checkpoint(output / "best.pt", state)
        atomic_json(output / "history.json", history)
        print(
            f"epoch={epoch + 1} train_loss={record['train_loss']:.5f} val_loss={record['val_loss']:.5f}",
            flush=True,
        )
    atomic_json(
        output / "run.json",
        {
            "checkpoint_sha256": file_digest(output / "best.pt"),
            "candidate": cfg.mode,
            "selection": "validation loss only; ownership/morphology benchmark still required",
            "test_donors_used": False,
            "human_accuracy_gate": "pending",
        },
    )
    return output / "best.pt"
