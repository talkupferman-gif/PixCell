"""Reproducible physical-context sampling and training-only normalization."""

from __future__ import annotations

import numpy as np
import torch
from torch.utils.data import Dataset

from .volume_io import Annotations, StackReader


def feature_planes(rgb, stack):
    """Native RGB plus stain concentrations, no tile-local contrast stretching."""
    raw = np.asarray(rgb, np.float32)
    if not np.isfinite(raw).all():
        raise ValueError("Input RGB contains nonfinite intensities")
    if stack.data["modality"] == "brightfield":
        if not stack.data.get("stain_matrix"):
            raise ValueError(
                "Brightfield volume training requires an audited stain_matrix"
            )
        from .stains import apply_colour_deconvolution

        if not hasattr(stack, "_stain_matrix"):
            stack._stain_matrix = np.load(
                stack.resolve(stack.data["stain_matrix"]), allow_pickle=False
            )
        # Scanner brightfield RGB is explicitly 0..255, including float exports.
        stain = apply_colour_deconvolution(raw, stack._stain_matrix)
    else:
        stain = raw
    return np.concatenate((raw, stain), -1).transpose(2, 0, 1).astype(np.float32)


def fit_normalization(stacks, seed=0, samples_per_stack=8, size=128):
    if not stacks or any(s.data["split"] != "train" for s in stacks):
        raise ValueError("Normalization may only be fitted on training stacks")
    rng = np.random.default_rng(seed)
    samples = []
    for stack in stacks:
        z, h, w = stack.shape
        available = [
            i for i, p in enumerate(stack.data["planes"]) if p["path"] is not None
        ]
        if not available:
            raise ValueError("Training stack has no available planes")
        with StackReader(stack) as reader:
            for _ in range(samples_per_stack):
                index = int(rng.choice(available))
                rgb, valid = reader.read(
                    index,
                    int(rng.integers(max(1, w - size + 1))),
                    int(rng.integers(max(1, h - size + 1))),
                    size,
                )
                feature = feature_planes(rgb, stack)
                selected = feature[:, valid][:, ::16]
                if selected.size:
                    samples.append(selected)
    if not samples:
        raise ValueError("No valid pixels for normalization")
    values = np.concatenate(samples, axis=1)
    low, high = np.percentile(values, [1, 99], axis=1)
    return {
        "low": low.tolist(),
        "high": np.maximum(high, low + 1e-6).tolist(),
        "training_stacks": [s.data["stack_id"] for s in stacks],
        "seed": seed,
    }


def normalize(features, stats):
    low = np.asarray(stats["low"], np.float32)[:, None, None]
    high = np.asarray(stats["high"], np.float32)[:, None, None]
    if (
        features.shape[0] != len(low)
        or not np.isfinite(low).all()
        or not np.isfinite(high).all()
        or np.any(high <= low)
    ):
        raise ValueError("Invalid normalization/channel contract")
    return np.clip((features - low) / (high - low), 0, 1).astype(np.float32)


