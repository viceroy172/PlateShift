# SPDX-License-Identifier: AGPL-3.0-or-later
"""Calibrating colour prints for the filaments you have.

A colour database says what colour each stack of thin layers prints as. The bundled
ones were measured with one brand's filaments; this makes your own:

1. make_card / build_card: a card of every stack your filaments can make (4 colours,
   5 layers: 1,024 swatches) on a white base, with a wide white border, a dark mark
   in each corner and a second mark beside the top left one, so its way up is known.
2. read_photo: a phone photo of the printed card, and where its four corner marks
   are in the picture. The picture is straightened (a perspective transform from the
   marks), the white border is sampled all the way round to take out the light's
   colour and any unevenness, and the middle of each swatch is measured.
3. save_colordb: the colours, as a database colour prints can use.

The card's layout and the reading follow ChromaPrint3D's calibration (Apache-2.0,
(c) neroued); the code is PlateShift's own."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import colordb, colourprint
from .colordb import DEFAULT_HEX, Channel, ColorDB, Entry
from .colour import delta_e76, lab_to_srgb, srgb_to_lab
from .colourmatch import RecipeMap

# the card sits this far from the bed's right edge, leaving the left for the prime tower
BED_EDGE = 10.0

# the white filament is taken as this colour: the photo's white border is made to show it
# (white PLA measures about L* 94-96 and close to neutral)
WHITE_LAB = (95.0, 0.0, 0.0)


class CalibrationError(ValueError):
    pass


def recipes(channels: int, layers: int) -> list[tuple[int, ...]]:
    """every stack of `layers` layers from `channels` filaments, top layer first; the
    last layer (the bottom one) changes fastest"""
    found = []
    for index in range(channels ** layers):
        recipe = [0] * layers
        for k in range(layers):
            recipe[layers - 1 - k] = (index // channels ** k) % channels
        found.append(tuple(recipe))
    return found


@dataclass
class Layout:
    """sizes in the card's pixels, each pixel_mm square (a line width)"""
    pixel_mm: float = 0.42
    tile: int = 8         # a swatch: 3.4 mm, still 60 or so pixels across in a phone photo
    gap: int = 2          # white between swatches
    border: int = 20      # the white border, the photo's colour reference
    marker: int = 10      # the dark corner marks


