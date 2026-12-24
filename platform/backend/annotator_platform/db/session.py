from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from annotator_platform.config import INSECURE_DEFAULT, get_settings
from annotator_platform.db.models import Base, Project, ProjectMember, Role, User
from annotator_platform.services import stack_history
from annotator_platform.db import cascade as _cascade_tables  # register additive tables
from annotator_platform.db import simple_flow as _simple_flow_tables  # noqa: F401

_engine = None
SessionLocal = None

ALLOW_INSECURE_ENV = "ANNOTATOR_ALLOW_INSECURE_DEFAULTS"


def _insecure_allowed() -> bool:
    return os.environ.get(ALLOW_INSECURE_ENV) == "1"


def init_db(*, reset: bool = False) -> None:
    global _engine, SessionLocal
    if SessionLocal is not None and not reset:
        return
    if reset and _engine is not None:
        _engine.dispose()
        SessionLocal = None
        _engine = None
    settings = get_settings()
    if settings.app.secret_key == INSECURE_DEFAULT and not _insecure_allowed():
        raise RuntimeError(
            f"app.secret_key is still the default {INSECURE_DEFAULT!r}. Set a random "
            f"secret in the configuration, or set {ALLOW_INSECURE_ENV}=1 for local testing."
        )
    settings.storage_root.mkdir(parents=True, exist_ok=True)
    for name in ("masks", "snapshots", "jobs", "tiles", "cell_sets", "simple_datasets"):
        settings.storage_path(name).mkdir(parents=True, exist_ok=True)
    if not settings.storage.six_folder_layout:
        (settings.storage_root / "models").mkdir(exist_ok=True)

    connect_args = {}
    url = settings.database.url
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        db_path = url.replace("sqlite:///", "")
        Path = __import__("pathlib").Path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    _engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):
        _configure_sqlite(_engine)
    SessionLocal = sessionmaker(
        bind=_engine, autoflush=False, autocommit=False, future=True
    )
    try:
        Base.metadata.create_all(_engine)
        _ensure_project_detector_columns(_engine)
        if url.startswith("sqlite"):
            _install_tile_counts(_engine)
            if settings.storage.six_folder_layout:
                from annotator_platform.services import cell_links
                cell_links.install(_engine)
        _bootstrap_admin()
        with SessionLocal() as db:
            sync_site_admins(db)
            stack_history.seed(db)
    except BaseException:
        _engine.dispose()
        SessionLocal = None
        _engine = None
        raise


def _install_tile_counts(engine):
    count = "(SELECT COUNT(*) FROM json_each({}) WHERE COALESCE(json_extract(value, '$.deleted'), 0)=0)"
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS tile_box_counts (id TEXT PRIMARY KEY, n INTEGER NOT NULL)")
        for operation in ("INSERT", "UPDATE OF boxes_json"):
            trigger = "tile_counts_" + operation.split()[0].lower()
            conn.exec_driver_sql(f"CREATE TRIGGER IF NOT EXISTS {trigger} AFTER {operation} ON detection_tiles "
                                 f"BEGIN INSERT OR REPLACE INTO tile_box_counts VALUES(NEW.id, {count.format('NEW.boxes_json')}); END")
        conn.exec_driver_sql("CREATE TRIGGER IF NOT EXISTS tile_counts_delete AFTER DELETE ON detection_tiles "
                             "BEGIN DELETE FROM tile_box_counts WHERE id=OLD.id; END")
        conn.exec_driver_sql("INSERT OR IGNORE INTO tile_box_counts SELECT id, " + count.format('boxes_json') +
                             " FROM detection_tiles WHERE id NOT IN (SELECT id FROM tile_box_counts)")


def _configure_sqlite(engine) -> None:
    db = get_settings().database
    timeout = int(db.sqlite_busy_timeout_ms)
    wal = db.sqlite_wal

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={timeout}")
        if wal:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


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
        if "workflow" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE projects ADD COLUMN workflow VARCHAR(32) DEFAULT 'two_model'"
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
        if settings.auth.bootstrap_admin_password == INSECURE_DEFAULT and not _insecure_allowed():
            raise RuntimeError(
                f"auth.bootstrap_admin_password is still the default {INSECURE_DEFAULT!r}. "
                f"Set a password in the configuration, or set {ALLOW_INSECURE_ENV}=1 for local testing."
            )
        user = User(
            username=settings.auth.bootstrap_admin_user,
            display_name="Admin",
            password_hash=hash_password(settings.auth.bootstrap_admin_password),
        )
        db.add(user)
        db.commit()


def sync_site_admins(db: Session) -> None:
    """Give every active site admin the admin role in every project.

    Owners keep their role; editors are promoted. Commits the session.
    """
    from annotator_platform.services.auth import site_admin_usernames

    users = db.scalars(
        select(User).where(
            User.username.in_(site_admin_usernames()), User.is_active.is_(True)
        )
    ).all()
    if not users:
        return
    project_ids = db.scalars(select(Project.id)).all()
    for user in users:
        memberships = {
            m.project_id: m
            for m in db.scalars(
                select(ProjectMember).where(ProjectMember.user_id == user.id)
            )
        }
        for project_id in project_ids:
            member = memberships.get(project_id)
            if member is None:
                db.add(ProjectMember(project_id=project_id, user_id=user.id, role=Role.admin))
            elif member.role == Role.editor:
                member.role = Role.admin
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
