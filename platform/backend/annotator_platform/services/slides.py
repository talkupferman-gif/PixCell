from __future__ import annotations

import io
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from annotator_platform.config import get_settings

# Display tiles: high JPEG quality and no chroma subsampling so stained nuclei stay sharp.
TILE_JPEG_QUALITY = 92
TILE_JPEG_KWARGS = {"format": "JPEG", "quality": TILE_JPEG_QUALITY, "subsampling": 0}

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

    def read_crop(
        self,
        path: Path,
        level: int,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> Image.Image:
        """Return an RGB crop without encoding. Callers that serve HTTP encode once."""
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

        # Scanner ICC profiles can exceed Pillow's PNG metadata limit without affecting pixels.
        crop.info.pop("icc_profile", None)
        return crop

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

        crop = self.read_crop(path, level, x, y, width, height)
        buf = io.BytesIO()
        if format == "png":
            crop.save(buf, format="PNG")
        else:
            crop.save(buf, **TILE_JPEG_KWARGS)
        data = buf.getvalue()
        self._put_tile(cache_key, data)
        return data

    def overview_region(
        self, path: Path, info: SlideInfo, box: tuple[int, int, int, int],
        size: tuple[int, int],
    ) -> Image.Image:
        """Downsample only this requested rectangle, using bounded native reads."""
        from math import ceil, floor
        level = info.levels - 1
        down = info.level_downsamples[level]
        width, height = info.level_dimensions[level]
        x, y, right, bottom = box
        x, y = floor(x / down), floor(y / down)
        right, bottom = min(width, ceil(right / down)), min(height, ceil(bottom / down))
        output = Image.new("RGB", size)
        for top in range(y, bottom, 1024):
            end_y = min(top + 1024, bottom)
            oy, ey = (round((v-y)*size[1]/(bottom-y)) for v in (top, end_y))
            for left in range(x, right, 1024):
                end_x = min(left + 1024, right)
                ox, ex = (round((v-x)*size[0]/(right-x)) for v in (left, end_x))
                if ox == ex or oy == ey:
                    continue
                tile = self.read_crop(path, level, left, top, end_x-left, end_y-top)
                if tile.size != (ex-ox, ey-oy):
                    tile = tile.resize((ex-ox, ey-oy), Image.Resampling.LANCZOS)
                output.paste(tile, (ox, oy))
        return output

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
