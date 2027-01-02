# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which heights each filament is printed at, so colours that never print at the
same height can share a toolhead, with a pause to swap the spool between them.

the pauses go in the project's list of per-layer events (custom_gcode_per_layer.xml),
and the slicer puts the printer's own pause command there (M25, PAUSE...). on printers
with a prime tower the pause parks over the tower first, see park_gcode. the Creator 5's
go in its layer change and tool change g-code instead, see toolhead_pauses"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import paint
from .fit import _ATTR, _ITEM, _compose, _matrix, plate_for

EPS = 1e-4
_PLAIN = frozenset({0})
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
                    states = paint.states_of(p.group(1)) if p and p.group(1) else _PLAIN
                    tris.append((int(a), int(b), int(c), states))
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


RANGES = "Metadata/layer_config_ranges.xml"
PROFILE = "Metadata/layer_heights_profile.txt"
_RANGE_OBJECT = re.compile(r'<object\s+id="(\d+)"\s*>(.*?)</object>', re.S)
_RANGE = re.compile(r'<range\s+min_z="([^"]+)"\s+max_z="([^"]+)"\s*>(.*?)</range>', re.S)
_RANGE_HEIGHT = re.compile(r'<option\s+opt_key="layer_height"\s*>([^<]+)</option>')
_OBJECT_START = re.compile(r"<object\s+id=")


def layer_ranges(xml: str | None) -> dict[int, list[tuple[float, float, float]]]:
    """object id -> its height ranges with a layer height of their own: (from, to, height)"""
    found: dict[int, list[tuple[float, float, float]]] = {}
    for obj in _RANGE_OBJECT.finditer(xml or ""):
        for low, high, body in _RANGE.findall(obj.group(2)):
            h = _RANGE_HEIGHT.search(body)
            if h and _is_number(low) and _is_number(high) and _is_number(h.group(1)) and float(h.group(1)) > 0:
                found.setdefault(int(obj.group(1)), []).append((float(low), float(high), float(h.group(1))))
    return found


def simple_ranges(model_settings: str | None, entries: dict[str, str]) -> list[tuple[float, float, float]] | None:
    """the layer ranges of a project's only object (a colour print's thicker base layers), when
    they are the only own layer heights it has; None otherwise. entries: file name -> text"""
    if PROFILE in entries or _OWN_LAYER_HEIGHT.search(model_settings or ""):
        return None
    if len(_OBJECT_START.findall(model_settings or "")) != 1:
        return None
    found = layer_ranges(entries.get(RANGES))
    if len(found) != 1:
        return None
    return sorted(next(iter(found.values())))


def own_layer_heights(model_settings: str | None, entries) -> bool:
    """true if some object has its own layer heights, so layers can't be worked out
    from the print profile alone"""
    if any(n in entries for n in ("Metadata/layer_heights_profile.txt", "Metadata/layer_config_ranges.xml")):
        return True
    return bool(_OWN_LAYER_HEIGHT.search(model_settings or ""))


def spans(model_files: dict[str, str], main_path: str, model_settings: str | None,
          plate_of: dict, events: dict[int, list[dict]] | None = None,
          layer_height: float = 0.2, first_layer: float | None = None) -> dict[int, dict[int, Span]]:
    """plate -> filament -> the heights above the bed it's printed between.
    objects are dropped onto the bed, as the slicers do. a triangle painted in
    several colours counts its whole height for each, which errs on the safe side.
    events: per-layer events; a filament switched to at a height prints the
    unpainted parts from the first layer at or above it until the next switch, as
    the slicer does it. layer_height, first_layer: the layers the slicer will make"""
    first_layer = first_layer or layer_height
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
        plate = plate_for(plate_of, oid, instance)
        if plate is None:
            continue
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
        grid = layers(first_layer, layer_height, max(top, changes[-1][0]))

        def bottom(z: float) -> float:
            # the bottom of the first layer whose top is at or above z
            n = next((n for n, t in enumerate(grid) if t >= z - EPS), len(grid) - 1)
            return grid[n] - (layer_height if n else first_layer)

        # the unpainted surfaces print in the first filament until the first switch
        first = bottom(changes[0][0])
        for f in plain.get(plate, ()):
            if f in plate_spans and plate_spans[f].low < first:
                plate_spans[f].high = min(plate_spans[f].high, first)
        for n, (z, f) in enumerate(changes):
            low = bottom(z)
            high = bottom(changes[n + 1][0]) if n + 1 < len(changes) else top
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


