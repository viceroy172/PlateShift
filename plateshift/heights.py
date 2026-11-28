# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which heights each filament is printed at, so colours that never print at the
same height can share a toolhead, with a pause to swap the spool between them.

the pauses go in the project's list of per-layer events (custom_gcode_per_layer.xml),
and the slicer puts the printer's own pause command there (M25, PAUSE...)"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import paint
from .fit import _ATTR, _ITEM, _compose, _matrix

EPS = 1e-4
_OBJECT = re.compile(r'<object\b[^>]*?\bid="(\d+)"[^>]*>(.*?)</object>', re.S)
_VERTEX = re.compile(r'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"')
_TRIANGLE = re.compile(r'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"([^>]*)/?>')
_PAINT = re.compile(r'\b(?:paint_color|slic3rpe:mmu_segmentation)="([0-9A-Fa-f]*)"')
_COMPONENT = re.compile(r"<component\b([^>]*)>")
_SETTINGS_OBJECT = re.compile(r'<object\s+id="(\d+)"\s*>(.*?)</object>', re.S)
_PART = re.compile(r'<part\s+id="(\d+)"[^>]*>(.*?)</part>', re.S)
_EXTRUDER = re.compile(r'<metadata\s+key="extruder"\s+value="(\d+)"')
_PART_TYPE = re.compile(r'<part\s+id="\d+"\s+subtype="(\w+)"')
_PLATE = re.compile(r"<plate>(.*?)</plate>", re.S)
_PLATE_ID = re.compile(r'<plate_info\s+id="(\d+)"')
_LAYER = re.compile(r"<layer\b([^>]*)/>")
_OWN_LAYER_HEIGHT = re.compile(r'<metadata\s+key="(?:layer_height|layer_height_profile)"')


@dataclass
class Span:
    low: float
    high: float

    def add(self, low: float, high: float) -> None:
        self.low, self.high = min(self.low, low), max(self.high, high)

    def clear_of(self, other: "Span") -> bool:
        """true if the two never print at the same height"""
        return self.high <= other.low + EPS or other.high <= self.low + EPS


@dataclass
class Pause:
    plate: int        # 0-based
    z: float          # the layer it happens before, as the slicer numbers layers (its top)
    toolhead: int
    old: int          # source filament taken out
    new: int          # source filament put in


# --- reading -----------------------------------------------------------

def layer_events(xml: str | None) -> dict[int, list[dict]]:
    """plate (0-based) -> its per-layer events, each a dict of the xml attributes"""
    found: dict[int, list[dict]] = {}
    for position, m in enumerate(_PLATE.finditer(xml or "")):
        plate_id = _PLATE_ID.search(m.group(1))
        plate = int(plate_id.group(1)) - 1 if plate_id else position
        found[plate] = [dict(_ATTR.findall(e.group(1))) for e in _LAYER.finditer(m.group(1))]
    return found


def _meshes(model_files: dict[str, str]) -> tuple[dict, dict]:
    """(path, id) -> (vertices, triangles [(a, b, c, states)]), and
    (path, id) -> components [(path, id, matrix)]"""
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
        e = _EXTRUDER.search(body.split("<part", 1)[0])
        objects[oid] = int(e.group(1)) if e else 1
        for p in _PART.finditer(body):
            sub = _PART_TYPE.search(p.group(0))
            if sub and sub.group(1) != "normal_part":
                skip.add((oid, p.group(1)))
            e = _EXTRUDER.search(p.group(2))
            if e and int(e.group(1)):
                part_of[(oid, p.group(1))] = int(e.group(1))
    return objects, part_of, skip


def own_layer_heights(model_settings: str | None, entries) -> bool:
    """true if some object has its own layer heights, so layers can't be worked out
    from the print profile alone"""
    if any(n in entries for n in ("Metadata/layer_heights_profile.txt", "Metadata/layer_config_ranges.xml")):
        return True
    return bool(_OWN_LAYER_HEIGHT.search(model_settings or ""))


