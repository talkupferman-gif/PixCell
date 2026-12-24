from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings


ROOT = Path(__file__).resolve().parents[2]
INSECURE_DEFAULT = "change-me"


class AppCfg(BaseModel):
    name: str = "AstroSeg Annotator"
    secret_key: str = INSECURE_DEFAULT
    public_base_url: str = "http://127.0.0.1:8080"
    frontend_dist: Path | None = None
    allowed_clients: list[str] = Field(default_factory=list)
    cors_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:5173"])


class DatabaseCfg(BaseModel):
    url: str = f"sqlite:///{ROOT / 'var' / 'annotator.db'}"
    # WAL needs shared memory and is unsafe on network filesystems such as /ems.
    sqlite_wal: bool = False
    sqlite_busy_timeout_ms: int = 15000


class StorageCfg(BaseModel):
    six_folder_layout: bool = False
    root: str = str(ROOT / "var" / "storage")
    tile_cache_mb: int = 512
    slide_handle_limit: int = 8


class SourceCfg(BaseModel):
    permitted_roots: list[str] = Field(
        default_factory=lambda: [str(ROOT / "data" / "fixtures")]
    )
    # Read-only LIF import locations. These are not project source folders and
    # are not listed by the SVS file browser.
    import_roots: list[str] = Field(default_factory=list)
    # Optional interpreter that has readlif when the app venv does not.
    lif_python: str = ""


class AuthCfg(BaseModel):
    self_service_project_id: str | None = None
    session_hours: int = 168
    bootstrap_admin_user: str = "admin"
    bootstrap_admin_password: str = INSECURE_DEFAULT
    # Usernames that administer every project; the bootstrap admin always does.
    site_admins: list[str] = Field(default_factory=list)


class SchedulerCfg(BaseModel):
    adapter: str = "local"
    submit_job_path: str = (
        "/ems/elsc-labs/habib-n/Shared/lab-tools/cluster/submit_job.py"
    )
    default_partition: str = "gpu.q"
    default_gres: str = "gpu:1"
    cpu_partition: str = "elscn.q"
    cpu_time: str = "00:30:00"
    gpu_time: str = "04:00:00"
    python_env: str = ""
    astroseg_path: str = "/ems/elsc-labs/habib-n/tal.kupferman/AstroSeg"


class AstroSegCfg(BaseModel):
    detector_runtime_root: Path | None = None
    detector_model_root: Path | None = None
    package_path: str = str(ROOT.parent / "AstroSeg")


class Settings(BaseSettings):
    app: AppCfg = Field(default_factory=AppCfg)
    database: DatabaseCfg = Field(default_factory=DatabaseCfg)
    storage: StorageCfg = Field(default_factory=StorageCfg)
    source: SourceCfg = Field(default_factory=SourceCfg)
    auth: AuthCfg = Field(default_factory=AuthCfg)
    scheduler: SchedulerCfg = Field(default_factory=SchedulerCfg)
    astroseg: AstroSegCfg = Field(default_factory=AstroSegCfg)

    @property
    def storage_root(self) -> Path:
        return Path(self.storage.root).resolve()

    def storage_path(self, name: str) -> Path:
        if not self.storage.six_folder_layout:
            return self.storage_root / name
        locations = {
            "masks": "working/masks", "cell_sets": "working/projects",
            "cell-history": "working/history", "jobs": "artifacts/jobs",
            "detector-index": "artifacts/detector-index", "tiles": "artifacts/cache/tiles",
            "snapshots": "longterm/freezes", "cascade_datasets": "longterm/freezes/cascade",
            "simple_datasets": "artifacts/simple_datasets", "cascade_inputs": "artifacts/cascade_inputs",
            "dataset_requests": "artifacts/dataset_requests", "locks": "runtime/locks",
            "ssh-login": "runtime/ssh-login",
            "part1_runs": "artifacts/part1_runs",
        }
        return self.storage_root / locations[name]

    def is_scientific_path(self, path: Path) -> bool:
        roots = [self.storage_root / part for part in ("working", "artifacts", "longterm")] if self.storage.six_folder_layout else [self.storage_root]
        return any(path.is_relative_to(root) for root in roots)

    def permitted_roots(self) -> list[Path]:
        return [Path(p).resolve() for p in self.source.permitted_roots]

    def import_roots(self) -> list[Path]:
        return [Path(p).resolve() for p in self.source.import_roots]


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config must be a mapping: {path}")
    return data


_settings_override: Settings | None = None


def set_settings_override(settings: Settings | None) -> None:
    """Test/helper hook so importers of get_settings see the override."""
    global _settings_override
    _settings_override = settings
    get_settings.cache_clear()


@lru_cache
def get_settings() -> Settings:
    if _settings_override is not None:
        return _settings_override
    import os

    explicit = os.environ.get("ANNOTATOR_CONFIG")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(path)
        settings = Settings(**_load_yaml(path))
        release_value = os.environ.get("PIXCELL_RELEASE_ROOT")
        if release_value:
            release = Path(release_value)
            settings.app.frontend_dist = release / "platform/frontend/dist"
            settings.scheduler.python_env = str(release / "venv/bin/python")
            settings.astroseg.package_path = str(release / "astroseg")
        return settings
    for candidate in (
        Path(ROOT / "configs" / "config.yaml"),
        Path(ROOT / "config.yaml"),
        Path.cwd() / "configs" / "config.yaml",
    ):
        raw = _load_yaml(candidate)
        if raw:
            return Settings(**raw)
    return Settings()