@dataclass
class Card:
    channels: list[Channel]          # in toolhead order
    layers: int = 5
    base_layers: int = 10
    layer_height: float = 0.08
    base_channel: int = 0
    layout: Layout = field(default_factory=Layout)
    material: str = "PLA"
    # black behind every swatch, printed first in another filament's toolhead (backing_on),
    # which a pause swaps back before the colour layers. None: the white base as usual
    backing: Channel | None = None
    backing_on: int | None = None

    def __post_init__(self):
        self.recipes = recipes(len(self.channels), self.layers)
        self.cols = math.ceil(math.sqrt(len(self.recipes)))
        self.rows = math.ceil(len(self.recipes) / self.cols)

    @property
    def dark_channel(self) -> int:
        """the darkest filament: the marks are printed in it"""
        return min(range(len(self.channels)), key=lambda i: srgb_to_lab(_rgb(self.channels[i].hex))[0])

    @property
    def size_px(self) -> tuple[int, int]:
        lay = self.layout
        return (2 * lay.border + self.cols * lay.tile + (self.cols - 1) * lay.gap,
                2 * lay.border + self.rows * lay.tile + (self.rows - 1) * lay.gap)

    @property
    def size_mm(self) -> tuple[float, float]:
        w, h = self.size_px
        return w * self.layout.pixel_mm, h * self.layout.pixel_mm

    def tile_box(self, index: int) -> tuple[float, float, float, float]:
        """(left, top, right, bottom) of a swatch, in card pixels"""
        lay = self.layout
        row, col = divmod(index, self.cols)
        x0 = lay.border + col * (lay.tile + lay.gap)
        y0 = lay.border + row * (lay.tile + lay.gap)
        return x0, y0, x0 + lay.tile, y0 + lay.tile

    def marker_centres(self) -> list[tuple[float, float]]:
        """top left, top right, bottom right, bottom left: the order the corners are clicked"""
        w, h = self.size_px
        b = self.layout.border / 2
        return [(b, b), (w - b, b), (w - b, h - b), (b, h - b)]

    def notch_centre(self) -> tuple[float, float]:
        """the second mark, beside the top left one: which way up the card is"""
        b = self.layout.border / 2
        return b + 2 * self.layout.marker, b

    def in_marker(self, u: float, v: float) -> bool:
        half = self.layout.marker / 2
        return any(abs(u - x) < half and abs(v - y) < half
                   for x, y in [*self.marker_centres(), self.notch_centre()])

    @property
    def palette(self) -> list[Channel]:
        """the filaments in the card's file: the loaded ones, then the backing"""
        return [*self.channels, self.backing] if self.backing else list(self.channels)

    @property
    def shares(self) -> dict[int, int]:
        return {len(self.channels): self.backing_on} if self.backing and self.backing_on is not None else {}

    def recipe_map(self) -> RecipeMap:
        """the card as a picture of stacks: white everywhere, swatches and marks on it"""
        w, h = self.size_px
        white = tuple([self.base_channel] * self.layers)
        dark = tuple([self.dark_channel] * self.layers)
        cells: list = [white] * (w * h)
        bases: list = [None] * (w * h)
        behind = len(self.channels) if self.backing else None
        for i, recipe in enumerate(self.recipes):
            x0, y0, x1, y1 = (int(n) for n in self.tile_box(i))
            for y in range(y0, y1):
                cells[y * w + x0:y * w + x1] = [recipe] * (x1 - x0)
                bases[y * w + x0:y * w + x1] = [behind] * (x1 - x0)
        half = self.layout.marker // 2
        for cx, cy in [*self.marker_centres(), self.notch_centre()]:
            for y in range(int(cy) - half, int(cy) + half):
                for x in range(int(cx) - half, int(cx) + half):
                    cells[y * w + x] = dark
        return RecipeMap(w, h, cells, [(50.0, 0.0, 0.0)] * (w * h), bases if self.backing else None)

    def to_json(self) -> dict:
        lay = self.layout
        return {"kind": "plateshift colour calibration card", "version": 1, "material": self.material,
                "channels": [{"color": c.colour, "material": c.material, "hex_color": c.hex} for c in self.channels],
                "layers": self.layers, "base_layers": self.base_layers, "layer_height_mm": self.layer_height,
                "base_channel_idx": self.base_channel,
                "layout": {"pixel_mm": lay.pixel_mm, "tile": lay.tile, "gap": lay.gap, "border": lay.border,
                           "marker": lay.marker},
                **({"backing": {"color": self.backing.colour, "material": self.backing.material,
                                "hex_color": self.backing.hex, "on_channel_idx": self.backing_on}}
                   if self.backing else {})}

    @classmethod
    def from_json(cls, data: dict) -> Card:
        try:
            channels = [Channel(str(c["color"]), str(c.get("material", "")), str(c["hex_color"]))
                        for c in data["channels"]]
            back = data.get("backing")
            backing = Channel(str(back["color"]), str(back.get("material", "")), str(back["hex_color"])) if back else None
            on = int(back["on_channel_idx"]) if back else None
            if on is not None and not 0 <= on < len(channels):
                raise ValueError("the backing's toolhead is outside the card's filaments")
            return cls(channels, int(data["layers"]), int(data["base_layers"]), float(data["layer_height_mm"]),
                       int(data["base_channel_idx"]), Layout(**data["layout"]), str(data.get("material", "PLA")),
                       backing, on)
        except (KeyError, TypeError, ValueError) as exc:
            raise CalibrationError(f"not a calibration card's description ({exc})") from None


