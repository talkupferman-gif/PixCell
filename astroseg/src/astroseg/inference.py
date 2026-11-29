"""Inference with optional overlapping tiles and QC overlays."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import torch

from .channels import load_engineered_rgb
from .features import model_features
from .model import QueryAstroSeg
from .tiling import extract_tile, generate_tiles, stitch_mean


def _load_model(checkpoint: str, device: torch.device) -> tuple[QueryAstroSeg, dict]:
    state = torch.load(checkpoint, map_location=device, weights_only=False)
    model = QueryAstroSeg(
        state["input_channels"],
        width=int(state.get("width", 32)),
        queries=int(state["queries"]),
        deep=bool(state.get("deep", True)),
    ).to(device)
    model.load_state_dict(state["model"])
    model.eval()
    return model, state


def predict(
    checkpoint: str,
    image_path: str,
    output: str,
    threshold: float = 0.5,
    stain_matrix: str | np.ndarray | None = None,
    tile_size: int | None = None,
    tile_overlap: int = 64,
    overlay: str | None = None,
    modality: str | None = None,
) -> Path:
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model, state = _load_model(checkpoint, device)
    matrix = np.load(stain_matrix) if isinstance(stain_matrix, str) else stain_matrix
    if matrix is None and state.get("stain_matrix") is not None:
        matrix = state["stain_matrix"]
    use_macenko = bool(state.get("use_macenko", False))
    engineered = bool(state.get("engineered_features", True))
    resolved_modality = modality or state.get("modality") or "auto"
    rgb = load_engineered_rgb(image_path, modality=resolved_modality, stain_matrix=matrix)
    features = model_features(
        rgb,
        engineered=engineered,
        stain_matrix=matrix,
        use_macenko=use_macenko and not engineered,
    )
    patch = int(tile_size or state.get("patch_size") or min(features.shape[-2:]))

    if max(features.shape[-2:]) <= patch:
        with torch.no_grad():
            heads = model(torch.from_numpy(features[None]).to(device))
        keep = heads["objectness_logits"].sigmoid()[0] >= threshold
        masks = (heads["mask_logits"].sigmoid()[0, keep] >= threshold).cpu().numpy().astype(np.uint8)
        distance = heads["distance"][0, keep].cpu().numpy()
        semantic = heads["semantic_logits"].sigmoid()[0].cpu().numpy()
        confidence = heads["objectness_logits"].sigmoid()[0, keep].cpu().numpy()
        gradients = heads["gradients"][0, keep].cpu().numpy()
    else:
        tiles = generate_tiles(features.shape[-2:], tile_size=patch, overlap=tile_overlap)
        semantic_tiles = []
        mask_stacks = []
        confidences = []
        distances = []
        grads = []
        with torch.no_grad():
            for tile in tiles:
                crop = extract_tile(features, tile)
                if crop.shape[-2:] != (patch, patch):
                    padded = np.zeros((features.shape[0], patch, patch), dtype=np.float32)
                    padded[:, : crop.shape[-2], : crop.shape[-1]] = crop
                    crop = padded
                heads = model(torch.from_numpy(crop[None]).to(device))
                semantic_tiles.append(
                    heads["semantic_logits"].sigmoid()[0].cpu().numpy()[:, : tile.height, : tile.width]
                )
                keep = heads["objectness_logits"].sigmoid()[0] >= threshold
                local_masks = (heads["mask_logits"].sigmoid()[0, keep] >= threshold).cpu().numpy().astype(np.uint8)
                local_masks = local_masks[:, : tile.height, : tile.width]
                if len(local_masks):
                    full = np.zeros((len(local_masks), *features.shape[-2:]), dtype=np.uint8)
                    full[:, tile.y : tile.y + tile.height, tile.x : tile.x + tile.width] = local_masks
                    mask_stacks.append(full)
                    confidences.append(heads["objectness_logits"].sigmoid()[0, keep].cpu().numpy())
                    dist = heads["distance"][0, keep].cpu().numpy()[:, : tile.height, : tile.width]
                    full_d = np.zeros((len(dist), *features.shape[-2:]), dtype=np.float32)
                    full_d[:, tile.y : tile.y + tile.height, tile.x : tile.x + tile.width] = dist
                    distances.append(full_d)
                    g = heads["gradients"][0, keep].cpu().numpy()[:, :, : tile.height, : tile.width]
                    full_g = np.zeros((len(g), 2, *features.shape[-2:]), dtype=np.float32)
                    full_g[:, :, tile.y : tile.y + tile.height, tile.x : tile.x + tile.width] = g
                    grads.append(full_g)
        semantic = stitch_mean(semantic_tiles, tiles, features.shape[-2:])
        masks = np.concatenate(mask_stacks, axis=0) if mask_stacks else np.zeros((0, *features.shape[-2:]), np.uint8)
        confidence = np.concatenate(confidences) if confidences else np.zeros((0,), np.float32)
        distance = np.concatenate(distances, axis=0) if distances else np.zeros((0, *features.shape[-2:]), np.float32)
        gradients = np.concatenate(grads, axis=0) if grads else np.zeros((0, 2, *features.shape[-2:]), np.float32)

    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        destination,
        masks=masks,
        distance=distance,
        gradients=gradients,
        semantic=semantic,
        confidence=confidence,
    )
    if overlay:
        from .qc import save_overlay

        preview = np.clip(rgb * 255.0, 0, 255).astype(np.uint8)
        save_overlay(preview, masks, overlay, semantic=semantic)
    return destination