def swap_merge(plate_spans: dict[int, dict[int, Span]], used: list[int], toolheads: int,
               alike=lambda a, b: True) -> dict[int, int] | None:
    """filament -> toolhead keeping every used filament, with filaments that never
    overlap in height sharing a toolhead; None if that needs more toolheads than
    there are. lowest first; every toolhead gets a colour of its own before any is
    shared, so there are as few pauses as can be. alike(a, b): whether two
    filaments can share a toolhead's settings (same material)"""
    def start(f):
        return min((s[f].low for s in plate_spans.values() if f in s), default=0.0)
    heads: list[list[int]] = []
    for f in sorted(used, key=lambda f: (start(f), f)):
        if len(heads) < toolheads:
            heads.append([f])
            continue
        for group in heads:
            if all(clear(f, g, plate_spans) and alike(f, g) for g in group):
                group.append(f)
                break
        else:
            if len(heads) == toolheads:
                return None
            heads.append([f])
    return {f: t for t, group in enumerate(heads, start=1) for f in group}


def layers(first: float, height: float, top: float, ranges=None) -> list[float]:
    """the top of every layer up to top: first layer, then evenly spaced, or as thick as a
    range (from, to, height) says inside it; a range's last layer ends where it does"""
    zs, z = [], first
    while z < top + height + EPS:
        zs.append(round(z, 4))
        inside = next(((high, h) for low, high, h in ranges or () if low - EPS <= z < high - EPS), None)
        z += min(inside[1], inside[0] - z) if inside else height
    return zs


def pauses(plate_spans: dict[int, dict[int, Span]], toolhead_of: dict[int, int],
           first: float, height: float, ranges=None) -> list[Pause]:
    """a pause before each filament that follows others on the same toolhead and
    never prints at the same height as them, on the first layer the toolhead is
    free. a pause happens at the start of its layer, before anything prints, so
    sharing a layer with a colour change is fine. filaments sharing a toolhead at
    the same height simply print in one filament, as when merging"""
    found = []
    for plate, spans_here in sorted(plate_spans.items()):
        top = max((s.high for s in spans_here.values()), default=0.0)
        zs = layers(first, height, top, ranges)
        # layer n prints what's around its middle
        middles = [z - (z - zs[n - 1] if n else first) / 2 for n, z in enumerate(zs)]
        by_head: dict[int, list[int]] = {}
        for f in spans_here:
            by_head.setdefault(toolhead_of.get(f, f), []).append(f)
        for head, group in sorted(by_head.items()):
            group.sort(key=lambda f: (spans_here[f].low, f))
            loaded = group[0]
            for n, new in enumerate(group[1:], start=1):
                earlier = group[:n]
                if not all(spans_here[new].clear_of(spans_here[e]) for e in earlier):
                    continue
                done = max(spans_here[e].high for e in earlier)
                spot = next((zs[k] for k, m in enumerate(middles) if m >= done - EPS), None)
                if spot is None:
                    continue
                found.append(Pause(plate, spot, head, loaded, new))
                loaded = new
    return found


def first_loaded(plate_spans: dict[int, dict[int, Span]], toolhead_of: dict[int, int]) -> dict[tuple[int, int], int]:
    """(plate, toolhead) -> the filament that toolhead starts the plate with"""
    first: dict[tuple[int, int], int] = {}
    for plate, spans_here in plate_spans.items():
        for f in sorted(spans_here, key=lambda f: (spans_here[f].low, f)):
            first.setdefault((plate, toolhead_of.get(f, f)), f)
    return first


# --- writing -----------------------------------------------------------

def park_gcode(z: float, where: tuple[float, float], pause_gcode: str, note: str,
               retract: float = 1.0) -> str:
    """the pause as our own g-code: lift, move over the prime tower, pause, and pull the
    fresh filament back after resuming. the printer goes back to where it paused, and
    with a toolhead that has just been loaded that means an ooze blob. over the tower
    it doesn't matter, the print never sees it.
    z is absolute (G91 would muddle the extrusion mode on some firmware)"""
    lines = [f"; PlateShift: {line.strip()}" for line in note.split(";") if line.strip()]
    lines += [f"G1 Z{z + 1:.3f} F600", f"G1 X{where[0]:.3f} Y{where[1]:.3f} F12000",
              *pause_gcode.strip().splitlines()]
    if retract:
        lines += ["M83", f"G1 E-{retract:g} F1800"]
    return "\n".join(lines)


SWAP_FLUSH = 220   # mm through the nozzle after a swap, black to white; the printer's resume adds 20


