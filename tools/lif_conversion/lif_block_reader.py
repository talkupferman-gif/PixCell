"""Minimal, dependency-free reader for Leica LIF memory blocks (independent of readlif).

Used to cross-check readlif output byte for byte. Read-only; reads only the requested bytes.

LIF layout (LAS X, version 1 or 2):
  [0x70 int32][chunk size int32][0x2A][n_chars int32][XML header, UTF-16-LE]
  then repeated memory blocks:
  [0x70 int32][chunk size int32][0x2A][memory size 4 or 8 bytes][0x2A][n_chars int32][name UTF-16-LE][data...]
"""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Block:
    name: str
    offset: int
    size: int


class MinimalLif:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.size = self.path.stat().st_size
        with self.path.open("rb") as f:
            test, = struct.unpack("<i", f.read(4))
            if test != 0x70:
                raise ValueError("Not a LIF file (bad test value)")
            f.read(4)
            if f.read(1) != b"\x2a":
                raise ValueError("Bad LIF header")
            n_chars, = struct.unpack("<I", f.read(4))
            self.xml = f.read(n_chars * 2).decode("utf-16-le")
            self.root = ET.fromstring(self.xml)
            self.version = int(self.root.attrib.get("Version", "1"))
            self.blocks: dict[str, Block] = {}
            mem_bytes = 8 if self.version >= 2 else 4
            while True:
                head = f.read(4)
                if len(head) < 4:
                    break
                if struct.unpack("<i", head)[0] != 0x70:
                    raise ValueError(f"Bad memory block marker at {f.tell() - 4}")
                f.read(4)
                if f.read(1) != b"\x2a":
                    raise ValueError("Bad memory block header")
                mem_size, = struct.unpack("<Q" if mem_bytes == 8 else "<I", f.read(mem_bytes))
                if f.read(1) != b"\x2a":
                    raise ValueError("Bad memory block header (2)")
                n, = struct.unpack("<I", f.read(4))
                name = f.read(n * 2).decode("utf-16-le")
                self.blocks[name] = Block(name, f.tell(), mem_size)
                f.seek(mem_size, 1)

    def image_elements(self):
        return [e for e in self.root.iter("Element") if e.find("./Data/Image/ImageDescription") is not None]

    def element_layout(self, index: int) -> dict:
        el = self.image_elements()[index]
        desc = el.find("./Data/Image/ImageDescription")
        dims = {d.attrib["DimID"]: d for d in desc.findall("./Dimensions/DimensionDescription")}
        chans = desc.findall("./Channels/ChannelDescription")
        mem = el.find("./Memory")
        return {
            "name": el.attrib.get("Name"),
            "block": mem.attrib["MemoryBlockID"],
            "nx": int(dims["1"].attrib["NumberOfElements"]),
            "ny": int(dims["2"].attrib["NumberOfElements"]),
            "ny_bytes_inc": int(dims["2"].attrib["BytesInc"]),
            "z_bytes_inc": int(dims["3"].attrib["BytesInc"]) if "3" in dims else 0,
            "channel_bytes_inc": [int(c.attrib["BytesInc"]) for c in chans],
            "channel_bits": [int(c.attrib["Resolution"]) for c in chans],
            "channel_lut": [c.attrib.get("LUTName", "") for c in chans],
        }

    def read_plane(self, index: int, z: int, channel: int) -> np.ndarray:
        lay = self.element_layout(index)
        blk = self.blocks[lay["block"]]
        bits = lay["channel_bits"][channel]
        if bits != 8:
            raise NotImplementedError("minimal reader verifies 8-bit data only")
        offset = blk.offset + z * lay["z_bytes_inc"] + lay["channel_bytes_inc"][channel]
        count = lay["nx"] * lay["ny"]
        if lay["ny_bytes_inc"] != lay["nx"]:
            raise NotImplementedError("row padding not supported")
        if offset + count > blk.offset + blk.size:
            raise ValueError("plane outside memory block")
        return np.fromfile(self.path, dtype=np.uint8, count=count, offset=offset).reshape(lay["ny"], lay["nx"])