def read_window(reader, center, x, y, size, window, stats, context_scale=4):
    stack = reader.manifest
    indices = list(range(center - window // 2, center + window // 2 + 1))
    images, validity, z_relative, present = [], [], [], []
    for index in indices:
        if (
            0 <= index < stack.shape[0]
            and stack.data["planes"][index]["path"] is not None
        ):
            rgb, valid = reader.read(index, x, y, size)
            images.append(normalize(feature_planes(rgb, stack), stats))
            validity.append(valid)
            z_relative.append(float(stack.z[index] - stack.z[center]))
            present.append(bool(valid.any()))
        else:
            images.append(np.zeros((6, size, size), np.float32))
            validity.append(np.zeros((size, size), bool))
            z_relative.append(0.0)
            present.append(False)
    extent = size * context_scale
    rgb, context_valid = reader.read(
        center, x - (extent - size) // 2, y - (extent - size) // 2, size, context_scale
    )
    context = normalize(feature_planes(rgb, stack), stats)
    context[:, ~context_valid] = 0
    images = np.stack(images)
    validity = np.stack(validity)
    images *= validity[:, None]
    return {
        "image": torch.from_numpy(images),
        "context": torch.from_numpy(context),
        "z_relative": torch.tensor(z_relative, dtype=torch.float32),
        "plane_valid": torch.tensor(present, dtype=torch.bool),
        "pixel_valid": torch.from_numpy(validity),
    }, indices


class VolumeDataset(Dataset):
    """Balanced five-way sampler; validates capacity instead of dropping labels."""

    def __init__(
        self,
        stacks,
        stats,
        patch_size=128,
        window=5,
        queries=32,
        samples_per_stack=20,
        seed=0,
        augment=False,
        context_scale=4,
    ):
        if window < 1 or window % 2 != 1 or patch_size < 16:
            raise ValueError("window must be positive odd and patch_size >=16")
        self.stacks, self.stats = stacks, stats
        self.patch_size, self.window, self.queries = patch_size, window, queries
        self.samples_per_stack, self.seed, self.epoch = samples_per_stack, seed, 0
        self.augment, self.context_scale = augment, context_scale
        self.annotations = []
        for stack in stacks:
            if not stack.data.get("annotations"):
                raise ValueError("Volume training requires annotations")
            if stack.data["depth_mode"] == "unverified":
                raise ValueError("Audit depth_mode before training")
            self.annotations.append(
                Annotations(stack.resolve(stack.data["annotations"]), stack.shape)
            )

    def set_epoch(self, epoch):
        self.epoch = int(epoch)

    def __len__(self):
        return len(self.stacks) * self.samples_per_stack

    def __getitem__(self, index):
        si = index // self.samples_per_stack
        stack, annotation = self.stacks[si], self.annotations[si]
        rng = np.random.default_rng(
            np.random.SeedSequence([self.seed, self.epoch, index])
        )
        _, h, w = stack.shape
        size = self.patch_size
        available = [
            i for i, p in enumerate(stack.data["planes"]) if p["path"] is not None
        ]
        if not available:
            raise ValueError("No available focal planes")
        # Explicit modes make sampling proportions deterministic and auditable.
        mode = index % 5  # soma / process / crossing / process-only / background
        best = None
        with StackReader(stack) as reader:
            for attempt in range(32):
                center = int(rng.choice(available))
                x, y = (
                    int(rng.integers(max(1, w - size + 1))),
                    int(rng.integers(max(1, h - size + 1))),
                )
                if mode != 4 and annotation.cells:
                    cell = annotation.cells[int(rng.integers(len(annotation.cells)))]
                    origin = cell.attrs["bbox_zyx"]
                    source = (
                        cell["soma"]
                        if mode == 0 and cell.attrs["soma_known"]
                        else cell["mask"]
                    )
                    # Read one bounded plane, not a complete cell or volume.
                    lo, hi = origin[0], origin[0] + source.shape[0]
                    eligible = [z for z in available if lo <= z < hi]
                    if eligible:
                        center = int(rng.choice(eligible))
                        # Bounded chunk selection avoids materializing giant mask planes.
                        oy = int(rng.integers(max(1, source.shape[1] - size + 1)))
                        ox = int(rng.integers(max(1, source.shape[2] - size + 1)))
                        pixels = np.argwhere(
                            np.asarray(
                                source[
                                    center - origin[0], oy : oy + size, ox : ox + size
                                ]
                            )
                        )
                        if mode == 1 and len(pixels):
                            from scipy import ndimage as ndi
                            from skimage.morphology import skeletonize

                            patch = np.asarray(
                                source[
                                    center - origin[0], oy : oy + size, ox : ox + size
                                ]
                            )
                            skeleton = skeletonize(patch)
                            thickness = ndi.distance_transform_edt(patch)
                            if skeleton.any():
                                thin = skeleton & (
                                    thickness <= np.median(thickness[skeleton])
                                )
                                pixels = np.argwhere(thin)
                        if len(pixels):
                            py, px = pixels[int(rng.integers(len(pixels)))]
                            x = int(
                                np.clip(
                                    origin[2] + ox + px - rng.integers(size),
                                    0,
                                    max(0, w - size),
                                )
                            )
                            y = int(
                                np.clip(
                                    origin[1] + oy + py - rng.integers(size),
                                    0,
                                    max(0, h - size),
                                )
                            )
                indices = list(
                    range(center - self.window // 2, center + self.window // 2 + 1)
                )
                target = annotation.crop(indices, y, x, size)
                if int((target["grades"] >= 3).sum()) > self.queries:
                    continue
                foreground = (
                    target["masks"].any(0)
                    if len(target["ids"])
                    else np.zeros_like(target["valid"])
                )
                soma = (
                    target["somas"].any(0)
                    if len(target["ids"])
                    else np.zeros_like(target["valid"])
                )
                mid = self.window // 2
                condition = (
                    soma[mid].any()
                    if mode == 0
                    else foreground[mid].any()
                    if mode == 1
                    else (target["masks"][:, mid].sum(0) > 1).any()
                    if mode == 2
                    else foreground[mid].any() and not soma[mid].any()
                    if mode == 3
                    else not foreground[mid].any()
                )
                if target["valid"][mid].any():
                    best = (center, x, y, target)
                    if condition:
                        break
            if best is None:
                raise ValueError(
                    "No supervised crop within capacity; inspect labels or increase queries/reduce patch size"
                )
            center, x, y, target = best
            sample, indices = read_window(
                reader, center, x, y, size, self.window, self.stats, self.context_scale
            )
        target["support"] &= sample["pixel_valid"].numpy()
        target["valid"] &= sample["pixel_valid"].numpy()
        if not target["valid"].any():
            raise ValueError(
                "Selected crop has no acquired, supervised pixels; inspect alignment and annotation coverage"
            )
        supervised = (
            (target["masks"] & target["support"]).reshape(len(target["ids"]), -1).any(1)
            if target["ids"]
            else np.zeros(0, bool)
        )
        for key in ("masks", "somas", "soma_known"):
            target[key] = target[key][supervised]
        if "grades" in target and len(target["grades"]):
            target["grades"] = target["grades"][supervised]
        elif "grades" not in target:
            target["grades"] = np.full(int(supervised.sum()), 5, np.int8)
        target["ids"] = [
            identity for identity, keep in zip(target["ids"], supervised) if keep
        ]
        target["truncated"] = [
            flag for flag, keep in zip(target["truncated"], supervised) if keep
        ]
        # In-plane geometry must be identical for every plane, label and context.
        if self.augment:
            k, flip = int(rng.integers(4)), bool(rng.integers(2))
            for key in ("image", "context", "pixel_valid"):
                sample[key] = torch.rot90(sample[key], k, (-2, -1))
                if flip:
                    sample[key] = sample[key].flip(-1)
            for key in (
                "masks",
                "somas",
                "valid",
                "support",
                "uncertain",
                "human_occupied",
            ):
                target[key] = np.rot90(target[key], k, (-2, -1)).copy()
                if flip:
                    target[key] = target[key][..., ::-1].copy()
        for key in (
            "masks",
            "somas",
            "valid",
            "soma_known",
            "support",
            "uncertain",
            "human_occupied",
        ):
            target[key] = torch.from_numpy(np.ascontiguousarray(target[key]))
        if "grades" not in target:
            target["grades"] = np.full(len(target["ids"]), 5, np.int8)
        target["grades"] = torch.from_numpy(np.ascontiguousarray(target["grades"]))
        sample["target"] = target
        sample["stack_id"] = stack.data["stack_id"]
        return sample


def volume_collate(samples):
    result = {
        key: torch.stack([s[key] for s in samples])
        for key in ("image", "context", "z_relative", "plane_valid", "pixel_valid")
    }
    result["targets"] = [s["target"] for s in samples]
    return result
