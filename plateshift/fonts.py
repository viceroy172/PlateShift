# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fonts: finding the one a design's text was made with, and the outlines of its letters.

Reads TrueType files (.ttf, .ttc) itself, so nothing has to be installed. A font that isn't
on the computer is picked by hand, or fetched by fontdownload.py after asking."""

from __future__ import annotations

import os
import struct
import sys
from functools import lru_cache
from pathlib import Path

MAX_BYTES = 100_000_000
_NAMES = (1, 4, 16)          # family, full name, typographic family
Contour = list[tuple[float, float]]


class FontError(Exception):
    """a font that can't be used, and why, in words"""


_BROKEN = (struct.error, IndexError, KeyError, ValueError, OverflowError, RecursionError)


def _tables(data: bytes, start: int = 0) -> dict[str, tuple[int, int]]:
    count = struct.unpack_from(">H", data, start + 4)[0]
    out = {}
    for i in range(count):
        tag, _, offset, length = struct.unpack_from(">4sIII", data, start + 12 + 16 * i)
        out[tag.decode("latin-1")] = (offset, length)
    return out


def _name_records(table: bytes) -> dict[int, set[str]]:
    count, strings = struct.unpack_from(">HH", table, 2)
    out: dict[int, set[str]] = {}
    for i in range(count):
        platform, _, _, name, length, offset = struct.unpack_from(">6H", table, 6 + 12 * i)
        if name in _NAMES:
            raw = table[strings + offset:strings + offset + length]
            out.setdefault(name, set()).add(raw.decode("mac-roman" if platform == 1 else "utf-16-be", "replace"))
    return out


