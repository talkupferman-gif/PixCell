"""Read-only LIF import into per-project converted stacks.

Original LIF files stay outside PixCell storage. Converted packed-RGB stacks are
written under the project's derived-data folder, verified, then registered so
the existing viewer can open them.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.config import Settings, get_settings
from annotator_platform.db.models import Project, SourceStack, StackPlane
from annotator_platform.services.paths import (
    project_converted_dir,
    resolve_project_slide_path,
    resolve_under_import_roots,
)
from annotator_platform.services.slides import get_slide_service


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "tools" / "lif_conversion" / "lif_to_stacks.py").is_file():
            return parent
    raise HTTPException(500, "LIF conversion tools are missing from this install")


def tools_dir() -> Path:
    return repo_root() / "tools" / "lif_conversion"


def _ensure_tool_imports(settings: Settings) -> None:
    tools = str(tools_dir())
    if tools not in sys.path:
        sys.path.insert(0, tools)
    package = Path(settings.astroseg.package_path)
    for candidate in (package / "src", package, repo_root() / "astroseg" / "src"):
        marker = candidate / "astroseg"
        if marker.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def resolve_lif_file(path: str | Path, settings: Settings | None = None) -> Path:
    lif = resolve_under_import_roots(path, settings)
    if not lif.is_file() or lif.suffix.lower() != ".lif":
        raise HTTPException(400, "lif_path must be a readable .lif file")
    return lif


def list_lif_entries(folder: Path) -> list[dict]:
    entries = []
    for item in sorted(folder.iterdir()):
        if item.name.startswith("."):
            continue
        if item.is_dir():
            entries.append({"name": item.name, "path": str(item), "is_dir": True, "is_lif": False})
        elif item.is_file() and item.suffix.lower() == ".lif":
            entries.append({"name": item.name, "path": str(item), "is_dir": False, "is_lif": True})
    return entries


def _fingerprint(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _lif_python(settings: Settings) -> str:
    configured = (settings.source.lif_python or "").strip()
    if configured:
        return configured
    return sys.executable


def _readlif_available(python: str) -> bool:
    if Path(python).resolve() == Path(sys.executable).resolve():
        try:
            import readlif  # noqa: F401

            return True
        except ImportError:
            return False
    probe = subprocess.run(
        [python, "-c", "import readlif"],
        capture_output=True,
        text=True,
        check=False,
    )
    return probe.returncode == 0


def _run_tool(python: str, script: Path, args: list[str], settings: Settings) -> None:
    env = os.environ.copy()
    extra = [str(tools_dir())]
    package = Path(settings.astroseg.package_path)
    for candidate in (package / "src", package, repo_root() / "astroseg" / "src"):
        if (candidate / "astroseg").is_dir():
            extra.append(str(candidate))
    env["PYTHONPATH"] = os.pathsep.join(extra + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    result = subprocess.run(
        [python, str(script), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "LIF tool failed").strip()
        raise HTTPException(500, detail[-2000:])


def convert_validate_verify(lif: Path, out_root: Path, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    out_root.mkdir(parents=True, exist_ok=True)
    before = _fingerprint(lif)
    python = _lif_python(settings)
    if not _readlif_available(python):
        raise HTTPException(
            503,
            "LIF conversion needs readlif. Install it in the app environment or set source.lif_python.",
        )
    converter = tools_dir() / "lif_to_stacks.py"
    verifier = tools_dir() / "verify_conversion.py"
    if Path(python).resolve() == Path(sys.executable).resolve():
        _ensure_tool_imports(settings)
        import lif_to_stacks as converter_mod
        import verify_conversion as verify_mod

        try:
            code = converter_mod.main(["convert", "--lif", str(lif), "--out-root", str(out_root)])
        except SystemExit as exc:
            raise HTTPException(500, str(exc) or "LIF conversion failed") from exc
        if code:
            raise HTTPException(500, "LIF conversion failed")
        code = converter_mod.main(["validate", "--root", str(out_root)])
        if code:
            raise HTTPException(500, "Converted stacks failed validation")
        cache: dict = {}
        problems: list[str] = []
        packs = list(out_root.rglob("provenance.json"))
        if not packs:
            raise HTTPException(500, "Conversion produced no stacks")
        for prov in packs:
            found = verify_mod.verify_pack(prov.parent, cache, 3)
            problems.extend(f"{prov.parent.name}: {item}" for item in found)
        if problems:
            raise HTTPException(500, "Conversion verification failed: " + "; ".join(problems[:8]))
    else:
        _run_tool(python, converter, ["convert", "--lif", str(lif), "--out-root", str(out_root)], settings)
        _run_tool(python, converter, ["validate", "--root", str(out_root)], settings)
        _run_tool(python, verifier, ["--stack-root", str(out_root)], settings)
    if _fingerprint(lif) != before:
        raise HTTPException(500, "LIF source changed during conversion")


def _register_converted_stacks(db: Session, project: Project, converted_root: Path) -> list[str]:
    _ensure_tool_imports(get_settings())
    import register_converted_stacks as register_mod

    existing = {
        name
        for name in db.scalars(select(SourceStack.name).where(SourceStack.project_id == project.id))
    }
    registered: list[str] = []
    first_plane: Path | None = None
    for item in register_mod.collect_stacks(converted_root):
        payload = register_mod.stack_payload(item, converted_root)
        if payload["name"] in existing:
            continue
        stack = SourceStack(
            project_id=project.id,
            name=payload["name"],
            pixel_size_x_um=payload["pixel_size_x_um"],
            pixel_size_y_um=payload["pixel_size_y_um"],
            notes=payload["notes"],
        )
        db.add(stack)
        db.flush()
        for plane in payload["planes"]:
            abs_path = None
            width = height = levels = 0
            if not plane["missing"] and plane["filename"]:
                abs_path = str((converted_root / plane["filename"]).resolve())
                resolve_project_slide_path(abs_path, project)
                info = get_slide_service().info(Path(abs_path))
                width, height, levels = info.width, info.height, info.levels
                if first_plane is None:
                    first_plane = Path(abs_path)
            db.add(
                StackPlane(
                    stack_id=stack.id,
                    order_index=plane["order_index"],
                    z_um=plane["z_um"],
                    filename=plane["filename"],
                    absolute_path=abs_path,
                    missing=plane["missing"],
                    width=width,
                    height=height,
                    levels=levels,
                )
            )
        registered.append(stack.name)
        existing.add(stack.name)
    if first_plane is not None and not project.thumbnail_path:
        thumb_path = get_settings().storage_path("tiles") / f"project_{project.id}_thumb.jpg"
        thumb_path.parent.mkdir(parents=True, exist_ok=True)
        thumb_path.write_bytes(get_slide_service().thumbnail(first_plane))
        project.thumbnail_path = str(thumb_path)
    project.updated_at = datetime.utcnow()
    return registered


def import_lif_into_project(db: Session, project: Project, lif_path: str) -> dict:
    settings = get_settings()
    lif = resolve_lif_file(lif_path, settings)
    converted = project_converted_dir(project.id, settings)
    source = Path(project.source_folder).resolve() if project.source_folder else None
    if source is not None and source != converted:
        raise HTTPException(
            409,
            "LIF import is only available for projects created from a LIF file. "
            "SVS projects keep their original source folder.",
        )
    if source != converted:
        project.source_folder = str(converted)
    convert_validate_verify(lif, converted, settings)
    registered = _register_converted_stacks(db, project, converted)
    db.commit()
    db.refresh(project)
    stacks = list(db.scalars(select(SourceStack).where(SourceStack.project_id == project.id)))
    return {
        "project_id": project.id,
        "source_folder": project.source_folder,
        "lif_path": str(lif),
        "registered": registered,
        "stack_count": len(stacks),
    }
