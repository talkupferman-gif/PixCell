from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    user_id: str


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=12, max_length=128)
    display_name: str = ""


class BrowseIn(BaseModel):
    path: str


class LifBrowseIn(BaseModel):
    path: str


class LifProjectCreate(BaseModel):
    name: str
    lif_path: str
    description: str = ""
    detector_tile_size: int = 4096
    detector_overlap: int = 512
    workflow: str = "instance_masks"


class LifImportIn(BaseModel):
    lif_path: str


class ProjectCreate(BaseModel):
    name: str
    description: str = ""
    source_folder: str
    donor_id: str = ""
    specimen_id: str = ""
    stain: str = ""
    detector_tile_size: int = 4096
    detector_overlap: int = 512
    workflow: str = "two_model"


class InstanceRunIn(BaseModel):
    method: str = "dapi_seeded_zlink"
    allow_real_tissue: bool = False
    depth_reviewer: str = ""
    depth_evidence: str = ""
    min_area: int = 8
    min_distance: int = 4
    min_iou: float = 0.2


class ProjectDetectorSettings(BaseModel):
    detector_tile_size: int = Field(ge=256, le=8192)
    detector_overlap: int = Field(ge=0, le=4096)


class PlaneIn(BaseModel):
    order_index: int
    z_um: float | None = None
    filename: str | None = None
    missing: bool = False


class StackCreate(BaseModel):
    name: str
    planes: list[PlaneIn]
    pixel_size_x_um: float = 0.25
    pixel_size_y_um: float = 0.25
    notes: str = ""


class WorkRegionCreate(BaseModel):
    name: str
    notes: str = ""
    x: float
    y: float
    width: float
    height: float
    plane_ids: list[str]
    completion_score: int = 1


class WorkRegionUpdate(BaseModel):
    name: str | None = None
    notes: str | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None
    plane_ids: list[str] | None = None
    completion_score: int | None = None


class OpIn(BaseModel):
    client_op_id: str
    base_revision: int
    op_type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class SnapshotIn(BaseModel):
    name: str
    notes: str = ""
    stack_id: str


class TrainJobIn(BaseModel):
    snapshot_id: str
    dataset_json: str | None = None
    criteria: str | None = None
    mode: str = "2.5d"  # 2d|2.5d|3d
    name: str = "train"
    epochs: int = 2
    batch_size: int = 1
    learning_rate: float = 1e-4
    seed: int = 0
    init_from_model_id: str | None = None
    semi_supervised: str | None = None  # None|consistency|pseudo_label
    unlabeled_regions: list[dict[str, Any]] = Field(default_factory=list)
    unlabeled_dataset: str | None = None
    consistency_weight: float = Field(default=0.1, ge=0)
    pseudo_label_weight: float = Field(default=0.25, ge=0)
    teacher_confidence: float = Field(default=0.9, gt=0.5, lt=1)
    width: int = Field(default=24, ge=4)
    queries: int = Field(default=32, ge=1)
    patch_size: int = Field(default=128, ge=16)
    resources: dict[str, Any] = Field(default_factory=dict)


class PredictJobIn(BaseModel):
    manifest_json: str | None = None
    calibration: str | None = None
    model_id: str
    stack_id: str
    work_region_ids: list[str] = Field(default_factory=list)
    scope: str = "work_regions"  # work_regions|stack|selected_stacks
    resources: dict[str, Any] = Field(default_factory=dict)


class AcceptSuggestionIn(BaseModel):
    suggestion_set_id: str
    cell_ids: list[str]
    grade: int = 3
