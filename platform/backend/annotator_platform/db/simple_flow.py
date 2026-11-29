"""Simple two-model annotation tables (detector tiles + morphology cell folders)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, _uid


class StackTrash(Base):
    __tablename__ = "stack_trash"
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), primary_key=True)
    trashed_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    trashed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class DetectionTile(Base):
    """One overlapping high-res patch used for Model-1 box annotation."""

    __tablename__ = "detection_tiles"
    __table_args__ = (
        UniqueConstraint(
            "stack_id", "plane_id", "col", "row", "tile_size", "overlap",
            name="uq_detection_tile_grid",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    plane_id: Mapped[str] = mapped_column(ForeignKey("stack_planes.id"), index=True)
    col: Mapped[int] = mapped_column(Integer)
    row: Mapped[int] = mapped_column(Integer)
    x: Mapped[int] = mapped_column(Integer)
    y: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    tile_size: Mapped[int] = mapped_column(Integer, default=4096)
    overlap: Mapped[int] = mapped_column(Integer, default=512)
    complete: Mapped[bool] = mapped_column(Boolean, default=False)
    boxes_json: Mapped[str] = mapped_column(Text, default="[]")
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ProposalReview(Base):
    __tablename__ = "detector_proposal_reviews"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    proposal: Mapped[int] = mapped_column(Integer, primary_key=True)
    tile_id: Mapped[str] = mapped_column(ForeignKey("detection_tiles.id"), index=True)
    box_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class CellSet(Base):
    """Model-2 intake folder: 1–3 same-size plane images + optional masks."""

    __tablename__ = "cell_sets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    path: Mapped[str] = mapped_column(String(1024))
    source: Mapped[str] = mapped_column(String(32), default="export")  # export|import
    source_tile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_stack_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    complete: Mapped[bool] = mapped_column(Boolean, default=False)
    plane_count: Mapped[int] = mapped_column(Integer, default=1)
    crop_size: Mapped[int] = mapped_column(Integer, default=256)
    label: Mapped[str] = mapped_column(String(256), default="")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
