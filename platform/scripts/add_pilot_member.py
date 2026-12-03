"""Create a named account and grant it access to selected pilot projects."""

import argparse
from getpass import getpass
import re

from sqlalchemy import select

from annotator_platform.db import session
from annotator_platform.db.models import Project, ProjectMember, Role, User
from annotator_platform.services.auth import hash_password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--project", action="append", required=True, help="Exact project name")
    parser.add_argument(
        "--role", choices=[Role.editor.value, Role.admin.value], default=Role.editor.value,
        help="editor annotates; admin also manages settings, datasets and jobs",
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", args.username):
        parser.error("Use a username of 1 to 64 letters, numbers, periods, underscores or hyphens.")
    role = Role(args.role)
    session.init_db()
    with session.SessionLocal() as db:
        projects = []
        for name in dict.fromkeys(args.project):
            matches = db.scalars(select(Project).where(Project.name == name)).all()
            if len(matches) != 1:
                parser.error(f"Expected exactly one project named {name!r}.")
            projects.append(matches[0])

        user = db.scalar(select(User).where(User.username == args.username))
        if user is None:
            password = getpass("New password: ")
            if len(password) < 12 or password != getpass("Confirm password: "):
                parser.error("Passwords must match and contain at least 12 characters.")
            user = User(
                username=args.username, display_name=args.username,
                password_hash=hash_password(password),
            )
            db.add(user)
            db.flush()
        elif not user.is_active:
            parser.error("This account is inactive.")

        for project in projects:
            existing = db.scalar(select(ProjectMember).where(
                ProjectMember.project_id == project.id, ProjectMember.user_id == user.id,
            ))
            if existing is None:
                db.add(ProjectMember(project_id=project.id, user_id=user.id, role=role))
            elif existing.role == Role.editor and role == Role.admin:
                existing.role = Role.admin
        db.commit()
        session.sync_site_admins(db)
        for project in projects:
            granted = db.scalar(select(ProjectMember.role).where(
                ProjectMember.project_id == project.id, ProjectMember.user_id == user.id,
            ))
            print(f"{args.username} is {granted.value} in {project.name!r}.")


if __name__ == "__main__":
    main()
