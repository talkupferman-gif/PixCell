"""Additive tables; no changes to existing annotations or live database columns."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, _uid


class CascadeItem(Base):
    __tablename__ = "cascade_items"
    __table_args__ = (UniqueConstraint("stack_id", "key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    key: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(24))
    payload: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)


class CascadeEvent(Base):
    __tablename__ = "cascade_events"
    __table_args__ = (UniqueConstraint("stack_id", "request_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    stack_id: Mapped[str] = mapped_column(ForeignKey("source_stacks.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(64))
    item_key: Mapped[str] = mapped_column(String(128))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    before: Mapped[str] = mapped_column(Text)
    after: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
