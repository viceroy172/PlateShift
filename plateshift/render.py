# SPDX-License-Identifier: AGPL-3.0-or-later
"""A picture of a plate drawn from its models, for projects that saved none.

seen from the front and above like the slicers' own plate pictures, each part in
its filament's colour, painted colours included. plain python, so it's slow on
big models: only used when there's no picture to scale."""

from __future__ import annotations

import math

from . import heights
from .fit import _ATTR, _ITEM, IDENTITY, _compose, _matrix, plate_for
from .thumbnails import encode

SIZE = 512   # as big as the slicers' own plate pictures
ELEVATION = math.radians(35)
AZIMUTH = math.radians(-25)
LIGHT = (-0.35, -0.55, 0.76)    # from the front left, above
GREY = (0xB0, 0xB0, 0xB0)


def _rgb(colour) -> tuple[int, int, int]:
    text = str(colour or "").lstrip("#")
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError:
        return GREY


def _changes(events: list[dict] | None) -> list[tuple[float, int]]:
    """(height, filament) of the plate's colour changes at a height, lowest first"""
    out = []
    for e in events or ():
        if e.get("type") in ("0", "2") and e.get("extruder", "").isdigit():
            try:
                out.append((float(e["top_z"]), int(e["extruder"])))
            except (KeyError, ValueError):
                pass
    return sorted(out)


def triangles(model_files: dict[str, str], main_path: str, model_settings: str | None, plate_of: dict,
              plate: int, events: list[dict] | None = None):
    """(a, b, c, filament) of every printed triangle on the plate, in bed space with
    the plate's objects standing on z = 0"""
    meshes, parts = heights._meshes(model_files)
    obj_filament, part_filament, skip = heights._extruders(model_settings)
    changes = _changes(events)
    seen: dict[str, int] = {}
    found = []
    for m in _ITEM.finditer(model_files.get(main_path, "")):
        a = dict(_ATTR.findall(m.group(1)))
        if a.get("printable", "1") == "0":
            continue
        oid = a.get("objectid", "")
        instance = seen.get(oid, 0)
        seen[oid] = instance + 1
        if plate_for(plate_of, oid, instance) != plate:
            continue
        item = _matrix(a.get("transform"))
        default = obj_filament.get(oid, 1)
        comps = parts.get((main_path, oid)) or [(main_path, oid, IDENTITY)]
        for path, sub, inner in comps:
            mesh = meshes.get((path, sub))
            if mesh is None or (oid, sub) in skip:
                continue
            mx = _compose(inner, item)
            pts = [(x * mx[0] + y * mx[3] + z * mx[6] + mx[9],
                    x * mx[1] + y * mx[4] + z * mx[7] + mx[10],
                    x * mx[2] + y * mx[5] + z * mx[8] + mx[11]) for x, y, z in mesh[0]]
            base = part_filament.get((oid, sub), default)
            for i, j, k, states in mesh[1]:
                painted = sorted(s for s in states if s)
                found.append((pts[i], pts[j], pts[k], painted[0] if painted else 0, base))
    if not found:
        return []
    floor = min(min(a[2], b[2], c[2]) for a, b, c, _, _ in found)
    out = []
    for p1, p2, p3, paint_used, part_base in found:
        ta, tb, tc = (p1[0], p1[1], p1[2] - floor), (p2[0], p2[1], p2[2] - floor), (p3[0], p3[1], p3[2] - floor)
        filament = paint_used or part_base
        if not paint_used and changes:
            # unpainted surfaces follow the colour changes at heights
            z = (ta[2] + tb[2] + tc[2]) / 3
            for top, f in changes:
                if top <= z:
                    filament = f
        out.append((ta, tb, tc, filament))
    return out


