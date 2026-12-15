"""生成 README 用的图标预览图（assets/preview.png），纯标准库实现，无需 Pillow。

用法::

    python scripts/make_preview.py
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from icon import ICON_SIZE, render_icon  # noqa: E402

STATES = [
    (100, False, False),
    (75, False, False),
    (45, False, False),
    (25, False, False),
    (15, True, False),
    (8, False, False),
    (0, False, True),
]
SCALE = 4
GAP = 16
# (背景 RGB, 是否浅色主题)
ROWS = [((0xF3, 0xF3, 0xF3), True), ((0x1E, 0x1E, 0x1E), False)]


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png(width: int, height: int, rows: "list[bytes]") -> bytes:
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw, 9))
            + _chunk(b"IEND", b""))


def main() -> int:
    tile = ICON_SIZE * SCALE
    width = GAP + len(STATES) * (tile + GAP)
    height = GAP + len(ROWS) * (tile + GAP)
    canvas = bytearray(width * height * 3)

    for row_index, (bg, light) in enumerate(ROWS):
        bg_r, bg_g, bg_b = bg
        y_offset = GAP + row_index * (tile + GAP)
        # 填充整行背景
        for y in range(y_offset, y_offset + tile):
            start = y * width * 3
            canvas[start:start + width * 3] = bytes(bg) * width
        for state_index, (percent, charging, offline) in enumerate(STATES):
            pixels = render_icon(percent, charging, offline, light=light)
            x_offset = GAP + state_index * (tile + GAP)
            for py in range(ICON_SIZE):
                for px in range(ICON_SIZE):
                    index = (py * ICON_SIZE + px) * 4
                    b, g, r, a = pixels[index:index + 4]
                    inv = 255 - a
                    color = bytes(((r * a + bg_r * inv) // 255,
                                   (g * a + bg_g * inv) // 255,
                                   (b * a + bg_b * inv) // 255))
                    block = color * SCALE
                    for sy in range(SCALE):
                        y = y_offset + py * SCALE + sy
                        start = (y * width + x_offset + px * SCALE) * 3
                        canvas[start:start + SCALE * 3] = block

    rows = [bytes(canvas[y * width * 3:(y + 1) * width * 3]) for y in range(height)]
    out_path = ROOT / "assets" / "preview.png"
    out_path.write_bytes(encode_png(width, height, rows))
    print(f"已生成 {out_path} ({width}x{height})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
