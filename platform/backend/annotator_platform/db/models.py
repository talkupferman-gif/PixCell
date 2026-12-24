from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Role(str, enum.Enum):
    owner = "owner"
    admin = "admin"
    editor = "editor"


class JobStatus(str, enum.Enum):
    waiting = "waiting"
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"
    canceled = "canceled"


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    name: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    source_folder: Mapped[str] = mapped_column(String(1024))
    donor_id: Mapped[str] = mapped_column(String(128), default="")
    specimen_id: Mapped[str] = mapped_column(String(128), default="")
    stain: Mapped[str] = mapped_column(String(128), default="")
    thumbnail_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Model-1 detection grid — chosen when the project is created, not per tile visit.
    detector_tile_size: Mapped[int] = mapped_column(Integer, default=4096)
    detector_overlap: Mapped[int] = mapped_column(Integer, default=512)
    workflow: Mapped[str] = mapped_column(String(32), default="two_model")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    members: Mapped[list[ProjectMember]] = relationship(back_populates="project")
    stacks: Mapped[list[SourceStack]] = relationship(back_populates="project")


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.editor)

    project: Mapped[Project] = relationship(back_populates="members")


class SourceStack(Base):
    __tablename__ = "source_stacks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(256))
    pixel_size_x_um: Mapped[float] = mapped_column(Float, default=0.25)
    pixel_size_y_um: Mapped[float] = mapped_column(Float, default=0.25)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    project: Mapped[Project] = relationship(back_populates="stacks")
    planes: Mapped[list[StackPlane]] = relationship(
        back_populates="stack", order_by="StackPlane.order_index"
    )
    work_regions: Mapped[list[WorkRegion]] = relationship(back_populates="stack")


class StackPlane(Base):
    __tablename__ = "stack_planes"
    __table_args__ = (UniqueConstraint("stack_id", "order_index"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    order_index: Mapped[int] = mapped_column(Integer)
    z_um: Mapped[float | None] = mapped_column(Float, nullable=True)
    filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    absolute_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    missing: Mapped[bool] = mapped_column(Boolean, default=False)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    levels: Mapped[int] = mapped_column(Integer, default=1)

    stack: Mapped[SourceStack] = relationship(back_populates="planes")


class WorkRegion(Base):
    """Saved rectangular view of shared annotations (not an independent label set)."""

    __tablename__ = "work_regions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    name: Mapped[str] = mapped_column(String(256))
    notes: Mapped[str] = mapped_column(Text, default="")
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    width: Mapped[float] = mapped_column(Float)
    height: Mapped[float] = mapped_column(Float)
    plane_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    completion_score: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    stack: Mapped[SourceStack] = relationship(back_populates="work_regions")


class Cell(Base):
    """Stable 3D identity scoped to a source stack."""

    __tablename__ = "cells"
    __table_args__ = (UniqueConstraint("stack_id", "stable_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    stable_id: Mapped[str] = mapped_column(String(64), index=True)
    grade: Mapped[int] = mapped_column(Integer, default=0)  # 0 unset, 1-5 human
    soma_status: Mapped[str] = mapped_column(
        String(32), default="unknown"
    )  # known_present|known_absent|unknown
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    color: Mapped[str] = mapped_column(String(16), default="#4FC3F7")
    notes: Mapped[str] = mapped_column(Text, default="")
    origin: Mapped[str] = mapped_column(
        String(32), default="human"
    )  # human|accepted_suggestion|interpolated
    review_status: Mapped[str] = mapped_column(String(32), default="unreviewed")
    model_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class CellPlaneMask(Base):
    """Per-plane geometry chunk for a 3D cell (overlapping cells allowed)."""

    __tablename__ = "cell_plane_masks"
    __table_args__ = (UniqueConstraint("cell_id", "plane_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    cell_id: Mapped[str] = mapped_column(ForeignKey("cells.id"), index=True)
    plane_id: Mapped[str] = mapped_column(ForeignKey("stack_planes.id"), index=True)
    # Bounding box in reference level-0 pixels
    x: Mapped[int] = mapped_column(Integer)
    y: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    # RLE or PNG path under storage; for small ROIs we store PNG relative path
    mask_path: Mapped[str] = mapped_column(String(1024))
    soma_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    provenance: Mapped[str] = mapped_column(String(32), default="manual")
    revision: Mapped[int] = mapped_column(Integer, default=1)


class CoverageRegion(Base):
    __tablename__ = "coverage_regions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    plane_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(
        String(32)
    )  # fully_annotated|background|uncertain
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    width: Mapped[float] = mapped_column(Float)
    height: Mapped[float] = mapped_column(Float)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class AnnotationOp(Base):
    """Versioned annotation operation for optimistic concurrency."""

    __tablename__ = "annotation_ops"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    client_op_id: Mapped[str] = mapped_column(String(64), index=True)
    base_revision: Mapped[int] = mapped_column(Integer)
    result_revision: Mapped[int] = mapped_column(Integer)
    op_type: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(32), default="applied"
    )  # applied|conflict|rejected
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class StackRevision(Base):
    __tablename__ = "stack_revisions"

    stack_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    stack_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(256))
    notes: Mapped[str] = mapped_column(Text, default="")
    revision: Mapped[int] = mapped_column(Integer)
    path: Mapped[str] = mapped_column(String(1024))
    immutable: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(
        String(64)
    )  # train|predict|export|pseudo_label|evaluate
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus), default=JobStatus.waiting
    )
    scheduler_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    config_json: Mapped[str] = mapped_column(Text, default="{}")
    log_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    output_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ModelRegistry(Base):
    __tablename__ = "models"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(256))
    architecture: Mapped[str] = mapped_column(String(64), default="volume")
    checkpoint_format: Mapped[str] = mapped_column(
        String(64), default="astroseg-volume-v1"
    )
    checkpoint_path: Mapped[str] = mapped_column(String(1024))
    parent_model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    snapshot_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    metrics_json: Mapped[str] = mapped_column(Text, default="{}")
    grade_policy_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SuggestionSet(Base):
    __tablename__ = "suggestion_sets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("models.id"))
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    path: Mapped[str] = mapped_column(String(1024))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
