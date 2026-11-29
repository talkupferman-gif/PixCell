from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from annotator_platform.config import get_settings
from annotator_platform.db.models import Base, User
from annotator_platform.db import cascade as _cascade_tables  # register additive tables
from annotator_platform.db import simple_flow as _simple_flow_tables  # noqa: F401

_engine = None
SessionLocal = None


def init_db(*, reset: bool = False) -> None:
    global _engine, SessionLocal
    if SessionLocal is not None and not reset:
        return
    if reset and _engine is not None:
        _engine.dispose()
        SessionLocal = None
        _engine = None
    settings = get_settings()
    settings.storage_root.mkdir(parents=True, exist_ok=True)
    (settings.storage_root / "masks").mkdir(exist_ok=True)
    (settings.storage_root / "snapshots").mkdir(exist_ok=True)
    (settings.storage_root / "jobs").mkdir(exist_ok=True)
    (settings.storage_root / "models").mkdir(exist_ok=True)
    (settings.storage_root / "tiles").mkdir(exist_ok=True)
    (settings.storage_root / "cell_sets").mkdir(exist_ok=True)
    (settings.storage_root / "simple_datasets").mkdir(exist_ok=True)

    connect_args = {}
    url = settings.database.url
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        db_path = url.replace("sqlite:///", "")
        Path = __import__("pathlib").Path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    _engine = create_engine(url, connect_args=connect_args, future=True)
    SessionLocal = sessionmaker(
        bind=_engine, autoflush=False, autocommit=False, future=True
    )
    Base.metadata.create_all(_engine)
    _ensure_project_detector_columns(_engine)
    _bootstrap_admin()


def _ensure_project_detector_columns(engine) -> None:
    """SQLite create_all does not add new columns to existing tables."""
    from sqlalchemy import text

    url = str(engine.url)
    if not url.startswith("sqlite"):
        return
    with engine.begin() as conn:
        cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(projects)")).fetchall()
        }
        if "detector_tile_size" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE projects ADD COLUMN detector_tile_size INTEGER DEFAULT 4096"
                )
            )
        if "detector_overlap" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE projects ADD COLUMN detector_overlap INTEGER DEFAULT 512"
                )
            )


def _bootstrap_admin() -> None:
    from annotator_platform.services.auth import hash_password

    assert SessionLocal is not None
    settings = get_settings()
    with SessionLocal() as db:
        existing = db.scalar(
            select(User).where(User.username == settings.auth.bootstrap_admin_user)
        )
        if existing:
            return
        user = User(
            username=settings.auth.bootstrap_admin_user,
            display_name="Admin",
            password_hash=hash_password(settings.auth.bootstrap_admin_password),
        )
        db.add(user)
        db.commit()


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        init_db()
    assert SessionLocal is not None
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