class Font:
    """one face of a font file"""

    def __init__(self, path: Path, face: int = 0):
        self.path = Path(path)
        try:
            if self.path.stat().st_size > MAX_BYTES:
                raise FontError(f"{self.path.name} is too big to be a font.")
            self.data = self.path.read_bytes()
        except OSError as exc:
            raise FontError(f"{self.path.name}: {exc.strerror or exc}") from None
        try:
            self._read(face)
        except _BROKEN:
            raise FontError(f"{self.path.name} isn't a font PlateShift can read.") from None

    def _read(self, face: int) -> None:
        start = 0
        if self.data[:4] == b"ttcf":
            start = struct.unpack_from(">I", self.data, 12 + 4 * face)[0]
        self.tables = _tables(self.data, start)
        if "glyf" not in self.tables:
            if self.data[start:start + 4] == b"OTTO":
                raise FontError(f"{self.path.name} is an OpenType font with PostScript outlines; "
                                "pick the TrueType (.ttf) version of it.")
            raise FontError(f"{self.path.name} isn't a TrueType font (.ttf).")
        head, hhea = self.tables["head"][0], self.tables["hhea"][0]
        self.units = struct.unpack_from(">H", self.data, head + 18)[0]
        self._long = struct.unpack_from(">h", self.data, head + 50)[0] == 1
        ascent, descent, gap = struct.unpack_from(">3h", self.data, hhea + 4)
        self.line_height = ascent - descent + gap
        self._metrics = struct.unpack_from(">H", self.data, hhea + 34)[0]
        self._count = struct.unpack_from(">H", self.data, self.tables["maxp"][0] + 4)[0]
        if not self.units or not self._metrics:
            raise ValueError("no size")
        offset, length = self.tables["name"]
        records = _name_records(self.data[offset:offset + length])
        self.names = {n for names in records.values() for n in names}
        self.family = next(iter(sorted(records.get(1) or records.get(4) or {self.path.stem})))
        self._characters = self._read_cmap()

    def _read_cmap(self) -> dict[int, int]:
        base = self.tables["cmap"][0]
        found = {}
        for i in range(struct.unpack_from(">H", self.data, base + 2)[0]):
            platform, encoding, offset = struct.unpack_from(">HHI", self.data, base + 4 + 8 * i)
            found[platform, encoding] = base + offset
        for key in ((3, 10), (0, 6), (0, 4), (3, 1), (0, 3), (0, 2), (0, 1), (0, 0), (3, 0)):
            if key in found:
                table = self._subtable(found[key])
                if table:
                    if key == (3, 0):   # symbol fonts keep their letters at F000
                        table = {(c - 0xF000 if 0xF000 <= c <= 0xF0FF else c): g for c, g in table.items()}
                    return table
        raise FontError(f"{self.path.name} has no letters PlateShift can read.")

    def _subtable(self, at: int) -> dict[int, int]:
        d, out = self.data, {}
        kind = struct.unpack_from(">H", d, at)[0]
        if kind == 4:
            n = struct.unpack_from(">H", d, at + 6)[0] // 2
            ends = struct.unpack_from(f">{n}H", d, at + 14)
            starts = struct.unpack_from(f">{n}H", d, at + 16 + 2 * n)
            deltas = struct.unpack_from(f">{n}H", d, at + 16 + 4 * n)
            offsets_at = at + 16 + 6 * n
            offsets = struct.unpack_from(f">{n}H", d, offsets_at)
            for i in range(n):
                for c in range(starts[i], min(ends[i], 0xFFFE) + 1):
                    if offsets[i]:
                        g = struct.unpack_from(">H", d, offsets_at + 2 * i + offsets[i] + 2 * (c - starts[i]))[0]
                        g = (g + deltas[i]) & 0xFFFF if g else 0
                    else:
                        g = (c + deltas[i]) & 0xFFFF
                    if g:
                        out[c] = g
        elif kind == 12:
            for i in range(struct.unpack_from(">I", d, at + 12)[0]):
                first, last, glyph = struct.unpack_from(">III", d, at + 16 + 12 * i)
                for c in range(first, min(last, 0x10FFFF, first + 0xFFFF) + 1):
                    out[c] = glyph + c - first
        return out

    def missing(self, text: str) -> list[str]:
        """the characters of `text` this font hasn't got"""
        return [c for c in dict.fromkeys(text) if c != "\n" and ord(c) not in self._characters]

    def advance(self, character: str) -> int:
        glyph = min(self._characters.get(ord(character), 0), self._metrics - 1)
        return struct.unpack_from(">H", self.data, self.tables["hmtx"][0] + 4 * glyph)[0]

    def outline(self, character: str, steps: int = 6) -> list[Contour]:
        """the letter's closed outlines in font units, curves as short straight lines"""
        try:
            return [_flatten(c, steps) for c in self._glyph(self._characters.get(ord(character), 0))]
        except _BROKEN:
            raise FontError(f"{self.path.name} is damaged at the letter {character!r}.") from None

    def _glyph(self, glyph: int, depth: int = 0) -> list[list[tuple[float, float, bool]]]:
        """contours of (x, y, on the curve)"""
        if depth > 8 or not 0 <= glyph < self._count:
            raise ValueError("bad glyph")
        loca, glyf = self.tables["loca"][0], self.tables["glyf"][0]
        if self._long:
            start, end = struct.unpack_from(">II", self.data, loca + 4 * glyph)
        else:
            start, end = (2 * v for v in struct.unpack_from(">HH", self.data, loca + 2 * glyph))
        if start == end:
            return []   # a space
        at = glyf + start
        count = struct.unpack_from(">h", self.data, at)[0]
        at += 10
        return self._simple(at, count) if count >= 0 else self._compound(at, depth)

    def _simple(self, at: int, count: int):
        d = self.data
        ends = struct.unpack_from(f">{count}H", d, at)
        at += 2 * count
        at += 2 + struct.unpack_from(">H", d, at)[0]   # past the hinting
        points = ends[-1] + 1 if ends else 0
        flags: list[int] = []
        while len(flags) < points:
            flag = d[at]
            at += 1
            flags.append(flag)
            if flag & 8:
                flags += [flag] * d[at]
                at += 1
        axes = []
        for short, same in ((2, 16), (4, 32)):
            value, values = 0, []
            for flag in flags[:points]:
                if flag & short:
                    value += d[at] if flag & same else -d[at]
                    at += 1
                elif not flag & same:
                    value += struct.unpack_from(">h", d, at)[0]
                    at += 2
                values.append(value)
            axes.append(values)
        out, first = [], 0
        for end in ends:
            out.append([(axes[0][i], axes[1][i], bool(flags[i] & 1)) for i in range(first, end + 1)])
            first = end + 1
        return out

    def _compound(self, at: int, depth: int):
        d, out = self.data, []
        while True:
            flags, glyph = struct.unpack_from(">HH", d, at)
            at += 4
            dx, dy = struct.unpack_from(">hh" if flags & 1 else ">bb", d, at)
            at += 4 if flags & 1 else 2
            if not flags & 2:
                raise ValueError("parts placed by point numbers")
            a, b, c, e = 1.0, 0.0, 0.0, 1.0
            if flags & 8:
                a = e = struct.unpack_from(">h", d, at)[0] / 16384
                at += 2
            elif flags & 0x40:
                a, e = (v / 16384 for v in struct.unpack_from(">hh", d, at))
                at += 4
            elif flags & 0x80:
                a, b, c, e = (v / 16384 for v in struct.unpack_from(">4h", d, at))
                at += 8
            for contour in self._glyph(glyph, depth + 1):
                moved = [(x * a + y * c + dx, x * b + y * e + dy, on) for x, y, on in contour]
                out.append(moved[::-1] if a * e - b * c < 0 else moved)   # mirrored: still the right way round
            if not flags & 0x20:
                return out