def _rgb(colour: str) -> tuple[int, int, int]:
    text = colour.lstrip("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


COLOUR_NAMES = ["White", "Red", "Yellow", "Blue", "Cyan", "Magenta", "Black", "Green", "Orange", "Grey"]
_HEX = re.compile(r"#[0-9A-Fa-f]{6}")


def colour_name(colour: str) -> str:
    """the plain colour name nearest a filament's colour (#RRGGBB)"""
    lab = srgb_to_lab(_rgb(colour))
    return min(COLOUR_NAMES, key=lambda n: delta_e76(lab, srgb_to_lab(_rgb(DEFAULT_HEX[n.lower()]))))


def make_card(loaded: list[str], material: str = "PLA", layers: int = 5,
              colours: list[str | None] | None = None, backing: str | None = None,
              backing_on: str | None = None) -> Card:
    """a card for the filaments loaded, toolhead 1 first: each a name ("white", "red", ...) or the
    colour a printer reports (#RRGGBB). colours: the reported colour per toolhead, where known.
    The card's file then holds the printer's own colours, so sending maps it exactly"""
    names, hexes = [], []
    given = [n.strip() for n in loaded if n.strip()]
    for i, entry in enumerate(given):
        reported = colours[i] if colours and i < len(colours) else None
        if entry.startswith("#"):
            reported, entry = entry, ""
        if reported is not None and not _HEX.fullmatch(reported):
            raise CalibrationError(f"{reported} isn't a colour: write it as #RRGGBB.")
        name = entry.title() or colour_name(reported or "#808080")
        names.append(name)
        hexes.append(reported.upper() if reported else DEFAULT_HEX.get(name.lower(), "#808080"))
    if "white" not in [n.lower() for n in names]:
        raise CalibrationError("One of the filaments must be white: the card's base and border are printed in it, "
                               "and the photo is measured against it.")
    channels = [Channel(n, material, h) for n, h in zip(names, hexes, strict=True)]
    base = [n.lower() for n in names].index("white")
    back, on = None, None
    if backing:
        lowered = [n.lower() for n in names]
        if not backing_on or backing_on.strip().lower() not in lowered or backing_on.strip().lower() == "white":
            raise CalibrationError(f"Say which toolhead holds the {backing.lower()} for the bottom layers: one of "
                                   f"{', '.join(n for n in names if n.lower() != 'white')}. White can't, "
                                   "the card's border needs it.")
        on = lowered.index(backing_on.strip().lower())
        hex_ = backing.upper() if _HEX.fullmatch(backing.strip()) else DEFAULT_HEX.get(backing.strip().lower(),
                                                                                         "#000000")
        name = colour_name(hex_) if backing.startswith("#") else backing.strip().title()
        back = Channel(name, material, hex_)
    return Card(channels, layers=layers, base_channel=base, material=material, backing=back, backing_on=on)


def _card_db(card: Card) -> ColorDB:
    return ColorDB(f"Calibration card ({', '.join(c.colour for c in card.palette)})", card.palette,
                   [Entry(WHITE_LAB, tuple([card.base_channel] * card.layers))], card.layers, card.base_layers,
                   card.base_channel, card.layer_height, card.layout.pixel_mm, shares=card.shares)


def build_card(card: Card, path: Path) -> Path:
    """the card as a project to convert and print, with its description beside it"""
    db = _card_db(card)
    width = card.size_mm[0]
    path = colourprint.build(card.recipe_map(), db, Path(path), pixel=card.layout.pixel_mm, name="Calibration card",
                             centre=(colourprint.BED - BED_EDGE - width / 2, colourprint.BED / 2))
    Path(str(path) + ".card.json").write_text(json.dumps(card.to_json(), indent=1), encoding="utf-8")
    return path


def make_card_file(card: Card, target, lib, output: Path, tester=None, events=None, keep=None) -> list:
    """the card converted for the printer at `output`, its description beside it; the pipeline's
    results (test sliced when a tester is given)"""
    import tempfile

    from . import pipeline
    from .convert import ConvertOptions
    output = Path(output)
    with tempfile.TemporaryDirectory(prefix="plateshift-card-") as tmp:
        source = build_card(card, Path(tmp) / output.name)
        db = _card_db(card)
        merge = colourprint.merge_for(db, colourprint.default_heads(db))
        options = ConvertOptions(merge=merge, pause_swaps=True) if merge else ConvertOptions()
        job = pipeline.Job(target, lib, options, outputs={source: output}, overwrite=True, tester=tester,
                           keep=keep)
        results = pipeline.run_file(source, job, events)
    if all(r.converted for r in results):
        Path(str(output) + ".card.json").write_text(json.dumps(card.to_json(), indent=1), encoding="utf-8")
    return results


# --- straightening the photo ----------------------------------------------------

def _solve(matrix: list[list[float]], values: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting"""
    n = len(values)
    a = [row[:] + [values[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise CalibrationError("the four corners don't make a card shape: are two of them the same point?")
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(n):
            if r != col:
                f = a[r][col] / a[col][col]
                a[r] = [x - f * y for x, y in zip(a[r], a[col], strict=True)]
    return [a[i][n] / a[i][i] for i in range(n)]


def homography(src, dst) -> list[float]:
    """the perspective transform taking four points to four others, as 9 numbers row by row"""
    rows, values = [], []
    for (x, y), (u, v) in zip(src, dst, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        values.append(u)
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        values.append(v)
    return [*_solve(rows, values), 1.0]


def apply(h: list[float], x: float, y: float) -> tuple[float, float]:
    w = h[6] * x + h[7] * y + h[8]
    return (h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w


# --- reading the photo ------------------------------------------------------------

def _load(path: Path):
    """(width, height, get(x, y) -> (r, g, b)) of a PNG or JPEG"""
    from . import jpeg, thumbnails
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise CalibrationError(f"Can't read {Path(path).name}: {exc.strerror or exc}") from None
    try:
        w, h, rgba = thumbnails.decode(data)
        return w, h, lambda x, y: tuple(rgba[(y * w + x) * 4:(y * w + x) * 4 + 3])
    except Exception:  # noqa: BLE001  (not a PNG it reads: a JPEG, perhaps)
        pass
    try:
        w, h, rgb = jpeg.decode_fast(data, scale=1) if jpeg.fast_available() else jpeg.decode(data, scale=1)
    except Exception as exc:  # noqa: BLE001
        raise CalibrationError(f"{Path(path).name} isn't a photo PlateShift can read ({exc}): save it as a "
                               "JPEG or PNG") from None
    return w, h, lambda x, y: tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])


def _linear(c: float) -> float:
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


_LIN = [_linear(i) for i in range(256)]


class _Photo:
    def __init__(self, path: Path):
        self.w, self.h, self.get = _load(path)

    def linear(self, x: float, y: float) -> list[float] | None:
        """the light at a point, averaged over the 3 x 3 pixels round it; None outside the photo"""
        cx, cy = int(x), int(y)
        if not (1 <= cx < self.w - 1 and 1 <= cy < self.h - 1):
            return None
        total = [0.0, 0.0, 0.0]
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                r, g, b = self.get(cx + dx, cy + dy)
                total[0] += _LIN[r]
                total[1] += _LIN[g]
                total[2] += _LIN[b]
        return [t / 9 for t in total]


def _turnings(corners):
    """the corners as clicked, put clockwise (a photo of the card's top is never mirrored, so
    corners clicked the other way round are only in reverse), started from each of the four"""
    order = list(corners)
    area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(order, order[1:] + order[:1], strict=True))
    if area < 0:     # anticlockwise on screen, where y grows downwards
        order = order[::-1]
    return [order[k:] + order[:k] for k in range(4)]


def _brightness(colour: list[float] | None) -> float:
    return 9.0 if colour is None else 0.2126 * colour[0] + 0.7152 * colour[1] + 0.0722 * colour[2]


def _fit_plane(points: list[tuple[float, float, float]]) -> list[float]:
    """least squares a + b u + c v + d u v through (u, v, value)"""
    m = [[0.0] * 4 for _ in range(4)]
    rhs = [0.0] * 4
    for u, v, value in points:
        terms = (1.0, u, v, u * v)
        for i in range(4):
            rhs[i] += terms[i] * value
            for j in range(4):
                m[i][j] += terms[i] * terms[j]
    return _solve(m, rhs)


@dataclass
class Reading:
    """what a photo of the card gave: each swatch's colour, and what was put right on the way"""
    labs: list
    glare: list[int]          # swatches with a reflection on them
    brighter: str             # the side the light was brighter on: "left", "right", "top", "bottom" or ""
    brighter_by: float        # how much brighter, 0.3 = 30%
    cast: str                 # "warm", "cool" or "" (neutral)
    mismatch: str = ""        # why the photo looks like another card's; "" when it fits

    def summary(self) -> str:
        if self.mismatch:
            return self.mismatch
        parts = []
        if self.brighter:
            parts.append(f"The light was {round(self.brighter_by * 100)}% brighter on the {self.brighter}")
        if self.cast:
            parts.append(("and" if parts else "The light was") + f" a little {self.cast}")
        text = (" ".join(parts) + "; that's taken out using the white border.") if parts else \
            "The light was even and neutral."
        if self.glare:
            n = len(self.glare)
            text += (f" {n} swatch{'es' if n > 1 else ''} had a reflection on {'them' if n > 1 else 'it'}: "
                     "take another photo with the light from the side, or keep these.")
        return text


def read_photo(path: Path, corners, card: Card) -> list[tuple[float, float, float]]:
    """each swatch's colour (Lab), in the card's order. corners: where the four corner marks
    are in the photo, clicked round the card in either direction from any of them"""
    return measure(path, corners, card).labs


def measure(path: Path, corners, card: Card) -> Reading:
    """read_photo, and what was found on the way: the light's unevenness and colour, and
    swatches with a reflection on them"""
    if len(corners) != 4:
        raise CalibrationError("Click the four corner marks.")
    shot = _Photo(path)
    # which corner is which: the notch beside the top left mark is dark, plain border isn't
    best = min(_turnings(corners), key=lambda order: _brightness(
        shot.linear(*apply(homography(card.marker_centres(), order), *card.notch_centre()))))
    to_photo = homography(card.marker_centres(), best)
    width, height = card.size_px
    lay = card.layout
    # the white border, all the way round: a line just inside the card's edge and one just
    # outside the swatches, both clear of the marks between them
    samples = []
    steps = 4 * max(card.cols, 6)
    for inset in (lay.border / 2 - lay.marker / 2 - 2.5, lay.border - lay.gap):
        for k in range(steps + 1):
            t = k / steps
            for u, v in ((inset + t * (width - 2 * inset), inset), (inset + t * (width - 2 * inset), height - inset),
                         (inset, inset + t * (height - 2 * inset)), (width - inset, inset + t * (height - 2 * inset))):
                if card.in_marker(u, v):
                    continue
                colour = shot.linear(*apply(to_photo, u, v))
                if colour is not None:
                    samples.append((u / width, v / height, colour))
    if len(samples) < 8:
        raise CalibrationError("Too little of the card's white border is in the photo: take it with all of the "
                               "card in view.")
    planes = [_fit_plane([(u, v, c[k]) for u, v, c in samples]) for k in range(3)]

    def lit(k: int, u: float, v: float) -> float:
        p0, pu, pv, puv = planes[k]
        return max(1e-6, p0 + pu * u + pv * v + puv * u * v)

    white = [_linear(c) for c in lab_to_srgb(WHITE_LAB)]
    plain = tuple([card.base_channel] * card.layers)
    labs, glare = [], []
    for i in range(len(card.recipes)):
        x0, y0, x1, y1 = card.tile_box(i)
        corrected: list[list[float]] = []
        for a in range(5):
            for b in range(5):
                u = x0 + (x1 - x0) * (0.25 + 0.5 * a / 4)
                v = y0 + (y1 - y0) * (0.25 + 0.5 * b / 4)
                colour = shot.linear(*apply(to_photo, u, v))
                if colour is not None:
                    corrected.append([colour[k] / lit(k, u / width, v / height) * white[k] for k in range(3)])
        if not corrected:
            raise CalibrationError("Part of the card is outside the photo: take it with all of the card in view.")
        level = [sorted(c[k] for c in corrected)[len(corrected) // 2] for k in range(3)]
        rgb = tuple(round(255 * (12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055))
                    for x in (max(0.0, min(1.0, x)) for x in level))
        lab = srgb_to_lab(rgb)   # type: ignore[arg-type]
        labs.append(lab)
        # a reflection: over a quarter of the swatch far brighter than the rest, enough to move
        # its middle value (the printed lines' tiny glints aren't), or a coloured swatch
        # clearly brighter than the white (a light yellow can come close to it)
        lum = sorted(_brightness(c) for c in corrected)
        middle = lum[len(lum) // 2]
        bright = sum(1 for x in lum if x > middle * 1.25 + 0.03)
        if bright > len(lum) // 4 or (card.recipes[i] != plain and lab[0] > WHITE_LAB[0] + 4):
            glare.append(i)
    # what the light was like: from the white border's fit
    sides = {"left": sum(lit(k, 0.0, 0.5) for k in range(3)), "right": sum(lit(k, 1.0, 0.5) for k in range(3)),
             "top": sum(lit(k, 0.5, 0.0) for k in range(3)), "bottom": sum(lit(k, 0.5, 1.0) for k in range(3))}
    across = max(sides["left"], sides["right"]) / min(sides["left"], sides["right"]) - 1
    down = max(sides["top"], sides["bottom"]) / min(sides["top"], sides["bottom"]) - 1
    if max(across, down) < 0.1:
        brighter, by = "", 0.0
    elif across >= down:
        brighter, by = ("right" if sides["right"] > sides["left"] else "left"), across
    else:
        brighter, by = ("bottom" if sides["bottom"] > sides["top"] else "top"), down
    red_blue = lit(0, 0.5, 0.5) / lit(2, 0.5, 0.5)
    cast = "warm" if red_blue > 1.06 else "cool" if red_blue < 0.94 else ""
    return Reading(labs, glare, brighter, by, cast, _misfit(card, labs))


MISFIT = 45.0    # ΔE: a filament's own swatches this far from its colour, nearer another's
COLOURED = 25.0  # chroma: a swatch this colourful is no white or grey filament, however light
NEUTRAL = 10.0   # chroma: a filament colour this grey is a white, grey or black one
HUE_OFF = 60.0   # degrees: a coloured filament's swatches this far round from its colour's hue


def _chroma(lab) -> float:
    return math.hypot(lab[1], lab[2])


def _hue_apart(a, b) -> float:
    """how far apart two colours' hues are, in degrees (0 to 180)"""
    turn = abs(math.degrees(math.atan2(a[2], a[1]) - math.atan2(b[2], b[1]))) % 360
    return min(turn, 360 - turn)


def _misfit(card: Card, labs) -> str:
    """why the photo looks like another card's (a filament's all-of-it swatch measuring another
    filament's colour), or "". The colours a printer reports are only near ones, so a filament
    is only doubted when it measures far from its own and nearer another one's"""
    wanted = [srgb_to_lab(_rgb(c.hex)) for c in card.channels]
    for ch, channel in enumerate(card.channels):
        got = labs[card.recipes.index(tuple([ch] * card.layers))]
        own = delta_e76(got, wanted[ch])
        if card.backing and not (_chroma(got) > COLOURED and _chroma(wanted[ch]) >= NEUTRAL):
            continue    # over black a white reads grey and a colour dark: only its hue says much
        if _chroma(got) > COLOURED and _chroma(wanted[ch]) >= NEUTRAL:
            # a coloured filament can be far lighter or duller than its reported colour, but
            # not another hue: cyan stays bluish-green, a red is no blue
            wrong = _hue_apart(got, wanted[ch]) > HUE_OFF
        else:
            wrong = own > MISFIT and any(delta_e76(got, w) < own for k, w in enumerate(wanted) if k != ch)
        if wrong:
            seen = colour_name("#{:02X}{:02X}{:02X}".format(*lab_to_srgb(got)))
            return (f"This looks like a photo of another card: {channel.colour.lower()} (toolhead {ch + 1}) "
                    f"measures {seen.lower()}. Choose the photo of this card, or the card in this photo; "
                    "nothing is saved from this one.")
    return ""


def save_colordb(card: Card, labs, path: Path, name: str = "") -> Path:
    """the measured colours as a colour database, in the same form as the bundled ones"""
    behind = len(card.channels) if card.backing else None
    on = f" on {card.backing.colour.lower()}" if card.backing else ""
    db = ColorDB(name or "My " + ", ".join(c.colour.lower() for c in card.channels) + on, card.palette,
                 [Entry(tuple(lab), recipe, behind) for lab, recipe in zip(labs, card.recipes, strict=True)],
                 card.layers, card.base_layers, card.base_channel, card.layer_height, card.layout.pixel_mm,
                 shares=card.shares)
    return colordb.save(db, path)
