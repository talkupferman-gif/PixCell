"""Proposal instance-mask runs for the side-project workflow.

Outputs stay in a short storage folder so Windows zarr writes stay under MAX_PATH.
They are review proposals, not accepted labels.
"""
from __future__ import annotations

import csv
import json
import sys
import threading
from io import BytesIO
from pathlib import Path

import numpy as np
from fastapi import HTTPException
from PIL import Image

from annotator_platform.config import get_settings
from annotator_platform.db.models import Project, SourceStack, StackPlane
from annotator_platform.services.paths import resolve_project_slide_path

_LOCKS: dict[str, threading.Lock] = {}
_THREADS: dict[str, threading.Thread] = {}


def _ensure_astroseg() -> None:
    settings = get_settings()
    package = Path(settings.astroseg.package_path)
    here = Path(__file__).resolve()
    repo = next(
        (parent for parent in here.parents if (parent / "astroseg" / "src" / "astroseg").is_dir()),
        None,
    )
    for candidate in (package / "src", package, None if repo is None else repo / "astroseg" / "src"):
        if candidate is None:
            continue
        marker = candidate / "astroseg"
        if marker.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def run_dir(project_id: str, stack_id: str) -> Path:
    # Keep this short: Windows zarr writes fail when nested UUID paths exceed MAX_PATH.
    settings = get_settings()
    root = settings.storage_root / "working" / "p" if settings.storage.six_folder_layout else settings.storage_root / "p"
    path = root / stack_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def find_stack_manifest(project: Project, planes: list[StackPlane]) -> Path:
    for plane in planes:
        if not plane.absolute_path:
            continue
        slide = resolve_project_slide_path(plane.absolute_path, project)
        manifest = slide.parent / "stack.json"
        if manifest.is_file():
            return manifest
    raise HTTPException(400, "This stack has no converted stack.json manifest")


def _status_path(folder: Path) -> Path:
    return folder / "status.json"


def read_status(folder: Path) -> dict:
    path = _status_path(folder)
    if not path.is_file():
        return {"status": "idle", "accepted": False, "origin": "proposal"}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_status(folder: Path, payload: dict) -> None:
    tmp = folder / "status.json.tmp"
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(_status_path(folder))


def start_run(
    project: Project,
    stack: SourceStack,
    planes: list[StackPlane],
    *,
    method: str,
    allow_real_tissue: bool,
    depth_review: dict | None,
    min_area: int,
    min_distance: int,
    min_iou: float,
) -> dict:
    folder = run_dir(project.id, stack.id)
    lock = _LOCKS.setdefault(stack.id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "An instance proposal run is already active for this stack")
    try:
        current = read_status(folder)
        live = _THREADS.get(stack.id)
        if current.get("status") == "running" and live is not None and live.is_alive():
            raise HTTPException(409, "An instance proposal run is already active for this stack")
        manifest = find_stack_manifest(project, planes)
        _write_status(
            folder,
            {
                "status": "running",
                "accepted": False,
                "origin": "proposal",
                "method": method,
                "stack_id": stack.id,
            },
        )
    except Exception:
        lock.release()
        raise

    def worker() -> None:
        try:
            _ensure_astroseg()
            from astroseg.instance_workflow import run_instance_workflow

            output = folder / "run"
            if output.exists():
                for child in sorted(output.rglob("*"), reverse=True):
                    if child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        child.rmdir()
                output.rmdir()
            report = run_instance_workflow(
                manifest,
                output,
                method=method,
                allow_real_tissue=allow_real_tissue,
                depth_review=depth_review,
                min_area=min_area,
                min_distance=min_distance,
                min_iou=min_iou,
            )
            payload = json.loads(Path(report).read_text(encoding="utf-8"))
            _write_status(
                folder,
                {
                    "status": "complete",
                    "accepted": False,
                    "origin": "proposal",
                    "method": method,
                    "stack_id": stack.id,
                    "cells": payload.get("cells", 0),
                    "dataset_type": payload.get("dataset_type"),
                    "human_accuracy_gate": "pending",
                    "note": "Proposal instance masks are not accepted labels.",
                },
            )
        except Exception as exc:  # noqa: BLE001
            _write_status(
                folder,
                {
                    "status": "failed",
                    "accepted": False,
                    "origin": "proposal",
                    "error": str(exc),
                    "stack_id": stack.id,
                },
            )
        finally:
            lock.release()

    thread = threading.Thread(target=worker, daemon=True)
    _THREADS[stack.id] = thread
    thread.start()
    return read_status(folder)


def _load_cells(folder: Path):
    _ensure_astroseg()
    from astroseg.volume_io import Annotations
    import zarr

    run = folder / "run"
    report_path = run / "reconstruction.json"
    if not report_path.is_file():
        raise HTTPException(404, "No completed proposal run for this stack")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    cells_path = run / "cells.zarr"
    if not cells_path.exists():
        raise HTTPException(404, "Proposal masks are missing")
    root = zarr.open_group(str(cells_path), mode="r")
    shape = tuple(root.attrs["shape_zyx"])
    labels = Annotations(cells_path, shape)
    return report, labels, shape


