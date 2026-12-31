"""Build independent cascade datasets from complete tiles or cell folders."""

from __future__ import annotations

import json
import math
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.cascade import CascadeItem
from annotator_platform.db.models import SourceStack, StackPlane
from annotator_platform.db.simple_flow import CellSet, DetectionTile
from annotator_platform.services.object_classes import normalize_object_class

# split_basis values written to dataset.json:
#   "donor": train and validation come from different real donors (stack setup donor IDs).
#   "slide": different slides, but donors are unknown or shared.
#   "cell":  validation cells may come from the same slide as training cells.
#   "none":  no validation split.


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _stack_donor(db: Session, stack_id: str) -> str:
    """Real donor ID from the stack setup, or "" when it was never entered."""
    item = db.scalar(
        select(CascadeItem).where(
            CascadeItem.stack_id == stack_id, CascadeItem.key == "settings"
        )
    )
    if item is None:
        return ""
    try:
        donor = json.loads(item.payload).get("donor_id")
    except (ValueError, AttributeError):
        return ""
    return donor.strip() if isinstance(donor, str) else ""


def _validation_groups(groups: Iterable[str], val_fraction: float) -> set[str]:
    """Pick whole groups for validation, always leaving at least one for training."""
    ordered = sorted(set(groups))
    if len(ordered) < 2 or val_fraction <= 0:
        return set()
    n_val = min(len(ordered) - 1, max(1, math.floor(len(ordered) * val_fraction)))
    return set(ordered[:n_val])