def _flatten(points: list[tuple[float, float, bool]], steps: int) -> Contour:
    full: list[tuple[float, float, bool]] = []
    for i, p in enumerate(points):   # two curve handles in a row have a point half way between
        before = points[i - 1]
        if not p[2] and not before[2]:
            full.append(((p[0] + before[0]) / 2, (p[1] + before[1]) / 2, True))
        full.append(p)
    first = next((i for i, p in enumerate(full) if p[2]), None)
    if first is None:
        return []
    full = full[first:] + full[:first + 1]
    out: Contour = [full[0][:2]]
    i = 1
    while i < len(full):
        x, y, on = full[i]
        if on:
            out.append((x, y))
            i += 1
            continue
        (x0, y0), (x1, y1) = out[-1], full[i + 1][:2]
        for n in range(1, steps + 1):
            t = n / steps
            out.append(((1 - t) ** 2 * x0 + 2 * t * (1 - t) * x + t * t * x1,
                        (1 - t) ** 2 * y0 + 2 * t * (1 - t) * y + t * t * y1))
        i += 2
    return out[:-1]   # closed: the last is the first again


# --- the fonts on this computer ---------------------------------------------------

def own_folder() -> Path:
    """where downloaded fonts are kept, beside PlateShift's settings"""
    if os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "PlateShift" / "fonts"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "plateshift" / "fonts"


def keep(name: str, files: list[bytes]) -> list[Path]:
    """downloaded font files, saved where installed() finds them"""
    folder = own_folder()
    folder.mkdir(parents=True, exist_ok=True)
    plain = "".join(c for c in name if c.isalnum()) or "font"
    paths = []
    for i, data in enumerate(files, start=1):
        path = folder / f"{plain}-{i}.ttf"
        path.write_bytes(data)
        paths.append(path)
    _installed.cache_clear()
    return paths


def folders() -> list[Path]:
    return [*_system_folders(), own_folder()]


def _system_folders() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        return [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", home)) / "Microsoft" / "Windows" / "Fonts"]
    if sys.platform == "darwin":
        return [home / "Library" / "Fonts", Path("/Library/Fonts"), Path("/System/Library/Fonts")]
    return [home / ".fonts", home / ".local" / "share" / "fonts", Path("/usr/local/share/fonts"),
            Path("/usr/share/fonts")]


def _plain(name: str) -> str:
    return " ".join(name.split()).casefold()


def _faces(path: Path) -> list[tuple[int, set[str]]]:
    """(face number, its names) without reading the whole file"""
    out = []
    with open(path, "rb") as f:
        top = f.read(12)
        starts = [0]
        if top[:4] == b"ttcf":
            count = min(struct.unpack(">I", top[8:12])[0], 64)
            starts = list(struct.unpack(f">{count}I", f.read(4 * count)))
        for face, start in enumerate(starts):
            f.seek(start + 4)
            count = struct.unpack(">H", f.read(2))[0]
            f.seek(start)
            tables = _tables(b"\0" * start + f.read(12 + 16 * count), start) if start < 1 << 20 else {}
            if "name" not in tables or "glyf" not in tables:
                continue
            offset, length = tables["name"]
            f.seek(offset)
            names = _name_records(f.read(length))
            out.append((face, {_plain(n) for group in names.values() for n in group}))
    return out


@lru_cache(maxsize=4)
def _installed(where: tuple[Path, ...]) -> dict[str, list[tuple[Path, int]]]:
    found: dict[str, list[tuple[Path, int]]] = {}
    for folder in where:
        for path in sorted(folder.rglob("*")) if folder.is_dir() else ():
            if path.suffix.lower() not in (".ttf", ".ttc"):
                continue
            try:
                for face, names in _faces(path):
                    for name in names:
                        found.setdefault(name, []).append((path, face))
            except (OSError, *_BROKEN):
                continue
    return found


def installed(name: str, where: list[Path] | None = None) -> list[Font]:
    """every face on this computer called `name`: regular, bold and so on"""
    out = []
    for path, face in _installed(tuple(folders() if where is None else where)).get(_plain(name), []):
        try:
            out.append(Font(path, face))
        except FontError:
            continue
    return out


def faces(path: Path) -> list[Font]:
    """the faces in a font file picked by hand. FontError if there are none"""
    path = Path(path)
    try:
        numbers = [face for face, _ in _faces(path)]
    except (OSError, *_BROKEN):
        numbers = []
    return [Font(path, n) for n in numbers] or [Font(path)]   # the last one says what's wrong