def list_cells(folder: Path) -> dict:
    status = read_status(folder)
    if status.get("status") != "complete":
        return {"status": status, "cells": []}
    report, labels, shape = _load_cells(folder)
    morphology = {}
    table = folder / "run" / "morphology.csv"
    if table.is_file():
        with table.open(encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                morphology[row["cell_id"]] = row
    cells = []
    for cell in labels.cells:
        cell_id = cell.attrs["cell_id"]
        row = morphology.get(cell_id, {})
        cells.append(
            {
                "cell_id": cell_id,
                "bbox_zyx": list(cell.attrs["bbox_zyx"]),
                "mask_voxels": int(np.asarray(cell["mask"]).sum()),
                "measurement_status": row.get("measurement_status"),
                "process_length_um": row.get("process_length_um") or None,
                "branch_points": row.get("branch_points") or None,
                "review_status": "unreviewed",
            }
        )
    return {
        "status": status,
        "report": report,
        "shape_zyx": list(shape),
        "cells": cells,
        "accepted": False,
        "note": "Proposal instance masks are not accepted labels.",
    }


def plane_proposals(folder: Path, plane_index: int) -> list[dict]:
    status = read_status(folder)
    if status.get("status") != "complete":
        return []
    _report, labels, shape = _load_cells(folder)
    if not 0 <= plane_index < shape[0]:
        raise HTTPException(400, "plane_index is outside the stack")
    cells = []
    for cell in labels.cells:
        origin = [int(v) for v in cell.attrs["bbox_zyx"]]
        z0, y0, x0 = origin
        mask = np.asarray(cell["mask"])
        local_z = plane_index - z0
        if local_z < 0 or local_z >= mask.shape[0]:
            continue
        plane_mask = np.asarray(mask[local_z], bool)
        if not plane_mask.any():
            continue
        ys, xs = np.where(plane_mask)
        cells.append(
            {
                "cell_id": str(cell.attrs["cell_id"]),
                "x": int(x0 + xs.min()),
                "y": int(y0 + ys.min()),
                "width": int(xs.max() - xs.min() + 1),
                "height": int(ys.max() - ys.min() + 1),
                "origin": "proposal",
                "review_status": "unreviewed",
            }
        )
    return cells


def proposal_mask_png(folder: Path, plane_index: int, cell_id: str) -> bytes:
    _report, labels, shape = _load_cells(folder)
    if not 0 <= plane_index < shape[0]:
        raise HTTPException(400, "plane_index is outside the stack")
    for cell in labels.cells:
        if str(cell.attrs["cell_id"]) != cell_id:
            continue
        origin = [int(v) for v in cell.attrs["bbox_zyx"]]
        z0, y0, x0 = origin
        mask = np.asarray(cell["mask"])
        local_z = plane_index - z0
        if local_z < 0 or local_z >= mask.shape[0]:
            break
        plane_mask = np.asarray(mask[local_z], bool)
        if not plane_mask.any():
            break
        ys, xs = np.where(plane_mask)
        crop = plane_mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        image = np.zeros((*crop.shape, 4), np.uint8)
        image[crop] = (255, 255, 255, 255)
        buf = BytesIO()
        Image.fromarray(image, mode="RGBA").save(buf, format="PNG")
        return buf.getvalue()
    raise HTTPException(404, "Proposal cell is not on this plane")


def overlay_png(
    folder: Path,
    plane_path: Path,
    plane_index: int,
    max_size: int = 1024,
    show_proposals: bool = True,
) -> bytes:
    status = read_status(folder)
    image = Image.open(plane_path).convert("RGB")
    if not show_proposals or status.get("status") != "complete":
        image.thumbnail((max_size, max_size))
        buf = BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    _report, labels, shape = _load_cells(folder)
    if not 0 <= plane_index < shape[0]:
        raise HTTPException(400, "plane_index is outside the stack")
    canvas = np.asarray(image).astype(np.float32)
    colors = [
        (255, 80, 80),
        (80, 220, 120),
        (80, 160, 255),
        (255, 200, 60),
        (220, 80, 220),
        (60, 220, 220),
    ]
    for index, cell in enumerate(labels.cells):
        origin = [int(v) for v in cell.attrs["bbox_zyx"]]
        z0, y0, x0 = origin
        mask = np.asarray(cell["mask"])
        local_z = plane_index - z0
        if local_z < 0 or local_z >= mask.shape[0]:
            continue
        plane_mask = mask[local_z]
        color = np.array(colors[index % len(colors)], dtype=np.float32)
        region = canvas[y0 : y0 + plane_mask.shape[0], x0 : x0 + plane_mask.shape[1]]
        region[plane_mask] = region[plane_mask] * 0.45 + color * 0.55
    out = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8))
    out.thumbnail((max_size, max_size))
    buf = BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()
