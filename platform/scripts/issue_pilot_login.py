"""Run over SSH as the pilot owner to sign in to the existing admin account."""

import os

from sqlalchemy import select

from annotator_platform.config import get_settings
from annotator_platform.db import session
from annotator_platform.db.models import User
from annotator_platform.services.ssh_login import issue


def main():
    os.umask(0o077)
    if "ANNOTATOR_CONFIG" not in os.environ:
        raise SystemExit("Set ANNOTATOR_CONFIG to the private pilot configuration.")
    if get_settings().storage.six_folder_layout:
        os.umask(0o007)
    session.init_db()
    with session.SessionLocal() as db:
        user = db.scalar(
            select(User).where(User.username == get_settings().auth.bootstrap_admin_user)
        )
        if not user or not user.is_active:
            raise SystemExit("The pilot owner account is unavailable.")
        print(issue(user.id))


if __name__ == "__main__":
    main()