def spans(model_files: dict[str, str], main_path: str, model_settings: str | None,
          plate_of: dict, events: dict[int, list[dict]] | None = None,
          layer_height: float = 0.2) -> dict[int, dict[int, Span]]:
    """plate -> filament -> the heights above the bed it's printed between.
    objects are dropped onto the bed, as the slicers do. a triangle painted in
    several colours counts its whole height for each, which errs on the safe side.
    events: per-layer events; a filament switched to at a height prints the
    unpainted parts from there until the next switch"""
    meshes, parts = _meshes(model_files)
    obj_filament, part_filament, skip = _extruders(model_settings)
    found: dict[int, dict[int, Span]] = {}
    tops: dict[int, float] = {}
    plain: dict[int, set[int]] = {}   # plate -> filaments of unpainted surfaces
    seen: dict[str, int] = {}
    for m in _ITEM.finditer(model_files.get(main_path, "")):
        a = dict(_ATTR.findall(m.group(1)))
        if a.get("printable", "1") == "0":
            continue
        oid = a.get("objectid", "")
        instance = seen.get(oid, 0)
        seen[oid] = instance + 1
        plate = plate_of.get((oid, str(instance)), 0)
        item = _matrix(a.get("transform"))
        pieces = []
        default = obj_filament.get(oid, 1)
        comps = parts.get((main_path, oid)) or [(main_path, oid, [1.0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0])]
        for path, sub, inner in comps:
            mesh = meshes.get((path, sub))
            if mesh is None or (oid, sub) in skip:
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
                    if s == 0:
                        plain.setdefault(plate, set()).add(f)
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
                tops[plate] = max(tops.get(plate, 0.0), hi - floor)
                if f in plate_spans:
                    plate_spans[f].add(lo - floor, hi - floor)
                else:
                    plate_spans[f] = Span(lo - floor, hi - floor)
    for plate, plate_events in (events or {}).items():
        changes = sorted((float(e["top_z"]), int(e["extruder"])) for e in plate_events
                         if e.get("type") in ("0", "2") and e.get("extruder", "").isdigit()
                         and _is_number(e.get("top_z")))
        if not changes or plate not in found:
            continue
        plate_spans = found[plate]
        top = tops.get(plate, 0.0)
        # the unpainted surfaces print in the first filament until the first switch
        first = changes[0][0] - layer_height
        for f in plain.get(plate, ()):
            if f in plate_spans and plate_spans[f].low < first:
                plate_spans[f].high = min(plate_spans[f].high, first)
        for n, (z, f) in enumerate(changes):
            low = z - layer_height
            high = changes[n + 1][0] - layer_height if n + 1 < len(changes) else top
            if high <= low:
                continue
            if f in plate_spans:
                plate_spans[f].add(low, high)
            else:
                plate_spans[f] = Span(low, high)
    return found


def _is_number(text) -> bool:
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


# --- planning ----------------------------------------------------------

def clear(a: int, b: int, plate_spans: dict[int, dict[int, Span]]) -> bool:
    """true if filaments a and b never print at the same height on any plate"""
    return all(s[a].clear_of(s[b]) for s in plate_spans.values() if a in s and b in s)


def swap_merge(plate_spans: dict[int, dict[int, Span]], used: list[int], toolheads: int) -> dict[int, int] | None:
    """filament -> toolhead keeping every used filament, with filaments that never
    overlap in height sharing a toolhead; None if that needs more toolheads than
    there are. lowest first, each onto the first toolhead it fits"""
    def start(f):
        return min((s[f].low for s in plate_spans.values() if f in s), default=0.0)
    heads: list[list[int]] = []
    for f in sorted(used, key=lambda f: (start(f), f)):
        for group in heads:
            if all(clear(f, g, plate_spans) for g in group):
                group.append(f)
                break
        else:
            if len(heads) == toolheads:
                return None
            heads.append([f])
    return {f: t for t, group in enumerate(heads, start=1) for f in group}


