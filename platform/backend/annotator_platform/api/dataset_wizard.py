"""Guided, permission-checked preparation of immutable donor-split datasets."""

import json
import uuid
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from annotator_platform.db.simple_flow import StackTrash
from sqlalchemy import select
from sqlalchemy.orm import Session
from annotator_platform.api.routes import authorize_request
from annotator_platform.api.data_jobs import (
    prepare,
    DatasetIn,
    DatasetItem,
    storage_file,
)
from annotator_platform.db.session import get_db
from annotator_platform.db.models import (
    Project,
    ProjectMember,
    Snapshot,
    SourceStack,
    StackPlane,
    User,
)
from annotator_platform.services.auth import get_current_user
from annotator_platform.config import get_settings

router = APIRouter(dependencies=[Depends(authorize_request)])


class Selection(BaseModel):
    snapshot_id: str
    split: Literal["train", "val", "test"]
    donor_id: str = Field(min_length=1, max_length=128)
    specimen_id: str = Field(min_length=1, max_length=128)
    pixel_size_x_um: float = Field(gt=0, allow_inf_nan=False)
    pixel_size_y_um: float = Field(gt=0, allow_inf_nan=False)
    z_positions_um: list[float] = Field(min_length=1)
    modality: Literal["brightfield", "engineered"] = "brightfield"
    stain_matrix: str | None = None
    depth_mode: Literal["projection", "optical_3d"]
    depth_evidence: str = Field(min_length=8, max_length=4000)
    calibration_confirmed: bool = False

    @model_validator(mode="after")
    def reviewed(self):
        import math

        if not self.calibration_confirmed:
            raise ValueError("Review acquisition calibration before export")
        if not self.donor_id.strip() or not self.specimen_id.strip():
            raise ValueError("Real donor/specimen IDs required")
        if len(self.depth_evidence.strip()) < 8:
            raise ValueError("Explain the acquisition/depth review")
        if any(not math.isfinite(z) for z in self.z_positions_um) or any(
            b <= a for a, b in zip(self.z_positions_um, self.z_positions_um[1:])
        ):
            raise ValueError("Focal depths must be finite and strictly increasing")
        if self.modality == "brightfield" and not self.stain_matrix:
            raise ValueError("Choose a reviewed stain matrix for brightfield")
        if self.depth_mode == "optical_3d" and len(self.z_positions_um) < 2:
            raise ValueError("3D reconstruction requires more than one plane")
        return self


class WizardIn(BaseModel):
    selections: list[Selection] = Field(min_length=2)


@router.get("/projects/{project_id}/dataset-options")
def options(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    projects = db.scalars(
        select(Project)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == user.id)
    ).all()
    result = []
    for project in projects:
        for stack in db.scalars(
            select(SourceStack).where(SourceStack.project_id == project.id, SourceStack.id.not_in(select(StackTrash.stack_id)))
        ).all():
            snapshots = db.scalars(
                select(Snapshot)
                .where(Snapshot.stack_id == stack.id)
                .order_by(Snapshot.created_at.desc())
            ).all()
            if not snapshots:
                continue
            planes = db.scalars(
                select(StackPlane)
                .where(StackPlane.stack_id == stack.id)
                .order_by(StackPlane.order_index)
            ).all()
            result.append(
                {
                    "stack_id": stack.id,
                    "stack_name": stack.name,
                    "project_name": project.name,
                    "donor_id": project.donor_id,
                    "specimen_id": project.specimen_id,
                    "pixel_size_x_um": stack.pixel_size_x_um,
                    "pixel_size_y_um": stack.pixel_size_y_um,
                    "planes": [
                        {
                            "id": p.id,
                            "name": p.filename or "Missing plane",
                            "z_um": p.z_um,
                            "missing": p.missing,
                        }
                        for p in planes
                    ],
                    "snapshots": [
                        {"id": s.id, "name": s.name, "revision": s.revision}
                        for s in snapshots
                    ],
                }
            )
    return result


