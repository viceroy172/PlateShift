# SPDX-License-Identifier: AGPL-3.0-or-later
"""Colour databases for layered colour prints.

A database lists every stack of thin colour layers a set of filaments can print
(4 filaments, 5 layers: 1,024 stacks) with the colour each stack was measured to
show. Read from ChromaPrint3D's JSON files (Apache-2.0, (c) neroued); the ones
bundled are in data/colordbs, unchanged, with its licence.
Adapted from ChromaPrint3D (Apache-2.0), core/src/color_db/color_db.cpp"""
from __future__ import annotations

import bisect
import json
from dataclasses import dataclass, field
from pathlib import Path

from .colour import delta_e76

DATA = Path(__file__).resolve().parent / "data" / "colordbs"
KINDS = ("CMYW", "RYBW")

# what each filament colour looks like on screen, for files that don't say
DEFAULT_HEX = {
    "white": "#FFFFFF", "black": "#000000", "cyan": "#0086D6", "magenta": "#EC008C",
    "yellow": "#F4EE2A", "red": "#C12E1F", "blue": "#0A2989", "green": "#00AE42",
    "grey": "#8E9089", "gray": "#8E9089", "orange": "#FF6A13",
}


class ColorDBError(ValueError):
    pass


@dataclass(frozen=True)
class Channel:
    colour: str        # "White"
    material: str      # "PLA Basic"
    hex: str           # "#FFFFFF"


@dataclass(frozen=True)
class Entry:
    lab: tuple[float, float, float]
    recipe: tuple[int, ...]    # a channel per colour layer, the top (seen) one first
    base: int | None = None    # the channel the base under it is printed in; None: the set's base channel


@dataclass
class ColorDB:
    name: str
    channels: list[Channel]
    entries: list[Entry]
    colour_layers: int
    base_layers: int
    base_channel: int
    layer_height: float
    line_width: float
    path: Path | None = None
    # channel -> the channel whose toolhead it borrows: it prints first (the black behind the
    # darks, in yellow's toolhead) and a pause swaps the spools before the other one prints
    shares: dict[int, int] = field(default_factory=dict)
    _by_l: list[Entry] = field(default_factory=list, repr=False)
    _l: list[float] = field(default_factory=list, repr=False)

    def __post_init__(self):
        self._by_l = sorted(self.entries, key=lambda e: e.lab[0])
        self._l = [e.lab[0] for e in self._by_l]

    @property
    def material(self) -> str:
        """PLA, PETG...: the first word of the channels' material"""
        names = [c.material.split()[0].upper() for c in self.channels if c.material.strip()]
        return names[0] if names else "PLA"

    def nearest(self, lab: tuple[float, float, float]) -> Entry:
        """the entry whose colour is closest (CIE76). entries are sorted by lightness, so the
        search walks out from the same lightness and stops once lightness alone is further
        than the best found"""
        start = bisect.bisect_left(self._l, lab[0])
        best, best_d = None, float("inf")
        low, high = start - 1, start
        count = len(self._by_l)
        while low >= 0 or high < count:
            for i in (low, high):
                if 0 <= i < count:
                    d = delta_e76(self._by_l[i].lab, lab)
                    if d < best_d:
                        best, best_d = self._by_l[i], d
            gap_low = lab[0] - self._l[low] if low >= 0 else float("inf")
            gap_high = self._l[high] - lab[0] if high < count else float("inf")
            if min(gap_low, gap_high) > best_d:
                break
            low, high = low - 1, high + 1
        return best  # type: ignore[return-value]