def build_detector_dataset(
    db: Session,
    project_id: str,
    tile_ids: list[str],
    *,
    val_fraction: float = 0.2,
) -> Path:
    """Create a cascade detector dataset from complete detection tiles only."""
    if not tile_ids:
        raise ValueError("Select at least one complete tile")
    if not (0 <= val_fraction < 1):
        raise ValueError("val_fraction must be in [0, 1)")

    tiles = list(
        db.scalars(select(DetectionTile).where(DetectionTile.id.in_(tile_ids))).all()
    )
    if len(tiles) != len(set(tile_ids)):
        raise ValueError("One or more tiles were not found")
    for tile in tiles:
        if not tile.complete:
            raise ValueError(f"Tile {tile.id} is not marked complete")
        stack = db.get(SourceStack, tile.stack_id)
        if not stack or stack.project_id != project_id:
            raise ValueError("Tile does not belong to this project")

    settings = get_settings()
    root = settings.storage_path("simple_datasets") / project_id / f"det_{uuid.uuid4().hex}"
    root.mkdir(parents=True)

    # Group tiles by stack so each stack gets one manifest with all its boxes.
    by_stack: dict[str, list[DetectionTile]] = {}
    for tile in tiles:
        by_stack.setdefault(tile.stack_id, []).append(tile)

    stack_ids = list(by_stack.keys())
    donors = {sid: _stack_donor(db, sid) for sid in stack_ids}
    groups = {sid: donors[sid] or f"stack-{sid[:8]}" for sid in stack_ids}
    split_basis = "donor" if all(donors.values()) else "slide"
    if len(set(groups.values())) < 2:
        groups = {sid: f"stack-{sid[:8]}" for sid in stack_ids}
        split_basis = "slide"
    val_groups = _validation_groups(groups.values(), val_fraction)
    if not val_groups:
        split_basis = "none"

    entries = []
    for index, stack_id in enumerate(stack_ids):
        stack = db.get(SourceStack, stack_id)
        planes = list(
            db.scalars(
                select(StackPlane)
                .where(StackPlane.stack_id == stack_id)
                .order_by(StackPlane.order_index)
            ).all()
        )
        dims = {(p.width, p.height) for p in planes if not p.missing}
        if len(dims) != 1:
            raise ValueError(f"Stack {stack.name} planes must share dimensions")
        out = root / f"s{index}"
        out.mkdir()
        manifest = dict(
            format="astroseg-cascade-stack",
            schema_version=1,
            stack_id=stack_id,
            dimensions_xy=list(next(iter(dims))),
            order_confirmed=True,
            alignment_reviewed=True,
            pixel_size_um=[stack.pixel_size_x_um, stack.pixel_size_y_um]
            if stack.pixel_size_x_um > 0
            else None,
            depth_mode="unverified",
            planes=[
                dict(
                    plane_id=p.id,
                    path=p.absolute_path if not p.missing else None,
                    z_um=p.z_um,
                    translation_xy=[0, 0],
                )
                for p in planes
            ],
        )
        labels: dict[str, Any] = dict(
            schema_version=1,
            stack_id=stack_id,
            boxes=[],
            cells=[],
            coverage=[],
            mask_coverage=[],
            provenance={"source": "simple_detector_tiles"},
        )
        for tile in by_stack[stack_id]:
            boxes = json.loads(tile.boxes_json or "[]")
            labels["coverage"].append(
                dict(
                    plane_id=tile.plane_id,
                    kind="detector_complete",
                    xyxy=[tile.x, tile.y, tile.x + tile.width, tile.y + tile.height],
                )
            )
            for box in boxes:
                if box.get("deleted"):
                    continue
                x0, y0, x1, y1 = [float(v) for v in box["xyxy"]]
                if x1 <= x0 or y1 <= y0:
                    continue
                tx = box.get("target_xy") or [(x0 + x1) / 2, (y0 + y1) / 2]
                labels["boxes"].append(
                    dict(
                        id=box.get("id") or uuid.uuid4().hex,
                        cell_id=box.get("id") or uuid.uuid4().hex,
                        plane_id=tile.plane_id,
                        xyxy=[x0, y0, x1, y1],
                        target_xy=[float(tx[0]), float(tx[1])],
                        grade=5,
                        object_class=normalize_object_class(box.get("object_class")),
                    )
                )
        if not labels["boxes"]:
            raise ValueError(f"Complete tile group for stack {stack_id} has no boxes")
        _write_json(out / "stack.json", manifest)
        _write_json(out / "annotations.json", labels)
        entries.append(
            dict(
                manifest=f"{out.name}/stack.json",
                annotations=f"{out.name}/annotations.json",
                donor_id=groups[stack_id],
                split="val" if groups[stack_id] in val_groups else "train",
            )
        )

    dataset = dict(
        format="astroseg-cascade-dataset",
        schema_version=1,
        split_basis=split_basis,
        stacks=entries,
    )
    path = root / "dataset.json"
    _write_json(path, dataset)
    return path