def draw(tris, colours: list, size: int = SIZE) -> bytes | None:
    """a png of the triangles seen from the front and above, on a clear background.
    colours: filament number - 1 -> '#RRGGBB'"""
    if not tris:
        return None
    ca, sa, ce, se = math.cos(AZIMUTH), math.sin(AZIMUTH), math.cos(ELEVATION), math.sin(ELEVATION)

    def view(p):
        # turn about z, then tip back: u right, v up the picture, d into it
        x, y, z = p[0] * ca - p[1] * sa, p[0] * sa + p[1] * ca, p[2]
        return x, z * ce + y * se, y * ce - z * se

    flat = [(view(a), view(b), view(c), f, a, b, c) for a, b, c, f in tris]
    us = [p[0] for t in flat for p in t[:3]]
    vs = [p[1] for t in flat for p in t[:3]]
    span = max(max(us) - min(us), max(vs) - min(vs)) or 1.0
    edge = max(2, size // 12)   # a margin, as the slicers leave
    inner = size - 2 * edge
    scale = inner / span
    left = min(us) - (inner / scale - (max(us) - min(us))) / 2
    top = max(vs) + (inner / scale - (max(vs) - min(vs))) / 2
    depth = [math.inf] * (size * size)
    pixels = bytearray(size * size * 4)
    shades: dict = {}
    length = math.sqrt(sum(c * c for c in LIGHT))
    light = tuple(c / length for c in LIGHT)
    for (ua, va, da), (ub, vb, db), (uc, vc, dc), f, a, b, c in flat:
        # flat shading from the face's normal; either side faces the light
        nx = (b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1])
        ny = (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2])
        nz = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        n = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        lit = 0.45 + 0.55 * abs(nx * light[0] + ny * light[1] + nz * light[2]) / n
        key = (f, round(lit, 2))
        colour = shades.get(key)
        if colour is None:
            r, g, bl = _rgb(colours[f - 1]) if 0 < f <= len(colours) else GREY
            colour = shades[key] = bytes((min(255, int(r * lit)), min(255, int(g * lit)), min(255, int(bl * lit)), 255))
        xa, ya = edge + (ua - left) * scale, edge + (top - va) * scale
        xb, yb = edge + (ub - left) * scale, edge + (top - vb) * scale
        xc, yc = edge + (uc - left) * scale, edge + (top - vc) * scale
        x0, x1 = max(0, int(min(xa, xb, xc))), min(size - 1, int(max(xa, xb, xc)))
        y0, y1 = max(0, int(min(ya, yb, yc))), min(size - 1, int(max(ya, yb, yc)))
        area = (xb - xa) * (yc - ya) - (xc - xa) * (yb - ya)
        if x0 == x1 and y0 == y1 or abs(area) < 1e-9:
            # smaller than a pixel: its middle will do
            q = y0 * size + x0
            d = (da + db + dc) / 3
            if d < depth[q]:
                depth[q] = d
                pixels[q * 4:q * 4 + 4] = colour
            continue
        for y in range(y0, y1 + 1):
            py = y + 0.5
            row = y * size
            for x in range(x0, x1 + 1):
                px = x + 0.5
                w0 = ((xb - px) * (yc - py) - (xc - px) * (yb - py)) / area
                w1 = ((xc - px) * (ya - py) - (xa - px) * (yc - py)) / area
                w2 = 1 - w0 - w1
                if w0 < -1e-6 or w1 < -1e-6 or w2 < -1e-6:
                    continue
                d = w0 * da + w1 * db + w2 * dc
                q = row + x
                if d < depth[q]:
                    depth[q] = d
                    pixels[q * 4:q * 4 + 4] = colour
    return encode(size, size, pixels)


def picture(model_files: dict[str, str], main_path: str, model_settings: str | None, plate_of: dict,
            plate: int, colours: list, events: list[dict] | None = None, size: int = SIZE) -> bytes | None:
    """png of one plate (0-based), or None if nothing is on it"""
    return draw(triangles(model_files, main_path, model_settings, plate_of, plate, events), colours, size)
