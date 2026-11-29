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


def resolve_under_permitted(path: str | Path, settings: Settings | None = None) -> Path:
    """Resolve a client-supplied path and ensure it stays under permitted roots."""
    settings = settings or get_settings()
    candidate = Path(path).expanduser().resolve()
    roots = settings.permitted_roots()
    for root in roots:
        try:
            candidate.relative_to(root)
            return candidate
        except ValueError:
            continue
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