def layers(first: float, height: float, top: float) -> list[float]:
    """the top of every layer up to top: first layer, then evenly spaced"""
    zs, z = [], first
    while z < top + height + EPS:
        zs.append(round(z, 4))
        z += height
    return zs


def pauses(plate_spans: dict[int, dict[int, Span]], toolhead_of: dict[int, int],
           first: float, height: float, taken: dict[int, set[float]] | None = None) -> tuple[list[Pause], list[str]]:
    """a pause before each filament that follows another on the same toolhead, as
    early as the toolhead is free, on a layer with no other event (taken: plate ->
    heights already used). also the problems: filaments sharing a toolhead that
    print at the same height simply print in the first one"""
    found, problems = [], []
    for plate, spans_here in sorted(plate_spans.items()):
        top = max((s.high for s in spans_here.values()), default=0.0)
        zs = layers(first, height, top)
        busy = {round(z, 4) for z in (taken or {}).get(plate, set())}
        by_head: dict[int, list[int]] = {}
        for f in spans_here:
            by_head.setdefault(toolhead_of.get(f, f), []).append(f)
        for head, group in sorted(by_head.items()):
            group.sort(key=lambda f: (spans_here[f].low, f))
            for old, new in zip(group, group[1:]):
                if not spans_here[old].clear_of(spans_here[new]):
                    problems.append(f"plate {plate + 1}: filaments {old} and {new} print at the same "
                                    f"height, so both use toolhead {head}'s filament")
                    continue
                # layer n prints what's around its middle
                bottom = [z - (height if n else first) / 2 for n, z in enumerate(zs)]
                start = next((n for n, b in enumerate(bottom) if b >= spans_here[old].high - EPS), None)
                end = next((n for n, b in enumerate(bottom) if b >= spans_here[new].low - EPS), None)
                if start is None or end is None:
                    continue
                spot = next((zs[n] for n in range(start, end + 1) if zs[n] not in busy), None)
                if spot is None:
                    problems.append(f"plate {plate + 1}: no free layer for the pause before filament {new}")
                    continue
                busy.add(spot)
                found.append(Pause(plate, spot, head, old, new))
    return found, problems


# --- writing -----------------------------------------------------------

def add_pauses(xml: str | None, found: list[Pause], pause_gcode: str,
               message) -> str:
    """the per-layer events with the pauses added, kept in height order.
    message(pause) -> the note shown with it"""
    def esc(text: str) -> str:
        return (text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
                .replace(">", "&gt;").replace("\n", "&#10;"))

    blocks = {}
    for position, m in enumerate(_PLATE.finditer(xml or "")):
        plate_id = _PLATE_ID.search(m.group(1))
        blocks[int(plate_id.group(1)) - 1 if plate_id else position] = m.group(1)
    out = ['<?xml version="1.0" encoding="utf-8"?>', "<custom_gcodes_per_layer>"]
    for plate in sorted(set(blocks) | {p.plate for p in found}):
        body = blocks.get(plate, "")
        events = [(float(a.get("top_z", 0)) if _is_number(a.get("top_z")) else 0.0, e.group(0))
                  for e in _LAYER.finditer(body) for a in [dict(_ATTR.findall(e.group(1)))]]
        for p in found:
            if p.plate == plate:
                events.append((p.z, f'<layer top_z="{p.z:g}" type="1" extruder="{p.toolhead}" color="" '
                                    f'extra="{esc(message(p))}" gcode="{esc(pause_gcode)}"/>'))
        mode = re.search(r'<mode\s+value="(\w+)"\s*/>', body)
        # layer tool changes only survive this mode; pauses work in any
        mode_value = mode.group(1) if mode else "MultiAsSingle"
        out.append("<plate>")
        out.append(f'<plate_info id="{plate + 1}"/>')
        out += [text for _, text in sorted(events, key=lambda e: e[0])]
        out.append(f'<mode value="{mode_value}"/>')
        out.append("</plate>")
    out.append("</custom_gcodes_per_layer>")
    return "\n".join(out) + "\n"
