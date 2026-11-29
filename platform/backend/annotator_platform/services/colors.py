from __future__ import annotations

# Stable recognizable colors for 3D cell identities across planes/ROIs.
_PALETTE = [
    "#4FC3F7",
    "#81C784",
    "#FFB74D",
    "#E57373",
    "#BA68C8",
    "#4DB6AC",
    "#FFF176",
    "#F06292",
    "#90A4AE",
    "#AED581",
]


def color_for_stable_id(stable_id: str) -> str:
    h = 0
    for ch in stable_id:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return _PALETTE[h % len(_PALETTE)]
