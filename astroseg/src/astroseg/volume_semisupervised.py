"""True unlabeled slabs and query-order invariant EMA/pseudo supervision."""

import numpy as np
import torch
from torch.utils.data import Dataset
from .volume_data import read_window
from .volume_io import StackReader, Annotations


class UnlabeledVolumeDataset(Dataset):
    def __init__(
        self,
        stacks,
        stats,
        patch_size=128,
        window=5,
        samples_per_stack=20,
        seed=0,
        context_scale=4,
        **_,
    ):
        self.stacks, self.stats = stacks, stats
        self.patch_size, self.window = patch_size, window
        self.samples_per_stack, self.seed, self.context_scale = (
            samples_per_stack,
            seed,
            context_scale,
        )
        self.epoch = 0

    def __len__(self):
        return len(self.stacks) * self.samples_per_stack

    def set_epoch(self, epoch):
        self.epoch = epoch

    def __getitem__(self, index):
        stack = self.stacks[index // self.samples_per_stack]
        rng = np.random.default_rng(
            np.random.SeedSequence([self.seed, self.epoch, index])
        )
        available = [
            i for i, p in enumerate(stack.data["planes"]) if p["path"] is not None
        ]
        center = int(rng.choice(available))
        _, h, w = stack.shape
        size = self.patch_size
        x = int(rng.integers(max(1, w - size + 1)))
        y = int(rng.integers(max(1, h - size + 1)))
        with StackReader(stack) as reader:
            sample, _ = read_window(
                reader, center, x, y, size, self.window, self.stats, self.context_scale
            )
        if stack.data.get("annotations"):
            annotation = Annotations(
                stack.resolve(stack.data["annotations"]), stack.shape
            )
            target = annotation.crop(
                list(range(center - self.window // 2, center + self.window // 2 + 1)),
                y,
                x,
                size,
            )
            sample["pixel_valid"] &= ~torch.from_numpy(
                target["human_occupied"] | target["uncertain"]
            )
        sample["target"] = {}
        return sample


def teacher_loss(student, teacher, valid, confidence=0.8, pseudo_weight=0.0):
    from scipy.optimize import linear_sum_assignment
    import torch.nn.functional as F

    tp = teacher["semantic_logits"].float().sigmoid().detach()
    mask = (torch.maximum(tp, 1 - tp) >= confidence) * valid[:, :, None]
    consistency = (
        (student["semantic_logits"].float().sigmoid() - tp).square() * mask
    ).sum() / mask.sum().clamp_min(1)
    pseudo = student["mask_logits"].sum() * 0
    for batch in range(valid.shape[0]):
        keep = teacher["objectness_logits"][batch].sigmoid().detach() >= confidence
        probability = teacher["mask_logits"][batch, keep].sigmoid().detach()
        target = (probability >= confidence) & valid[batch]
        target = target[target.flatten(1).any(1)]
        if not len(target):
            continue
        s = student["mask_logits"][batch].sigmoid()
        with torch.no_grad():
            inter = (s * valid[batch]).flatten(1) @ target.float().flatten(1).T
            union = (
                (s * valid[batch]).flatten(1).sum(1)[:, None]
                + target.flatten(1).sum(1)[None]
                - inter
            )
            rows, cols = linear_sum_assignment(
                (1 - inter / union.clamp_min(1e-6)).cpu().numpy()
            )
        positive = target[cols].float()
        pseudo += (
            F.softplus(-student["mask_logits"][batch, rows].float()) * positive
        ).sum() / positive.sum().clamp_min(1)
        pseudo += F.softplus(-student["objectness_logits"][batch, rows].float()).mean()
    return consistency, pseudo_weight * pseudo / max(1, valid.shape[0])
