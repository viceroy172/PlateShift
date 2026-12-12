# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lengths in a 3MF model file, in millimetres.

A 3MF model file says which unit its lengths are in (<model unit="inch">), millimetres
if it doesn't say. Bambu Studio, OrcaSlicer, PrusaSlicer and Creality Print always
write millimetres, but other tools may not. PlateShift works in millimetres
throughout (fit checks, heights, previews, moving objects), so a model file in another
unit is rewritten in millimetres when it's read: vertex positions and the translation
part of each transform are scaled, and the unit becomes "millimeter". The slicer
reads the unit too, so the model prints the same size either way."""

from __future__ import annotations

import re

# the units the 3MF core specification allows, in millimetres
FACTORS = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}

# how the report names them
NAMES = {"micron": "microns", "millimeter": "millimetres", "centimeter": "centimetres",
         "inch": "inches", "foot": "feet", "meter": "metres"}

_MODEL_TAG = re.compile(r"<model\b[^>]*>")
_UNIT = re.compile(r'(\bunit=")([^"]*)(")')
_VERTEX = re.compile(r'(<vertex\s+x=")([^"]+)("\s+y=")([^"]+)("\s+z=")([^"]+)(")')
_TRANSFORM = re.compile(r'(<(?:component|item)\b[^>]*?\btransform=")([^"]*)(")')


def unit_of(xml: str) -> str:
    """the unit named on the <model> element, "millimeter" if none"""
    tag = _MODEL_TAG.search(xml)
    found = _UNIT.search(tag.group(0)) if tag else None
    return found.group(2).strip() if found else "millimeter"


def _num(value: float) -> str:
    return f"{value:.9g}"


def _scale_transform(text: str, factor: float) -> str:
    parts = text.split()
    if len(parts) != 12:
        return text
    try:
        values = [float(p) for p in parts]
    except ValueError:
        return text
    # the last three numbers are the translation; the rest is rotation and scale
    for i in (9, 10, 11):
        values[i] *= factor
    return " ".join(parts[:9] + [_num(v) for v in values[9:]])


def to_millimetres(xml: str) -> tuple[str, str | None]:
    """(xml in millimetres, the unit it was in) for a file in another unit, or
    (xml unchanged, None) when it's already in millimetres or the unit is unknown"""
    unit = unit_of(xml)
    factor = FACTORS.get(unit)
    if factor is None or factor == 1.0:
        return xml, None

    def vertex(m: re.Match) -> str:
        try:
            x, y, z = (float(m.group(i)) * factor for i in (2, 4, 6))
        except ValueError:
            return m.group(0)
        return f"{m.group(1)}{_num(x)}{m.group(3)}{_num(y)}{m.group(5)}{_num(z)}{m.group(7)}"

    xml = _VERTEX.sub(vertex, xml)
    xml = _TRANSFORM.sub(lambda m: m.group(1) + _scale_transform(m.group(2), factor) + m.group(3), xml)
    tag = _MODEL_TAG.search(xml)
    if tag:
        new_tag = _UNIT.sub(lambda m: m.group(1) + "millimeter" + m.group(3), tag.group(0), count=1)
        xml = xml[:tag.start()] + new_tag + xml[tag.end():]
    return xml, unit


def unknown(xml: str) -> str | None:
    """the unit named, when it isn't one the 3MF specification allows"""
    unit = unit_of(xml)
    return None if unit in FACTORS else unit
