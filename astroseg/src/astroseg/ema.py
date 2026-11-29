"""EMA teacher copy for unlabeled consistency training."""

from __future__ import annotations

import copy

import torch
from torch import nn


class EMATeacher:
    """Exponential moving-average shadow weights for consistency regularization."""

    def __init__(self, model: nn.Module, decay: float = 0.999) -> None:
        self.decay = decay
        self.model = copy.deepcopy(model)
        self.model.eval()
        for parameter in self.model.parameters():
            parameter.requires_grad_(False)

    @torch.no_grad()
    def update(self, student: nn.Module) -> None:
        for ema_param, student_param in zip(self.model.parameters(), student.parameters(), strict=True):
            ema_param.data.mul_(self.decay).add_(student_param.data, alpha=1.0 - self.decay)
        for ema_buffer, student_buffer in zip(self.model.buffers(), student.buffers(), strict=True):
            ema_buffer.copy_(student_buffer)
