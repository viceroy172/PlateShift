# SPDX-License-Identifier: AGPL-3.0-or-later
"""A picture -> which stack of colour layers to print at each of its pixels.

Each pixel gets the colour database's entry nearest its colour (CIE76 in Lab);
optionally with Floyd-Steinberg dithering in Lab, which mixes neighbouring
stacks so that, seen from a little way off, they come closer to the picture.
The method is ChromaPrint3D's (Apache-2.0, (c) neroued), written afresh here."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import thumbnails
from .colour import lab_to_srgb, srgb_to_lab

Pixel = tuple[int, int, int] | None    # None: see-through, nothing printed there


class ImageError(ValueError):
    pass


@dataclass
class Picture:
    width: int
    height: int
    pixels: list[Pixel]     # row by row, the top row first


@dataclass
class RecipeMap:
    width: int
    height: int
    recipes: list[tuple[int, ...] | None]          # per pixel: channel per colour layer, top first
    labs: list[tuple[float, float, float] | None]  # the colour each prints as
    # per pixel: the channel behind it (black under the darks), None: the set's base. None
    # throughout when the set has only the one base
    bases: list[int | None] | None = None

    def preview(self) -> list[Pixel]:
        """what the print should look like, pixel by pixel"""
        return [None if lab is None else lab_to_srgb(lab) for lab in self.labs]


# --- reading pictures ---------------------------------------------------------

def load(path: Path, width: int | None = None, height: int | None = None) -> Picture:
    """a PNG, GIF or JPEG; shrunk (or grown) to width x height pixels when given, nearest pixel.
    pixels less than half opaque are holes"""
    w, h, get = _reader(path)
    if width is not None and height is None:
        height = max(1, round(h * width / w))
    return _sample(w, h, get, width or w, height or h)


def load_for_print(path: Path, width_mm: float, pixel_mm: float) -> Picture:
    """a picture in as many pixels as a print width_mm wide in pixel_mm pixels has"""
    w, h, get = _reader(path)
    return _sample(w, h, get, *size_for(w, h, width_mm, pixel_mm))


def _reader(path: Path):
    """(width, height, get(x, y) -> pixel)"""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ImageError(f"Can't read {path.name}: {exc.strerror or exc}") from None
    if data[:2] == b"\xff\xd8":       # a JPEG: a photo
        from . import jpeg
        try:
            w, h, rgb = jpeg.decode_fast(data, 1)
        except Exception as exc:  # noqa: BLE001
            raise ImageError(f"{path.name} isn't a photo PlateShift can read ({exc}); save it as a PNG") from None
        return w, h, lambda x, y: tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])
    try:
        w, h, rgba = thumbnails.decode(data)
        return w, h, _from_rgba(w, rgba)
    except Exception as first:  # noqa: BLE001  (zlib, struct...: not a png it reads)
        return _from_tk(path, first)


def _sample(w: int, h: int, get, width: int, height: int) -> Picture:
    pixels = []
    for y in range(height):
        sy = min(h - 1, int((y + 0.5) * h / height))
        for x in range(width):
            pixels.append(get(min(w - 1, int((x + 0.5) * w / width)), sy))
    return Picture(width, height, pixels)


def _from_rgba(width: int, rgba: bytes | bytearray):
    def get(x: int, y: int) -> Pixel:
        i = (y * width + x) * 4
        return None if rgba[i + 3] < 128 else (rgba[i], rgba[i + 1], rgba[i + 2])
    return get


def _from_tk(path: Path, why: Exception):
    """what PlateShift's own PNG reader can't read (GIF, interlaced PNG): Tk reads it"""
    try:
        import tkinter as tk
        existing = getattr(tk, "_default_root", None)   # the window's, when there is one
        own = tk.Tk() if existing is None else None
        root = own or existing
        if own is not None:
            own.withdraw()
        try:
            photo = tk.PhotoImage(master=root, file=str(path))
            w, h = photo.width(), photo.height()
            # read every pixel now: the picture goes with the hidden window
            rows = [[None if photo.transparency_get(x, y) else tuple(photo.get(x, y)[:3])
                     for x in range(w)] for y in range(h)]
        finally:
            if own is not None:
                own.destroy()
    except Exception:  # noqa: BLE001  (no display, or not a picture Tk knows)
        raise ImageError(f"{path.name} isn't a picture PlateShift can read ({why}); "
                         "save it as a PNG") from None
    return w, h, lambda x, y: rows[y][x]


def resize(picture: Picture, width: int, height: int) -> Picture:
    """nearest pixel"""
    w, h = picture.width, picture.height
    pixels = []
    for y in range(height):
        sy = min(h - 1, int((y + 0.5) * h / height))
        row = sy * w
        for x in range(width):
            pixels.append(picture.pixels[row + min(w - 1, int((x + 0.5) * w / width))])
    return Picture(width, height, pixels)


def size_for(width: int, height: int, width_mm: float, pixel_mm: float) -> tuple[int, int]:
    """how many pixels across and down for a print width_mm wide in pixels pixel_mm square"""
    across = round(width_mm / pixel_mm)
    down = round(width_mm * height / width / pixel_mm)
    if across < 1 or down < 1:
        raise ValueError(f"{width_mm:g} mm is too small for {pixel_mm:g} mm pixels")
    return across, down


# --- matching -----------------------------------------------------------------

PARALLEL_FROM = 20_000   # distinct colours: this many are matched on several cores


def _nearest_of(job) -> list[tuple]:
    """(recipe, lab) of the nearest stack for each colour: in a process of its own"""
    db, colours = job
    found = []
    for colour in colours:
        entry = db.nearest(srgb_to_lab(colour))
        found.append((entry.recipe, entry.lab, entry.base))
    return found


def match(picture: Picture, db, dither: bool = False, strength: float = 0.8, workers: int | None = None,
          parallel_from: int = PARALLEL_FROM) -> RecipeMap:
    """the nearest printable stack for each pixel. each distinct colour is looked up once, a
    photo's many on several cores. mixing neighbouring colours (dither) goes pixel by pixel,
    each depending on the last, so it stays on one"""
    if dither:
        return _dithered(picture, db, strength)
    found: dict[tuple[int, int, int], tuple] = {}
    distinct = list(dict.fromkeys(px for px in picture.pixels if px is not None))
    if len(distinct) >= parallel_from and workers != 1:
        from . import workers as workers_
        count = workers or workers_.cores()
        size = -(-len(distinct) // count)
        chunks = [distinct[i:i + size] for i in range(0, len(distinct), size)]
        for chunk, hits in zip(chunks, workers_.map_all(_nearest_of, [(db, c) for c in chunks], count),
                               strict=True):
            found.update(zip(chunk, hits))
    recipes: list = []
    labs: list = []
    bases: list = []
    for pixel in picture.pixels:
        if pixel is None:
            recipes.append(None)
            labs.append(None)
            bases.append(None)
            continue
        hit = found.get(pixel)
        if hit is None:
            entry = db.nearest(srgb_to_lab(pixel))
            hit = found[pixel] = (entry.recipe, entry.lab, entry.base)
        recipes.append(hit[0])
        labs.append(hit[1])
        bases.append(hit[2])
    return RecipeMap(picture.width, picture.height, recipes, labs, bases if _backed(db) else None)


def _backed(db) -> bool:
    """whether some of the set's stacks have a base of their own (black behind the darks)"""
    return any(getattr(e, "base", None) is not None for e in db.entries)


