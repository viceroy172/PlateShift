"""a small TrueType font for the tests: block letters, one curved, two that overlap"""
from __future__ import annotations

import struct
from pathlib import Path

ON = True


def box(x0, y0, x1, y1, hole=False):
    points = [(x0, y0, ON), (x0, y1, ON), (x1, y1, ON), (x1, y0, ON)]   # clockwise: solid in TrueType
    return points[::-1] if hole else points


# letter -> (advance, contours of (x, y, on the curve))
LETTERS = {
    " ": (300, []),
    "I": (300, [box(50, 0, 250, 700)]),
    "O": (800, [box(50, 0, 750, 700), box(250, 200, 550, 500, hole=True)]),
    "L": (600, [[(50, 0, ON), (50, 700, ON), (250, 700, ON), (250, 200, ON), (550, 200, ON), (550, 0, ON)]]),
    "T": (700, [box(50, 500, 650, 700), box(250, 0, 450, 600)]),     # two boxes that overlap
    "J": (400, [box(-150, 100, 350, 300), box(200, 0, 350, 700)]),   # reaches back over the letter before
    "o": (600, [[(300, 0, ON), (0, 0, False), (0, 300, ON), (0, 600, False), (300, 600, ON),
                 (600, 600, False), (600, 300, ON), (600, 0, False)]]),
}


def _glyph(contours) -> bytes:
    if not contours:
        return b""
    points = [p for c in contours for p in c]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    ends, n = [], -1
    for c in contours:
        n += len(c)
        ends.append(n)
    out = struct.pack(">5h", len(contours), min(xs), min(ys), max(xs), max(ys))
    out += struct.pack(f">{len(ends)}H", *ends) + struct.pack(">H", 0)
    out += bytes(1 if p[2] else 0 for p in points)
    for values in (xs, ys):
        before = 0
        for v in values:
            out += struct.pack(">h", v - before)
            before = v
    return out + b"\0" * (-len(out) % 4)


def make_font(path: Path, name: str = "Test Block", letters: dict | None = None, wide: float = 1) -> Path:
    letters = letters or LETTERS
    glyphs, metrics, loca = b"", struct.pack(">Hh", 500, 0), [0, 0]
    codes = sorted(letters, key=ord)
    for c in codes:
        advance, contours = letters[c]
        glyphs += _glyph([[(round(x * wide), y, on) for x, y, on in k] for k in contours])
        loca.append(len(glyphs))
        metrics += struct.pack(">Hh", round(advance * wide), 0)
    count = len(codes) + 1
    ends = [ord(c) for c in codes] + [0xFFFF]
    deltas = [(i + 1 - ord(c)) & 0xFFFF for i, c in enumerate(codes)] + [1]
    n = len(ends)
    cmap4 = (struct.pack(">7H", 4, 16 + 8 * n, 0, 2 * n, 0, 0, 0) + struct.pack(f">{n}H", *ends) + b"\0\0"
             + struct.pack(f">{n}H", *ends) + struct.pack(f">{n}H", *deltas) + b"\0\0" * n)
    text = name.encode("utf-16-be")
    tables = {
        b"cmap": struct.pack(">HHHHI", 0, 1, 3, 1, 12) + cmap4,
        b"glyf": glyphs,
        b"head": struct.pack(">4I2H", 0x10000, 0, 0, 0x5F0F3CF5, 0, 1000) + b"\0" * 30 + struct.pack(">2h", 1, 0),
        b"hhea": struct.pack(">I3h", 0x10000, 900, -300, 0) + b"\0" * 24 + struct.pack(">H", count),
        b"hmtx": metrics,
        b"loca": struct.pack(f">{len(loca)}I", *loca),
        b"maxp": struct.pack(">IH", 0x10000, count) + b"\0" * 26,
        b"name": struct.pack(">3H", 0, 1, 18) + struct.pack(">6H", 3, 1, 0x409, 1, len(text), 0) + text,
    }
    out = struct.pack(">I4H", 0x10000, len(tables), 0, 0, 0)
    at, body = 12 + 16 * len(tables), b""
    for tag, data in tables.items():
        out += struct.pack(">4s3I", tag, 0, at + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    Path(path).write_bytes(out + body)
    return Path(path)
