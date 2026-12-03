"""Write tiny but spec-valid Leica LIF (v2) files for tests. Layout per element: [z][channel][y][x], 8-bit."""
from __future__ import annotations

import struct
from pathlib import Path
from xml.sax.saxutils import quoteattr

import numpy as np


def _chunk(xml_or_name: str) -> bytes:
    return xml_or_name.encode("utf-16-le")


def write_synthetic_lif(path: Path, elements: list[dict], version: int = 2) -> Path:
    """elements: dicts with name, luts, px_um, z_step_um (signed), z0_um, data uint8 [z][c][y][x]."""
    bodies = []
    xml_elems = []
    for i, el in enumerate(elements):
        data = np.ascontiguousarray(el["data"], dtype=np.uint8)
        nz, nc, ny, nx = data.shape
        assert nc == len(el["luts"])
        px = el.get("px_um", 0.5)
        zs = el.get("z_step_um", 1.0)
        z0 = el.get("z0_um", 0.0)
        ch = "".join(
            f'<ChannelDescription DataType="0" ChannelTag="0" Resolution="8" NameOfMeasuredQuantity="" '
            f'Min="0.0" Max="255.0" Unit="" LUTName={quoteattr(l)} IsLUTInverted="0" '
            f'BytesInc="{k * nx * ny}" BitInc="0"/>'
            for k, l in enumerate(el["luts"])
        )
        dims = (
            f'<DimensionDescription DimID="1" NumberOfElements="{nx}" Origin="0.0" '
            f'Length="{(nx - 1) * px * 1e-6:.12e}" Unit="m" BitInc="0" BytesInc="1"/>'
            f'<DimensionDescription DimID="2" NumberOfElements="{ny}" Origin="0.0" '
            f'Length="{(ny - 1) * px * 1e-6:.12e}" Unit="m" BitInc="0" BytesInc="{nx}"/>'
            f'<DimensionDescription DimID="3" NumberOfElements="{nz}" Origin="{z0 * 1e-6:.12e}" '
            f'Length="{(nz - 1) * zs * 1e-6:.12e}" Unit="m" BitInc="0" BytesInc="{nx * ny * nc}"/>'
        )
        xml_elems.append(
            f'<Element Name={quoteattr(el["name"])}><Data><Image><ImageDescription>'
            f"<Channels>{ch}</Channels><Dimensions>{dims}</Dimensions></ImageDescription>"
            f'<Attachment Name="HardwareSetting"><ATLConfocalSettingDefinition Magnification="20" '
            f'ObjectiveName="synthetic"/></Attachment></Image></Data>'
            f'<Memory Size="{data.nbytes}" MemoryBlockID="MemBlock_{i}"/><Children/></Element>'
        )
        bodies.append((f"MemBlock_{i}", data.tobytes()))
    xml = (
        f'<LMSDataContainerHeader Version="{version}"><Element Name="synthetic.lif"><Data/>'
        f'<Memory Size="0" MemoryBlockID=""/><Children>{"".join(xml_elems)}</Children></Element>'
        f"</LMSDataContainerHeader>"
    )
    xb = _chunk(xml)
    out = bytearray()
    out += struct.pack("<i", 0x70) + struct.pack("<I", 1 + 4 + len(xb)) + b"\x2a" + struct.pack("<I", len(xml)) + xb
    mem_fmt = "<Q" if version >= 2 else "<I"
    for name, payload in bodies:
        nb = _chunk(name)
        out += struct.pack("<i", 0x70) + struct.pack("<I", 1 + struct.calcsize(mem_fmt) + 1 + 4 + len(nb))
        out += b"\x2a" + struct.pack(mem_fmt, len(payload)) + b"\x2a" + struct.pack("<I", len(name)) + nb + payload
    Path(path).write_bytes(bytes(out))
    return Path(path)


def planes_pattern(nz: int, nc: int, ny: int, nx: int, seed: int = 1) -> np.ndarray:
    """Per (z, channel) distinct, spatially varying data so any mix-up is detectable."""
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 256, (nz, nc, ny, nx), dtype=np.uint8)
    for z in range(nz):
        for c in range(nc):
            base[z, c] = np.clip(base[z, c] // 4 + 10 * c + 20 * z, 0, 255)
    return base