def _dithered(picture: Picture, db, strength: float) -> RecipeMap:
    """Floyd-Steinberg in Lab: each pixel's miss is shared out to the pixels right and below
    it (7/16 right, 3/16 below left, 5/16 below, 1/16 below right). the miss is measured from
    the pixel's own colour, not the adjusted one, so it can't grow from pixel to pixel.
    Adapted from ChromaPrint3D (Apache-2.0), core/src/match/dither.cpp"""
    w, h = picture.width, picture.height
    recipes: list = [None] * (w * h)
    labs: list = [None] * (w * h)
    bases: list = [None] * (w * h)
    here = [[0.0, 0.0, 0.0] for _ in range(w)]
    for y in range(h):
        below = [[0.0, 0.0, 0.0] for _ in range(w)]
        for x in range(w):
            pixel = picture.pixels[y * w + x]
            if pixel is None:
                continue
            lab = srgb_to_lab(pixel)
            e = here[x]
            entry = db.nearest((lab[0] + e[0] * strength, lab[1] + e[1] * strength, lab[2] + e[2] * strength))
            recipes[y * w + x], labs[y * w + x], bases[y * w + x] = entry.recipe, entry.lab, entry.base
            miss = [lab[i] - entry.lab[i] for i in range(3)]
            for dx, row, share in ((1, here, 7 / 16), (-1, below, 3 / 16), (0, below, 5 / 16), (1, below, 1 / 16)):
                if 0 <= x + dx < w:
                    cell = row[x + dx]
                    for i in range(3):
                        cell[i] += miss[i] * share
        here = below
    return RecipeMap(w, h, recipes, labs, bases if _backed(db) else None)
