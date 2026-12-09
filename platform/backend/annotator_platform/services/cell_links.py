"""Publish the active revision at the human-readable cell path after SQLite commits."""
import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings


def install(engine):
    with engine.begin() as db:
        db.exec_driver_sql("""CREATE TABLE IF NOT EXISTS cell_link_updates
            (id TEXT PRIMARY KEY, project TEXT, stack TEXT, tile TEXT)""")
        for op, row in [("INSERT", "NEW"), ("UPDATE OF path", "NEW"), ("DELETE", "OLD")]:
            name = op.split()[0].lower()
            db.exec_driver_sql(f"""CREATE TRIGGER IF NOT EXISTS cell_link_{name} AFTER {op} ON cell_sets
                BEGIN INSERT OR REPLACE INTO cell_link_updates VALUES
                ({row}.id,{row}.project_id,{row}.source_stack_id,{row}.source_tile_id); END""")


@event.listens_for(Session, "after_commit")
def publish(session):
    settings = get_settings()
    if not settings.storage.six_folder_layout:
        return
    with session.get_bind().connect() as db:
        if not db.exec_driver_sql("SELECT 1 FROM cell_link_updates LIMIT 1").first():
            return
        db.exec_driver_sql("BEGIN IMMEDIATE")
        rows = db.exec_driver_sql("""SELECT u.id,u.project,u.stack,u.tile,c.path
            FROM cell_link_updates u LEFT JOIN cell_sets c ON c.id=u.id""")
        for ident, project, stack, tile, path in rows:
            home = settings.storage_path("cell_sets") / project
            home = home / "stacks" / stack / "tiles" / tile / "stage2" if stack and tile else home / "imports"
            link = home / ident
            if not path:
                if link.is_symlink():
                    link.unlink()
            elif link != Path(path):
                home.mkdir(parents=True, exist_ok=True)
                tmp = home / (".link-" + uuid4().hex)
                tmp.symlink_to(path, target_is_directory=True)
                os.replace(tmp, link)
        db.exec_driver_sql("DELETE FROM cell_link_updates")
        db.commit()

