"""Lazy, donor-split training examples for the two independently trained stages."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch.utils.data import Dataset

from .io import Reader, crop_windows, load_dataset


def patch_mask(record, path_key, root, origin, size):
    out = np.zeros((size, size), bool)
    if not record.get(path_key):
        return out
    path = (Path(root) / record[path_key]).resolve()
    x, y = record.get("origin_xy", [0, 0])
    ox, oy = origin
    if path.suffix.lower() != ".npy":
        raise ValueError("Cascade masks must be .npy")
    image = np.load(path, allow_pickle=False)
    if image.ndim != 2:
        raise ValueError("Mask must be single channel")
    if image.shape[0] * image.shape[1] > 64_000_000:
        raise ValueError("Oversized sparse mask; subdivide annotation export")
    y0, x0 = oy - y, ox - x
    y1, x1 = y0 + size, x0 + size
    src_y0, src_x0 = max(0, y0), max(0, x0)
    src_y1, src_x1 = min(image.shape[0], y1), min(image.shape[1], x1)
    dst_y0, dst_x0 = src_y0 - y0, src_x0 - x0
    if src_y1 > src_y0 and src_x1 > src_x0:
        out[dst_y0 : dst_y0 + (src_y1 - src_y0), dst_x0 : dst_x0 + (src_x1 - src_x0)] = (
            image[src_y0:src_y1, src_x0:src_x1] > 0
        )
    return out


class Examples(Dataset):
    def __init__(
        self,
        dataset,
        stage,
        *,
        split="train",
        size=512,
        depth=3,
        samples=200,
        seed=0,
        signal_max=255.0,
        overlap=64,
        margin=16,
        detector_scale=1,
    ):
        self.entries = [e for e in load_dataset(dataset) if e["split"] == split]
        self.stage, self.size, self.depth, self.samples, self.seed = (
            stage,
            size,
            depth,
            samples,
            seed,
        )
        self.signal_max, self.overlap, self.margin, self.scale = (
            signal_max,
            overlap,
            margin,
            detector_scale,
        )
        self.epoch = 0
        # Reuse expensive OpenSlide handles across batches, with a fixed bound:
        # two stacks, each with at most three plane handles.
        self._readers = OrderedDict()
        self.candidates = []
        for ei, entry in enumerate(self.entries):
            ids = {p["plane_id"]: i for i, p in enumerate(entry["stack"]["planes"])}
            cells = {c["cell_id"]: c for c in entry["labels"].get("cells", [])}
            for box in entry["labels"].get("boxes", []):
                if box.get("grade", 0) not in {1, 3, 4, 5}:
                    continue
                if box["plane_id"] not in ids:
                    raise ValueError("Box refers to unknown plane")
                if not entry["stack"]["planes"][ids[box["plane_id"]]].get("path"):
                    continue
                if stage == "detector":
                    self.candidates.append((ei, box))
                elif box["cell_id"] in cells:
                    cell = cells[box["cell_id"]]
                    if cell.get("grade", 0) in {1, 3, 4, 5}:
                        center = ids[box["plane_id"]]
                        # Include annotated neighboring extensions in the training crop.
                        bounds = list(box["xyxy"])
                        for pm in cell.get("planes", []):
                            if abs(
                                ids[pm["plane_id"]] - center
                            ) <= depth // 2 and pm.get("mask_path"):
                                mask_arr = np.load(
                                    entry["annotations"].parent / pm["mask_path"],
                                    allow_pickle=False,
                                )
                                x, y = pm["origin_xy"]
                                bounds = [
                                    min(bounds[0], x),
                                    min(bounds[1], y),
                                    max(bounds[2], x + mask_arr.shape[1]),
                                    max(bounds[3], y + mask_arr.shape[0]),
                                ]
                        for window in crop_windows(bounds, size, overlap, margin):
                            self.candidates.append((ei, box, cell, window))
            if stage == "detector":
                for region in entry["labels"].get("coverage", []):
                    if region["kind"] in {"detector_complete", "background"}:
                        self.candidates.append((ei, region))
        if not self.candidates:
            raise ValueError(f"No usable {stage} examples in {split} donors")

    def __len__(self):
        return self.samples

    def close(self):
        for reader in getattr(self, "_readers", {}).values():
            reader.reader.close()
        self._readers.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def __del__(self):
        if hasattr(self, "_readers"):
            self.close()

    def __getstate__(self):
        return {**self.__dict__, "_readers": OrderedDict()}

    def __getitem__(self, index):
        rng = np.random.default_rng(
            np.random.SeedSequence([self.seed, self.epoch, index])
        )
        candidate = self.candidates[int(rng.integers(len(self.candidates)))]
        entry, box = self.entries[candidate[0]], candidate[1]
        ids = {p["plane_id"]: i for i, p in enumerate(entry["stack"]["planes"])}
        center = ids[box["plane_id"]]
        key = entry["manifest"]
        if key not in self._readers:
            if len(self._readers) >= 2:
                _, evicted = self._readers.popitem(last=False)
                evicted.reader.close()
            self._readers[key] = Reader(key, aligned=self.stage == "segmenter")
        self._readers.move_to_end(key)
        reader = self._readers[key]
        if self.stage == "detector":
            return self._detector(reader, entry, box, center, rng)
        return self._segmenter(reader, entry, candidate, center, ids, rng)

    def _detector(self, reader, entry, anchor, center, rng):
        size, scale = self.size, self.scale
        if "target_xy" in anchor:
            target = np.asarray(anchor["target_xy"])
            origin = np.floor(
                target - size * scale / 2 + rng.uniform(-0.2, 0.2, 2) * size * scale
            ).astype(int)
        else:
            x0, y0, x1, y1 = anchor["xyxy"]
            origin = np.floor(
                [
                    rng.uniform(x0, x1) - size * scale / 2,
                    rng.uniform(y0, y1) - size * scale / 2,
                ]
            ).astype(int)
        image, pixels = reader.read(
            center, *origin, size, scale=scale, background=self.signal_max
        )
        hs = size // 4
        heat, valid, regression = (
            np.zeros((hs, hs), np.float32),
            np.zeros((hs, hs), bool),
            np.zeros((hs, hs), bool),
        )
        extents, offsets, weights = (
            np.zeros((4, hs, hs), np.float32),
            np.zeros((2, hs, hs), np.float32),
            np.ones((hs, hs), np.float32),
        )
        yy, xx = np.mgrid[:hs, :hs]
        gx, gy = origin[0] + (xx + 0.5) * 4 * scale, origin[1] + (yy + 0.5) * 4 * scale
        uncertain = np.zeros_like(valid)
        for region in entry["labels"].get("coverage", []):
            if region["plane_id"] != anchor["plane_id"]:
                continue
            x0, y0, x1, y1 = region["xyxy"]
            hit = (gx >= x0) & (gx < x1) & (gy >= y0) & (gy < y1)
            if region["kind"] == "uncertain":
                uncertain |= hit
            else:
                valid |= hit
        boxes = [
            b
            for b in entry["labels"].get("boxes", [])
            if b["plane_id"] == anchor["plane_id"]
        ]
        # Ignored proposals protect their entire rectangle from background supervision.
        for b in boxes:
            if b.get("grade", 0) in {0, 2}:
                x0, y0, x1, y1 = b["xyxy"]
                valid[(gx >= x0) & (gx < x1) & (gy >= y0) & (gy < y1)] = False
        occupied = set()
        # Rejections first: positive centers always win, even with overlapping boxes.
        for b in sorted(boxes, key=lambda b: b.get("grade", 0)):
            grade = b.get("grade", 0)
            if grade not in {1, 3, 4, 5}:
                continue
            p = (np.asarray(b["target_xy"]) - origin) / (4 * scale)
            ix, iy = np.floor(p).astype(int)
            if not (0 <= ix < hs and 0 <= iy < hs):
                continue
            if grade == 1:
                valid[iy, ix] = True
                continue
            if (ix, iy) in occupied:
                raise ValueError(
                    "Two annotated target points collide on detector grid; reduce detector_scale or resolve annotations"
                )
            occupied.add((ix, iy))
            heat[iy, ix], valid[iy, ix] = 1.0, True
            offsets[:, iy, ix] = p - [ix, iy]
            x0, y0, x1, y1 = b["xyxy"]
            tx, ty = b["target_xy"]
            if not (x0 <= tx < x1 and y0 <= ty < y1):
                raise ValueError("Target must lie inside its full-cell box")
            extents[:, iy, ix] = np.array([tx - x0, ty - y0, x1 - tx, y1 - ty]) / (
                4 * scale
            )
            regression[iy, ix] = grade >= 4
            weights[iy, ix] = 1.0 if grade == 5 else 0.5
        valid &= pixels[2::4, 2::4][:hs, :hs] & ~uncertain
        regression &= valid
        return dict(
            image=torch.from_numpy(image.transpose(2, 0, 1) / self.signal_max),
            heat=torch.from_numpy(heat),
            valid=torch.from_numpy(valid),
            regression=torch.from_numpy(regression),
            extents=torch.from_numpy(extents),
            offsets=torch.from_numpy(offsets),
            weights=torch.from_numpy(weights),
        )

    def _segmenter(self, reader, entry, candidate, center, ids, rng):
        _, box, cell, window = candidate
        slab = reader.triplet(
            center, window, self.size, background=self.signal_max, depth=self.depth
        )
        image, valid = slab["image"], slab["valid"]
        masks = np.zeros(valid.shape, np.float32)
        somas, known = np.zeros_like(masks), np.zeros_like(valid)
        soma_known = np.zeros_like(valid)
        presence = np.full(self.depth, -1.0, np.float32)
        by_plane = {ids[p["plane_id"]]: p for p in cell.get("planes", [])}
        for k, zi in enumerate(slab["plane_indices"]):
            if zi is None or zi not in by_plane:
                continue
            record = by_plane[zi]
            masks[k] = patch_mask(
                record,
                "mask_path",
                entry["annotations"].parent,
                window["origin_xy"],
                self.size,
            )
            somas[k] = patch_mask(
                record,
                "soma_path",
                entry["annotations"].parent,
                window["origin_xy"],
                self.size,
            )
            # Partial masks supervise positive pixels only, never erase unknown branches.
            known[k] = True if record.get("complete") else masks[k] > 0
            if record.get("valid_path"):
                known[k] &= patch_mask(
                    record,
                    "valid_path",
                    entry["annotations"].parent,
                    window["origin_xy"],
                    self.size,
                )
            if record.get("uncertain_path"):
                known[k] &= ~patch_mask(
                    record,
                    "uncertain_path",
                    entry["annotations"].parent,
                    window["origin_xy"],
                    self.size,
                )
            soma_known[k] = known[k] & bool(record.get("soma_known", False))
            if masks[k].any():
                presence[k] = 1
            elif record.get("complete"):
                presence[k] = 0
            if record.get("presence") in {0, 1}:
                presence[k] = record["presence"]
        grade = cell.get("grade", 0)
        target = np.asarray(box["target_xy"], np.float32) - window["origin_xy"]
        contains_target = 0 <= target[0] < self.size and 0 <= target[1] < self.size
        if grade == 1 and contains_target:
            presence[self.depth // 2] = 0
        elif grade == 3 and contains_target:
            presence[self.depth // 2] = 1
        known &= valid
        soma_known &= valid
        yy, xx = np.mgrid[: self.size, : self.size]
        gx, gy = xx + window["origin_xy"][0], yy + window["origin_xy"][1]
        for region in entry["labels"].get("mask_coverage", []):
            if region["kind"] != "uncertain":
                continue
            x0, y0, x1, y1 = region["xyxy"]
            hit = (gx >= x0) & (gx < x1) & (gy >= y0) & (gy < y1)
            for k, zi in enumerate(slab["plane_indices"]):
                if zi is not None and (
                    region.get("plane_id") is None or ids.get(region["plane_id"]) == zi
                ):
                    known[k] &= ~hit
                    soma_known[k] &= ~hit
        # Geometric augmentation is shared by all planes and target prompts.
        if rng.random() < 0.5:
            image, valid, masks, somas, known, soma_known = [
                np.flip(a, axis=2).copy()
                for a in (image, valid, masks, somas, known, soma_known)
            ]
            target[0] = self.size - 1 - target[0]
        if rng.random() < 0.5:
            image, valid, masks, somas, known, soma_known = [
                np.flip(a, axis=1).copy()
                for a in (image, valid, masks, somas, known, soma_known)
            ]
            target[1] = self.size - 1 - target[1]
        return dict(
            image=torch.from_numpy(
                image.transpose(0, 3, 1, 2).copy() / self.signal_max
            ),
            valid=torch.from_numpy(valid),
            target_xy=torch.tensor(target, dtype=torch.float32),
            z_relative=torch.from_numpy(slab["z_relative"]),
            z_known=torch.tensor(slab["z_known"]),
            mask=torch.from_numpy(masks),
            soma=torch.from_numpy(somas),
            known=torch.from_numpy(known),
            soma_known=torch.from_numpy(soma_known),
            grade=torch.tensor(grade),
            presence=torch.from_numpy(presence),
        )
