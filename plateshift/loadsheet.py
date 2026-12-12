# SPDX-License-Identifier: AGPL-3.0-or-later
"""The load sheet: a short text file beside a converted project saying which filament
goes in which toolhead or slot before printing, when to swap spools, and, after a test
slice, how much of each filament the print uses. It's for the person at the printer,
so it's plain text that prints on one page."""

from __future__ import annotations

import datetime
from pathlib import Path

from . import __version__
from .convert import colour_distance

SUFFIX = " - load sheet.txt"

# plain names for the colours on spools, to tell them apart at the printer
NAMED = {
    "black": "#000000", "dark grey": "#4D4D4D", "grey": "#8E8E8E", "light grey": "#C8C8C8",
    "white": "#FFFFFF", "red": "#C8102E", "dark red": "#7A1F2B", "pink": "#F5A0C0",
    "magenta": "#E0218A", "orange": "#FF7A00", "yellow": "#FFD700", "beige": "#E8D6B0",
    "brown": "#7B4A2A", "dark brown": "#3B2A1E", "light green": "#9BD96B", "green": "#2E9E44", "dark green": "#2F4F2F",
    "olive": "#7A7A30", "cyan": "#00AEEF", "light blue": "#8CC8F0", "blue": "#1F4FD8",
    "navy": "#14235A", "purple": "#6A2C91", "lilac": "#B79FE0", "gold": "#C9A13B",
    "silver": "#B8BEC4", "teal": "#16807A", "lime": "#BECF00",
}


def colour_name(colour: str) -> str:
    """the nearest plain colour name, e.g. #BB3D43 is red"""
    try:
        return min(NAMED, key=lambda n: colour_distance(colour, NAMED[n]))
    except (ValueError, TypeError):
        return ""


def path_for(output: Path) -> Path:
    return output.with_name(output.stem + SUFFIX)


def wanted(report) -> bool:
    """a sheet only helps when there's more than one filament to load"""
    return len(report.slots) > 1 or bool(report.pauses) or bool(report.loads)


def text(report, grams_each: list[float] | None = None, today: datetime.date | None = None) -> str:
    word = report.slot_word
    swapped = {p.toolhead for p in report.pauses} | {slot for _, slot, _ in report.loads}
    rows = []
    for s in report.slots:
        if len(s.sources) > 1:
            how = "swapped during the print" if s.slot in swapped else "merged"
            what = "colours " + " + ".join(map(str, s.sources)) + f" ({how})"
        else:
            what = f"{s.source} ({s.source_type})" if s.source else ""
        name = colour_name(s.colour)
        rows.append((f"{word} {s.slot}", f"{s.colour} ({name})" if name else s.colour, s.target, what))
    width = [max((len(r[i]) for r in rows), default=0) for i in range(3)]

    out = ["LOAD SHEET", "",
           f"Project:  {report.output.name}",
           f"From:     {report.source.name}",
           f"Printer:  {report.printer}", "",
           "Load before printing"]
    for name, colour, preset, what in rows:
        line = f"  {name:<{width[0]}}  {colour:<{width[1]}}  {preset:<{width[2]}}"
        out.append((line + (f"  <- {what}" if what else "")).rstrip())
    swaps = report.swap_lines()
    if swaps:
        out += ["", "Spool changes"] + [f"  {line}" for line in swaps]
    if report.mixes:
        out += ["", "Mixed colours (printed from two filaments, nothing to load)"]
        for m in report.mixes:
            parts = " + ".join(f"{word.lower()} {t} ({p}%)" for t, p in m.parts)
            out.append(f"  Colour {m.number} {m.colour}: {parts}")
    used = [(i, g) for i, g in enumerate(grams_each or [], start=1) if g > 0]
    if used:
        out += ["", "Filament used (test slice)"]
        out += [f"  {word} {i}: {g:.1f} g" for i, g in used]
        out.append(f"  Total: {sum(g for _, g in used):.1f} g")
    if report.plates_out > 1:
        out += ["", f"The project has {report.plates_out} plates; the sheet covers all of them."]
    day = (today or datetime.date.today()).isoformat()
    out += ["", f"Made by PlateShift {__version__} on {day}. Check the filaments in your slicer before printing."]
    return "\n".join(out) + "\n"


def write(report, grams_each: list[float] | None = None) -> Path | None:
    """saves the sheet beside the converted file; None when there's nothing to load"""
    if not wanted(report):
        return None
    path = path_for(report.output)
    path.write_text(text(report, grams_each), encoding="utf-8")
    return path
