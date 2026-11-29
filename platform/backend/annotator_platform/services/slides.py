from __future__ import annotations

import io
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from annotator_platform.config import get_settings

try:
    import openslide
    from openslide import OpenSlide
except Exception:  # pragma: no cover - optional native dep
    openslide = None
    OpenSlide = None


@dataclass
class SlideInfo:
    path: str
    width: int
    height: int
    levels: int
    level_dimensions: list[tuple[int, int]]
    level_downsamples: list[float]
    mpp_x: float | None
    mpp_y: float | None
    vendor: str | None


class _LRU:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._data: OrderedDict[str, object] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            if key not in self._data:
                return None
            self._data.move_to_end(key)
            return self._data[key]

    def put(self, key: str, value: object) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.limit:
                _, old = self._data.popitem(last=False)
                if hasattr(old, "close"):
                    old.close()


class SlideService:
    """Bounded OpenSlide / Pillow reader. Never loads full SVS into memory."""

    def __init__(self) -> None:
        settings = get_settings()
        self._handles = _LRU(settings.storage.slide_handle_limit)
        self._tile_cache: OrderedDict[str, bytes] = OrderedDict()
        self._tile_cache_bytes = 0
        self._tile_cache_limit = settings.storage.tile_cache_mb * 1024 * 1024
        self._lock = threading.Lock()
        self._overview_lock = threading.Lock()

    def info(self, path: Path) -> SlideInfo:
        handle = self._open(path)
        if isinstance(handle, dict):
            # Pillow fallback
            w, h = handle["size"]
            return SlideInfo(
                path=str(path),
                width=w,
                height=h,
                levels=1,
                level_dimensions=[(w, h)],
                level_downsamples=[1.0],
                mpp_x=None,
                mpp_y=None,
                vendor="pillow",
            )
        props = handle.properties
        mpp_x = props.get("openslide.mpp-x")
        mpp_y = props.get("openslide.mpp-y")
        return SlideInfo(
            path=str(path),
            width=handle.dimensions[0],
            height=handle.dimensions[1],
            levels=handle.level_count,
            level_dimensions=[(int(w), int(h)) for w, h in handle.level_dimensions],
            level_downsamples=[float(d) for d in handle.level_downsamples],
            mpp_x=float(mpp_x) if mpp_x else None,
            mpp_y=float(mpp_y) if mpp_y else None,
            vendor=props.get("openslide.vendor"),
        )

    def read_tile(
        self,
        path: Path,
        level: int,
        x: int,
        y: int,
        width: int,
        height: int,
        format: str = "jpeg",
    ) -> bytes:
        cache_key = f"{path}|{level}|{x}|{y}|{width}|{height}|{format}"
        cached = self._get_tile(cache_key)
        if cached is not None:
            return cached

        handle = self._open(path)
        if isinstance(handle, dict):
            img: Image.Image = handle["image"]
            # level ignored for single-level pillow images; x/y are level-0 coords
            crop = img.crop((x, y, x + width, y + height)).convert("RGB")
        else:
            downsample = handle.level_downsamples[level]
            location = (int(x * downsample), int(y * downsample))
            region = handle.read_region(location, level, (width, height))
            crop = region.convert("RGB")

        # Display tiles are encoded and decoded inside the service. Scanner ICC
        # profiles can exceed Pillow's PNG metadata limit without affecting pixels.
        crop.info.pop("icc_profile", None)
        buf = io.BytesIO()
        if format == "png":
            crop.save(buf, format="PNG")
        else:
            crop.save(buf, format="JPEG", quality=85)
        data = buf.getvalue()
        self._put_tile(cache_key, data)
        return data

    def overview_region(
        self, path: Path, info: SlideInfo, box: tuple[int, int, int, int],
        size: tuple[int, int],
    ) -> Image.Image:
        """Generate a reusable low-resolution overview using bounded source reads."""
        cache_key = f"{path}|overview"
        with self._overview_lock:
            encoded = self._get_tile(cache_key)
            if encoded is None:
                level = info.levels - 1
                width, height = info.level_dimensions[level]
                factor = min(1.0, 1024 / max(width, height))
                out_width = max(1, round(width * factor))
                out_height = max(1, round(height * factor))
                overview = Image.new("RGB", (out_width, out_height))
                for top in range(0, height, 1024):
                    bottom = min(top + 1024, height)
                    out_top = round(top * out_height / height)
                    out_bottom = round(bottom * out_height / height)
                    for left in range(0, width, 1024):
                        right = min(left + 1024, width)
                        out_left = round(left * out_width / width)
                        out_right = round(right * out_width / width)
                        if out_left == out_right or out_top == out_bottom:
                            continue
                        data = self.read_tile(path, level, left, top, right - left, bottom - top, "png")
                        with Image.open(io.BytesIO(data)) as tile:
                            reduced = tile.resize((out_right - out_left, out_bottom - out_top), Image.Resampling.LANCZOS)
                            overview.paste(reduced, (out_left, out_top))
                buffer = io.BytesIO()
                overview.save(buffer, format="PNG")
                encoded = buffer.getvalue()
                self._put_tile(cache_key, encoded)
        with Image.open(io.BytesIO(encoded)) as overview:
            x0, y0, x1, y1 = box
            bounds = (
                x0 * overview.width / info.width, y0 * overview.height / info.height,
                min(x1, info.width) * overview.width / info.width,
                min(y1, info.height) * overview.height / info.height,
            )
            return overview.transform(size, Image.Transform.EXTENT, bounds, Image.Resampling.BILINEAR)

    def thumbnail(self, path: Path, max_size: int = 256) -> bytes:
        handle = self._open(path)
        if isinstance(handle, dict):
            img = handle["image"].copy()
            img.thumbnail((max_size, max_size))
        else:
            img = handle.get_thumbnail((max_size, max_size)).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        return buf.getvalue()

    def _open(self, path: Path):
        key = str(path.resolve())
        cached = self._handles.get(key)
        if cached is not None:
            return cached
        if OpenSlide is not None:
            try:
                slide = OpenSlide(str(path))
                self._handles.put(key, slide)
                return slide
            except Exception:
                if path.suffix.lower() == ".svs":
                    raise
        # Fallback: regular image (fixtures / tests)
        if path.suffix.lower() == ".svs":
            raise RuntimeError("OpenSlide is required to read SVS safely")
        img = Image.open(path)
        img.load()
        payload = {"image": img.convert("RGB"), "size": img.size}
        self._handles.put(key, payload)
        return payload

    def _get_tile(self, key: str) -> bytes | None:
        with self._lock:
            if key not in self._tile_cache:
                return None
            self._tile_cache.move_to_end(key)
            return self._tile_cache[key]

    def _put_tile(self, key: str, data: bytes) -> None:
        with self._lock:
            if key in self._tile_cache:
                self._tile_cache_bytes -= len(self._tile_cache[key])
            self._tile_cache[key] = data
            self._tile_cache.move_to_end(key)
            self._tile_cache_bytes += len(data)
            while self._tile_cache_bytes > self._tile_cache_limit and self._tile_cache:
                _, old = self._tile_cache.popitem(last=False)
                self._tile_cache_bytes -= len(old)


_slide_service: SlideService | None = None


def get_slide_service() -> SlideService:
    global _slide_service
    if _slide_service is None:
        _slide_service = SlideService()
    return _slide_service