def load(path: Path) -> ColorDB:
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        palette = raw["palette"]
        layers = int(raw.get("max_color_layers", 5))
        flip = raw.get("layer_order", "Top2Bottom") == "Bottom2Top"
        channels = [Channel(str(p.get("color", f"Channel {i + 1}")), str(p.get("material", "")),
                            _hex(p, i)) for i, p in enumerate(palette)]
        entries = []
        for e in raw["entries"]:
            recipe = tuple(int(c) for c in e["recipe"])
            if len(recipe) != layers or not all(0 <= c < len(channels) for c in recipe):
                raise ValueError(f"a recipe doesn't fit the palette: {list(recipe)}")
            lab = e["lab"]
            base = e.get("base")
            if base is not None and not 0 <= int(base) < len(channels):
                raise ValueError(f"a base outside the palette: {base}")
            entries.append(Entry((float(lab[0]), float(lab[1]), float(lab[2])), recipe[::-1] if flip else recipe,
                                 None if base is None else int(base)))
        if not channels or not entries:
            raise ValueError("no palette or no entries")
        base = int(raw.get("base_channel_idx", 0))
        if not 0 <= base < len(channels):
            raise ValueError("base_channel_idx is outside the palette")
        shares = {int(k): int(v) for k, v in (raw.get("shares_toolhead") or {}).items()}
        if any(not (0 <= k < len(channels) and 0 <= v < len(channels)) or k == v for k, v in shares.items()):
            raise ValueError("shares_toolhead names a channel outside the palette")
        return ColorDB(str(raw.get("name", path.stem)), channels, entries, layers,
                       int(raw.get("base_layers", 0)), base, float(raw.get("layer_height_mm", 0.08)),
                       float(raw.get("line_width_mm", 0.42)), path, shares)
    except OSError as exc:
        raise ColorDBError(f"Can't read the colour database {path.name}: {exc}") from None
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ColorDBError(f"{path.name} isn't a colour database PlateShift can use ({exc})") from None


def save(db: ColorDB, path: Path) -> Path:
    """a colour database file, in the same form as the bundled ones"""
    data = {
        "name": db.name, "made_by": "PlateShift calibration",
        "max_color_layers": db.colour_layers, "base_layers": db.base_layers, "base_channel_idx": db.base_channel,
        "layer_height_mm": db.layer_height, "line_width_mm": db.line_width, "layer_order": "Top2Bottom",
        "palette": [{"color": c.colour, "material": c.material, "hex_color": c.hex} for c in db.channels],
        "entries": [{"lab": [round(x, 3) for x in e.lab], "recipe": list(e.recipe),
                     **({} if e.base is None else {"base": e.base})} for e in db.entries],
    }
    if db.shares:
        data["shares_toolhead"] = {str(k): v for k, v in db.shares.items()}
    path = Path(path)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def combine(white: ColorDB, black: ColorDB) -> ColorDB:
    """a set measured on white and one measured on black, for the same filaments: each pixel
    then gets whichever backing comes closer"""
    names = [c.colour.lower() for c in white.channels]
    if ([c.colour.lower() for c in black.channels[:len(names)]] != names
            or (white.colour_layers, white.layer_height) != (black.colour_layers, black.layer_height)):
        raise ColorDBError(f"{white.name} and {black.name} aren't for the same filaments in the same layers, "
                           "so they can't be used together.")
    return ColorDB(f"{white.name} + {black.name}", list(black.channels), [*white.entries, *black.entries],
                   white.colour_layers, white.base_layers, white.base_channel, white.layer_height,
                   white.line_width, None, dict(black.shares))


def _hex(palette_entry: dict, index: int) -> str:
    given = str(palette_entry.get("hex_color") or palette_entry.get("hex") or "")
    if len(given) == 7 and given.startswith("#"):
        return given.upper()
    return DEFAULT_HEX.get(str(palette_entry.get("color", "")).strip().lower(),
                           ("#FFFFFF", "#F4EE2A", "#EC008C", "#0086D6")[index % 4])


def bundled() -> list[tuple[str, str, str, Path]]:
    """(material, brand, kind, file) of each database that comes with PlateShift"""
    found = []
    for path in sorted(DATA.glob("*/*/*.json")):
        kind = path.stem.split("_")[0].upper()
        if kind in KINDS:
            found.append((path.parent.parent.name, path.parent.name, kind, path))
    return found


def find(spec: str, brand: str = "BambuLab", material: str = "PLA") -> Path:
    """a bundled database by palette ("cmyw", "rybw"), brand and material, or a file of your own"""
    kind = spec.strip().upper()
    if kind not in KINDS:
        path = Path(spec)
        if path.is_file():
            return path
        raise ColorDBError(f"No colour database {spec!r}: use cmyw, rybw or a .json file")
    matching = [b for m, b, k, _ in bundled() if k == kind and m.upper() == material.strip().upper()]
    for m, b, k, path in bundled():
        if k == kind and m.upper() == material.strip().upper() and b.lower() == brand.strip().lower():
            return path
    if not matching:
        materials = sorted({m for m, _, k, _ in bundled() if k == kind})
        raise ColorDBError(f"No {kind} database for {material}; there are ones for {', '.join(materials)}")
    raise ColorDBError(f"No {kind} {material} database for {brand}; there are ones for "
                       f"{', '.join(matching)}. Colours only come out right with the brand it was measured for.")
