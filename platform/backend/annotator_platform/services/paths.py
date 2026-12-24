from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException

from annotator_platform.config import Settings, get_settings

SVS_EXTENSIONS = {
    ".svs",
    ".tif",
    ".tiff",
    ".ndpi",
    ".vms",
    ".vmu",
    ".scn",
    ".mrxs",
    ".svslide",
}


def _under_any(candidate: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def resolve_under_permitted(path: str | Path, settings: Settings | None = None) -> Path:
    """Resolve a client-supplied path and ensure it stays under permitted roots."""
    settings = settings or get_settings()
    candidate = Path(path).expanduser().resolve()
    if _under_any(candidate, settings.permitted_roots()):
        return candidate
    raise HTTPException(
        status_code=403, detail=f"Path not under permitted roots: {candidate}"
    )


def project_data_dir(project_id: str, settings: Settings | None = None) -> Path:
    """Per-project derived storage, matching the existing cell-set layout."""
    settings = settings or get_settings()
    return (settings.storage_path("cell_sets") / project_id).resolve()


def project_converted_dir(project_id: str, settings: Settings | None = None) -> Path:
    return project_data_dir(project_id, settings) / "converted"


def resolve_under_import_roots(path: str | Path, settings: Settings | None = None) -> Path:
    """Resolve a LIF import path. Import roots are read-only and are not browse roots."""
    settings = settings or get_settings()
    roots = settings.import_roots()
    if not roots:
        raise HTTPException(status_code=503, detail="LIF import roots are not configured")
    candidate = Path(path).expanduser().resolve()
    if _under_any(candidate, roots):
        return candidate
    raise HTTPException(
        status_code=403, detail=f"Path not under LIF import roots: {candidate}"
    )


def resolve_project_slide_path(
    path: str | Path, project, settings: Settings | None = None
) -> Path:
    """Allow SVS/TIFF under permitted roots, or derived stacks in this project's storage."""
    settings = settings or get_settings()
    candidate = Path(path).expanduser().resolve()
    if _under_any(candidate, settings.permitted_roots()):
        return candidate
    source = Path(project.source_folder).expanduser().resolve()
    converted_home = project_converted_dir(project.id, settings)
    if source == converted_home or _under_any(source, [project_data_dir(project.id, settings)]):
        if candidate == source or _under_any(candidate, [source]):
            return candidate
    raise HTTPException(
        status_code=403, detail=f"Path not under permitted roots: {candidate}"
    )


def list_svs_in_folder(folder: Path) -> list[Path]:
    files = []
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.suffix.lower() in SVS_EXTENSIONS:
            files.append(p)
    return files


def is_image_file(path: Path) -> bool:
    return path.suffix.lower() in SVS_EXTENSIONS