@router.post("/projects/{project_id}/datasets/guided")
def guided(
    project_id: str,
    body: WizardIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Validate every selection before creating requests or scheduling work.
    donors = {}
    seen = set()
    requests = []
    for selection in body.selections:
        snapshot = db.get(Snapshot, selection.snapshot_id)
        if not snapshot or not db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == snapshot.project_id,
                ProjectMember.user_id == user.id,
            )
        ):
            raise HTTPException(403)
        if snapshot.stack_id in seen:
            raise HTTPException(422, "Choose one snapshot per source stack")
        seen.add(snapshot.stack_id)
        donor = selection.donor_id.strip()
        if donors.setdefault(donor, selection.split) != selection.split:
            raise HTTPException(422, "A donor cannot cross dataset splits")
        stack = db.get(SourceStack, snapshot.stack_id)
        if not stack or db.get(StackTrash,stack.id):
            raise HTTPException(404)
        if (
            abs(stack.pixel_size_x_um - selection.pixel_size_x_um) > 1e-6
            or abs(stack.pixel_size_y_um - selection.pixel_size_y_um) > 1e-6
        ):
            raise HTTPException(
                422,
                "Selected physical spacing differs from the annotation stack. Correct registration metadata first.",
            )
        planes = db.scalars(
            select(StackPlane)
            .where(StackPlane.stack_id == stack.id)
            .order_by(StackPlane.order_index)
        ).all()
        if len(planes) != len(selection.z_positions_um):
            raise HTTPException(
                422,
                "Supply one focal depth per registered plane, including missing planes",
            )
        dimensions = {(p.width, p.height) for p in planes if not p.missing}
        if len(dimensions) != 1 or not all(
            v > 0 for v in next(iter(dimensions), (0, 0))
        ):
            raise HTTPException(
                422, "All source planes must share a valid reference field"
            )
        matrix = (
            storage_file(selection.stain_matrix) if selection.stain_matrix else None
        )
        if matrix:
            import numpy as np

            try:
                array = np.load(matrix, allow_pickle=False, mmap_mode="r")
                valid = (
                    array.shape == (3, 3)
                    and np.isfinite(array).all()
                    and abs(np.linalg.det(array)) >= 1e-8
                )
            except (ValueError, OSError, TypeError, AttributeError):
                valid = False
            if not valid:
                raise HTTPException(422, "Stain matrix must be finite, invertible 3×3")
        manifest = {
            "schema_version": 1,
            "stack_id": stack.id,
            "donor_id": donor,
            "specimen_id": selection.specimen_id.strip(),
            "split": selection.split,
            "pixel_size_um": [selection.pixel_size_x_um, selection.pixel_size_y_um],
            "dimensions_xy": list(next(iter(dimensions))),
            "modality": selection.modality,
            "depth_mode": selection.depth_mode,
            "depth_review": {
                "reviewer": user.username,
                "evidence": selection.depth_evidence,
            },
            "stain_matrix": matrix,
            "planes": [
                {
                    "plane_id": p.id,
                    "path": p.absolute_path if not p.missing else None,
                    "z_um": z,
                    "translation_xy": [0, 0],
                }
                for p, z in zip(planes, selection.z_positions_um)
            ],
        }
        requests.append((selection, snapshot, manifest))
    if not {"train", "val"}.issubset(donors.values()):
        raise HTTPException(
            422, "Independent training and validation donors are required"
        )
    folder = get_settings().storage_root / "dataset_requests" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    items = []
    for index, (selection, snapshot, manifest) in enumerate(requests):
        path = folder / f"stack_{index}.json"
        path.write_text(json.dumps(manifest, indent=2))
        items.append(
            DatasetItem(
                snapshot_id=snapshot.id, manifest_json=str(path), split=selection.split
            )
        )
    return prepare(project_id, DatasetIn(items=items), db, user)