def toolhead_pauses(found: list[Pause], height: float, message,
                    park: dict[int, tuple[float, float]]) -> tuple[str, str]:
    """(layer change g-code, tool change g-code) that pause a Creator 5 to swap spools.

    it only loads the toolhead it holds, and only resumes with the one it paused on, so the
    pause has to come with the swapped toolhead attached: as it's picked up, or at a layer's
    start if it's still attached from the layer before. which of the two comes first is only
    known while slicing, so both ask, and a variable keeps it to one pause. the slicer leaves
    its own tool change out when ours has one, and wipes on the tower straight after.

    PAUSE, not the profile's M25: the stock firmware ignores an M25 in a file. the C5_
    commands flush the old colour into the bucket on OpenCreator; Klipper skips commands it
    doesn't know"""
    def note(p: Pause) -> str:
        return "; PlateShift: " + " ".join(message(p).split()).replace("{", "(").replace("}", ")")

    def over_tower(p: Pause) -> list[str]:
        where = park.get(p.plate)
        return [f"G1 X{where[0]:.3f} Y{where[1]:.3f} F12000"] if where else []

    def pause(p: Pause, back: str) -> list[str]:
        # the purge ends 5 mm back: bring that down to what the slicer expects to push in again
        return ["M400", "PAUSE", "M83", f"G1 E-{{{back}}} F1800",
                "C5_MOVE_TO_PURGE_BUCKET", f"C5_TOOL_PURGE LENGTH={SWAP_FLUSH}", "C5_LEAVE_PURGE_BUCKET",
                "G90", "G1 X250 Y250 F12000", *over_tower(p), "M83", f"G1 E{{5 - {back}}} F1800"]

    layer = ["{if layer_num == 0}" + "".join(f"{{global ps_swapped_{n} = 0}}" for n in range(len(found))) + "{endif}"]
    change = []
    for n, p in enumerate(found):
        def when(attached: str) -> str:
            return (f'{{if plate_number == "{p.plate + 1:02d}" && {attached} == {p.toolhead - 1} && '
                    f"layer_z > {p.z - height / 2:g}}}{{if ps_swapped_{n} == 0}}{{global ps_swapped_{n} = 1}}")
        up, down = "G1 Z{layer_z + 1} F600", "G1 Z{layer_z} F600"
        wipe = []
        if p.plate in park:
            x = park[p.plate][0]
            wipe = [down, *(f"G1 X{x + dx:.3f} F6000" for dx in (14, 0, 14, 0)), up]
        layer += [when("current_extruder"), note(p), up, *over_tower(p), *pause(p, "retraction_length[current_extruder]"),
                  *wipe, "{endif}{endif}"]
        head = f"T{p.toolhead - 1}"
        change += [when("next_extruder"), note(p), "M104 S110 T{previous_extruder}", head,
                   f"M109 S{{nozzle_temperature[next_extruder]}} {head}",
                   *pause(p, "retract_length_toolchange[next_extruder]"), "{endif}{endif}"]
    return "\n".join(layer), "\n".join(change)


def add_pauses(xml: str | None, found: list[Pause], pause_gcode: str,
               message, park: dict[int, tuple[float, float]] | None = None,
               retract: float = 1.0) -> str:
    """the per-layer events with the pauses added, kept in height order.
    message(pause) -> the note shown with it. a plate in `park` (plate -> x, y over its
    prime tower) gets a custom block that parks there instead of a plain pause; the
    slicer reads custom g-code from `extra`"""
    def esc(text: str) -> str:
        return (text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
                .replace(">", "&gt;").replace("\n", "&#10;"))

    # pauses on the same layer become one
    merged: dict[tuple[int, float], list[Pause]] = {}
    for p in found:
        merged.setdefault((p.plate, round(p.z, 4)), []).append(p)
    blocks = {}
    for position, m in enumerate(_PLATE.finditer(xml or "")):
        plate_id = _PLATE_ID.search(m.group(1))
        blocks[int(plate_id.group(1)) - 1 if plate_id else position] = m.group(1)
    out = ['<?xml version="1.0" encoding="utf-8"?>', "<custom_gcodes_per_layer>"]
    for plate in sorted(set(blocks) | {p.plate for p in found}):
        body = blocks.get(plate, "")
        events = [(float(a.get("top_z", 0)) if _is_number(a.get("top_z")) else 0.0, e.group(0))
                  for e in _LAYER.finditer(body) for a in [dict(_ATTR.findall(e.group(1)))]]
        for (where, z), group in merged.items():
            if where == plate:
                note = "; ".join(message(p) for p in group)
                where_to = (park or {}).get(plate)
                if where_to:
                    code = park_gcode(z, where_to, pause_gcode, note, retract)
                    events.append((z, f'<layer top_z="{z:g}" type="4" extruder="{group[0].toolhead}" '
                                      f'color="" extra="{esc(code)}" gcode="{esc(code)}"/>'))
                    continue
                events.append((z, f'<layer top_z="{z:g}" type="1" extruder="{group[0].toolhead}" color="" '
                                  f'extra="{esc(note)}" gcode="{esc(pause_gcode)}"/>'))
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
