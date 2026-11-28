# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which heights each filament is printed at, so colours that never print at the
same height can share a toolhead with a pause to swap the spool between them."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import paint
from .fit import _ATTR, _ITEM, _compose, _matrix

_OBJECT = re.compile(r'<object\b[^>]*?\bid="(\d+)"[^>]*>(.*?)</object>', re.S)
_VERTEX = re.compile(r'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"')
_TRIANGLE = re.compile(r'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"([^>]*)/?>')
_PAINT = re.compile(r'\b(?:paint_color|slic3rpe:mmu_segmentation)="([0-9A-Fa-f]*)"')
_COMPONENT = re.compile(r"<component\b([^>]*)>")
_SETTINGS_OBJECT = re.compile(r'<object\s+id="(\d+)"\s*>(.*?)</object>', re.S)
_PART = re.compile(r'<part\s+id="(\d+)"[^>]*>(.*?)</part>', re.S)
_EXTRUDER = re.compile(r'<metadata\s+key="extruder"\s+value="(\d+)"')
_PART_TYPE = re.compile(r'<part\s+id="\d+"\s+subtype="(\w+)"')


@dataclass
class Span:
    low: float
    high: float

    def add(self, low: float, high: float) -> None:
        self.low, self.high = min(self.low, low), max(self.high, high)


def _meshes(model_files: dict[str, str]) -> tuple[dict, dict]:
    """(path, id) -> (vertex zs as (x, y, z) tuples, triangles [(a, b, c, states)]),
    and (path, id) -> components [(path, id, matrix)]"""
    meshes, parts = {}, {}
    for path, xml in model_files.items():
        for m in _OBJECT.finditer(xml):
            oid, body = m.group(1), m.group(2)
            if "<mesh" in body:
                verts = [(float(x), float(y), float(z)) for x, y, z in _VERTEX.findall(body)]
                tris = []
                for a, b, c, rest in _TRIANGLE.findall(body):
                    p = _PAINT.search(rest)
                    states = paint.states(paint.decode(p.group(1))) if p and p.group(1) else {0}
                    tris.append((int(a), int(b), int(c), frozenset(states)))
                meshes[(path, oid)] = (verts, tris)
            comps = []
            for c in _COMPONENT.finditer(body):
                a = dict(_ATTR.findall(c.group(1)))
                sub = a.get("p:path", path).lstrip("/")
                comps.append((sub, a.get("objectid", ""), _matrix(a.get("transform"))))
            if comps:
                parts[(path, oid)] = comps
    return meshes, parts


def _extruders(model_settings: str | None) -> tuple[dict[str, int], dict[tuple[str, str], int], set]:
    """object id -> filament, (object id, part id) -> filament, and the parts that
    don't print (modifiers, negative parts, support blockers)"""
    objects, part_of, skip = {}, {}, set()
    for m in _SETTINGS_OBJECT.finditer(model_settings or ""):
        oid, body = m.group(1), m.group(2)
        head = body.split("<part", 1)[0]
        e = _EXTRUDER.search(head)
        objects[oid] = int(e.group(1)) if e else 1
        for p in _PART.finditer(body):
            sub = _PART_TYPE.search(p.group(0))
            if sub and sub.group(1) != "normal_part":
                skip.add((oid, p.group(1)))
            e = _EXTRUDER.search(p.group(2))
            if e and int(e.group(1)):
                part_of[(oid, p.group(1))] = int(e.group(1))
    return objects, part_of, skip


def spans(model_files: dict[str, str], main_path: str, model_settings: str | None,
          plate_of: dict) -> dict[int, dict[int, Span]]:
    """plate -> filament -> the heights above the bed it's printed between.
    objects are dropped onto the bed, as the slicers do. a triangle painted in
    several colours counts its whole height for each, which errs on the safe side"""
    meshes, parts = _meshes(model_files)
    obj_filament, part_filament, skip = _extruders(model_settings)
    found: dict[int, dict[int, Span]] = {}
    seen: dict[str, int] = {}
    for m in _ITEM.finditer(model_files[main_path]):
        a = dict(_ATTR.findall(m.group(1)))
        if a.get("printable", "1") == "0":
            continue
        oid = a.get("objectid", "")
        instance = seen.get(oid, 0)
        seen[oid] = instance + 1
        plate = plate_of.get((oid, str(instance)), 0)
        item = _matrix(a.get("transform"))
        pieces = []   # (filament for unpainted, filament -> (low, high))
        default = obj_filament.get(oid, 1)
        comps = parts.get((main_path, oid)) or [(main_path, oid, [1.0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0])]
        for path, sub, inner in comps:
            if (oid, sub) in skip:
                continue
            mesh = meshes.get((path, sub))
            if mesh is None:
                continue
            mx = _compose(inner, item)
            zs = [x * mx[2] + y * mx[5] + z * mx[8] + mx[11] for x, y, z in mesh[0]]
            base = part_filament.get((oid, sub), default)
            heights: dict[int, list[float]] = {}
            for i, j, k, states in mesh[1]:
                lo = min(zs[i], zs[j], zs[k])
                hi = max(zs[i], zs[j], zs[k])
                for s in states:
                    f = s or base
                    h = heights.get(f)
                    if h is None:
                        heights[f] = [lo, hi]
                    else:
                        if lo < h[0]:
                            h[0] = lo
                        if hi > h[1]:
                            h[1] = hi
            pieces.append(heights)
        floor = min((h[0] for p in pieces for h in p.values()), default=0.0)
        plate_spans = found.setdefault(plate, {})
        for p in pieces:
            for f, (lo, hi) in p.items():
                if f in plate_spans:
                    plate_spans[f].add(lo - floor, hi - floor)
                else:
                    plate_spans[f] = Span(lo - floor, hi - floor)
    return found