def build_segmenter_dataset(
    db: Session,
    project_id: str,
    cell_ids: list[str],
    *,
    val_fraction: float = 0.2,
) -> tuple[Path, int]:
    """Create a cascade segmenter dataset from complete cell folders (Z=1..3).

    Returns (dataset_path, depth) where depth is 1 or 3.
    """
    if not cell_ids:
        raise ValueError("Select at least one complete cell folder")
    if not (0 <= val_fraction < 1):
        raise ValueError("val_fraction must be in [0, 1)")

    cells = list(db.scalars(select(CellSet).where(CellSet.id.in_(cell_ids))).all())
    if len(cells) != len(set(cell_ids)):
        raise ValueError("One or more cell folders were not found")
    for cell in cells:
        if cell.project_id != project_id:
            raise ValueError("Cell folder does not belong to this project")
        if not cell.complete:
            raise ValueError(f"Cell {cell.id} is not marked complete")

    max_planes = max(c.plane_count for c in cells)
    depth = 1 if max_planes <= 1 else 3

    settings = get_settings()
    root = settings.storage_path("simple_datasets") / project_id / f"seg_{uuid.uuid4().hex}"
    root.mkdir(parents=True)

    stack_donors = {
        sid: _stack_donor(db, sid) for sid in {c.source_stack_id for c in cells if c.source_stack_id}
    }
    groups = {
        c.id: (stack_donors[c.source_stack_id] or f"stack-{c.source_stack_id[:8]}")
        if c.source_stack_id
        else f"cell-{c.id[:8]}"
        for c in cells
    }
    if all(c.source_stack_id and stack_donors[c.source_stack_id] for c in cells):
        split_basis = "donor"
    elif all(c.source_stack_id for c in cells):
        split_basis = "slide"
    else:
        split_basis = "cell"
    if len(set(groups.values())) < 2:
        groups = {c.id: f"cell-{c.id[:8]}" for c in cells}
        split_basis = "cell"
    val_groups = _validation_groups(groups.values(), val_fraction)
    if not val_groups:
        split_basis = "none"
    entries = []

    for index, cell in enumerate(cells):
        folder = Path(cell.path)
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        planes_map: dict[str, str] = meta.get("planes") or {}
        if "000" not in planes_map:
            raise ValueError(f"Cell {cell.id} is missing center plane 000")
        size = int(meta.get("crop_size") or cell.crop_size)
        out = root / f"c{index}"
        out.mkdir()
        (out / "images").mkdir()
        (out / "masks").mkdir()

        # Ordered plane list for cascade stack: optional -001, required 000, optional 001.
        ordered_keys = [k for k in ("-001", "000", "001") if k in planes_map]
        if depth == 1:
            ordered_keys = ["000"]
        plane_records = []
        for key in ordered_keys:
            src = folder / planes_map[key]
            dest_name = f"{key}.png"
            shutil.copyfile(src, out / "images" / dest_name)
            plane_id = f"{cell.id}:{key}"
            plane_records.append(
                dict(
                    plane_id=plane_id,
                    path=f"images/{dest_name}",
                    z_um=None,
                    translation_xy=[0, 0],
                )
            )
            from .cell_export import mask_file
            mask_src = mask_file(folder, meta, key)
            if mask_src.is_file():
                shutil.copyfile(mask_src, out / "masks" / f"{key}.png")

        center_key = "000"
        center_plane_id = f"{cell.id}:{center_key}"
        manifest = dict(
            format="astroseg-cascade-stack",
            schema_version=1,
            stack_id=cell.id,
            dimensions_xy=[size, size],
            order_confirmed=True,
            alignment_reviewed=True,
            pixel_size_um=None,
            depth_mode="unverified",
            planes=plane_records,
        )
        cell_planes = []
        for key in ordered_keys:
            plane_id = f"{cell.id}:{key}"
            mask_rel = f"masks/{key}.png" if (out / "masks" / f"{key}.png").is_file() else None
            if mask_rel is None and key == center_key:
                raise ValueError(f"Cell {cell.id} is complete but has no center mask")
            if mask_rel:
                cell_planes.append(
                    dict(
                        plane_id=plane_id,
                        origin_xy=[0, 0],
                        mask_path=mask_rel,
                        complete=True,
                        presence=1,
                        soma_known=False,
                    )
                )
        labels = dict(
            schema_version=1,
            stack_id=cell.id,
            boxes=[
                dict(
                    id=cell.id,
                    cell_id=cell.id,
                    plane_id=center_plane_id,
                    xyxy=[0, 0, size, size],
                    target_xy=[size / 2, size / 2],
                    grade=5,
                )
            ],
            cells=[dict(cell_id=cell.id, grade=5, truncated=False, planes=cell_planes)],
            coverage=[],
            mask_coverage=[],
            provenance={"source": "simple_cell_sets"},
        )
        _write_json(out / "stack.json", manifest)
        _write_json(out / "annotations.json", labels)
        entries.append(
            dict(
                manifest=f"{out.name}/stack.json",
                annotations=f"{out.name}/annotations.json",
                donor_id=groups[cell.id],
                split="val" if groups[cell.id] in val_groups else "train",
            )
        )

    path = root / "dataset.json"
    _write_json(
        path,
        dict(
            format="astroseg-cascade-dataset",
            schema_version=1,
            split_basis=split_basis,
            stacks=entries,
        ),
    )
    return path, depth
