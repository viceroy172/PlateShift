# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check every object sits inside its plate after conversion."""

from __future__ import annotations

import math
import re
from itertools import product

_TOKENS = re.compile(
    r'<object\b[^>]*?\bid="(\d+)"'
    r'|<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"'
    r'|<component\b([^>]*)>'
    r'|(</object>)')
_ATTR = re.compile(r'([\w:]+)="([^"]*)"')
_ITEM = re.compile(r"<item\b([^>]*)>")

IDENTITY = [1.0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]


def _matrix(text: str | None) -> list[float]:
    if not text:
        return IDENTITY
    nums = [float(n) for n in text.split()]
    return nums if len(nums) == 12 else IDENTITY


def _apply(m, p):
    # 3mf matrices are row vectors: p' = p * M
    x, y, z = p
    return (x * m[0] + y * m[3] + z * m[6] + m[9],
            x * m[1] + y * m[4] + z * m[7] + m[10],
            x * m[2] + y * m[5] + z * m[8] + m[11])


def hull(points) -> list[tuple[float, float]]:
    """convex hull of 2d points, anticlockwise"""
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def half(seq):
        out: list = []
        for p in seq:
            while len(out) >= 2 and ((out[-1][0] - out[-2][0]) * (p[1] - out[-2][1])
                                     - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out
    lower, upper = half(pts), half(reversed(pts))
    return lower[:-1] + upper[:-1]


def parse_objects(xml: str, path: str) -> dict:
    """(path, id) -> ('mesh', bbox, outline) or ('parts', [(path, id, matrix)]).
    outline: the convex hull of the mesh seen from above"""
    objects = {}
    current = None
    lo = hi = None
    parts: list = []
    flat: list = []
    for m in _TOKENS.finditer(xml):
        if m.group(1):
            current, lo, hi, parts, flat = m.group(1), None, None, [], []
        elif m.group(2) is not None and current:
            p = (float(m.group(2)), float(m.group(3)), float(m.group(4)))
            flat.append((p[0], p[1]))
            if lo is None or hi is None:
                lo, hi = list(p), list(p)
            else:
                for i in range(3):
                    if p[i] < lo[i]:
                        lo[i] = p[i]
                    elif p[i] > hi[i]:
                        hi[i] = p[i]
        elif m.group(5) is not None and current:
            a = dict(_ATTR.findall(m.group(5)))
            parts.append((a.get("p:path", path).lstrip("/"), a.get("objectid", ""), _matrix(a.get("transform"))))
        elif m.group(6) and current:
            objects[(path, current)] = ("mesh", (lo, hi), hull(flat)) if lo is not None else ("parts", parts)
            current = None
    return objects


def _points(objects, key, matrix, depth=0):
    entry = objects.get(key)
    if entry is None or depth > 5:
        return []
    if entry[0] == "mesh":
        lo, hi = entry[1]
        return [_apply(matrix, c) for c in product(*zip(lo, hi))]
    pts = []
    for path, oid, sub in entry[1]:
        for p in _points(objects, (path, oid), sub, depth + 1):
            pts.append(_apply(matrix, p))
    return pts


def _flat(m) -> bool:
    """True if the matrix only turns about z, so a mesh's outline from above moves with it"""
    return all(abs(m[i]) < 1e-9 for i in (2, 5, 6, 7))


def _compose(inner, outer):
    """the matrix applying inner, then outer"""
    rows = [inner[0:3], inner[3:6], inner[6:9], inner[9:12]]
    out = []
    for r in rows:
        out += [r[0] * outer[0] + r[1] * outer[3] + r[2] * outer[6],
                r[0] * outer[1] + r[1] * outer[4] + r[2] * outer[7],
                r[0] * outer[2] + r[1] * outer[5] + r[2] * outer[8]]
    for i in range(3):
        out[9 + i] += outer[9 + i]
    return out


def _outline(objects, key, matrix, depth=0):
    """2d points whose convex hull covers the object seen from above"""
    entry = objects.get(key)
    if entry is None or depth > 5:
        return []
    if entry[0] == "mesh":
        if _flat(matrix):
            return [_apply(matrix, (x, y, 0.0))[:2] for x, y in entry[2]]
        lo, hi = entry[1]
        return [_apply(matrix, c)[:2] for c in product(*zip(lo, hi))]
    pts = []
    for path, oid, sub in entry[1]:
        pts += _outline(objects, (path, oid), _compose(sub, matrix), depth + 1)
    return pts


def plate_for(plate_of: dict, oid: str, instance: int) -> int | None:
    """the plate an instance is on, or None for one left beside the plates. a project
    that lists no instances at all has everything on plate 1"""
    plate = plate_of.get((oid, str(instance)))
    if plate is None:
        return None if plate_of else 0
    return plate


def _parse_all(model_files: dict[str, str]) -> dict:
    objects = {}
    for path, xml in model_files.items():
        objects.update(parse_objects(xml, path))
    return objects


def _items(model_files: dict[str, str], main_path: str, plate_of: dict, objects: dict | None = None,
           numbered: bool = False):
    """(object id, plate, matrix, corner points) for every build item on a plate;
    numbered: with the item's place among all the build items first"""
    if objects is None:
        objects = _parse_all(model_files)
    seen: dict[str, int] = {}
    for index, m in enumerate(_ITEM.finditer(model_files[main_path])):
        a = dict(_ATTR.findall(m.group(1)))
        oid = a.get("objectid", "")
        instance = seen.get(oid, 0)
        seen[oid] = instance + 1
        matrix = _matrix(a.get("transform"))
        plate = plate_for(plate_of, oid, instance)
        if plate is None:       # beside the plates, where the designer left it
            continue
        pts = _points(objects, (main_path, oid), matrix)
        if pts:
            yield (index, oid, plate, matrix, pts) if numbered else (oid, plate, matrix, pts)


def footprints(model_files: dict[str, str], main_path: str, plate_of: dict, plate_centre,
               box) -> list[tuple[int, list[tuple[float, float]], float]]:
    """(plate, outline, height) of every object: its convex outline seen from above,
    anticlockwise in that plate's bed coordinates"""
    objects = _parse_all(model_files)
    mid_x, mid_y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    found = []
    for oid, plate, matrix, pts in _items(model_files, main_path, plate_of, objects):
        cx, cy = plate_centre(plate)
        flat = _outline(objects, (main_path, oid), matrix) or [p[:2] for p in pts]
        zs = [p[2] for p in pts]
        found.append((plate, hull((x - cx + mid_x, y - cy + mid_y) for x, y in flat), max(zs) - min(zs)))
    return found


_MESH = re.compile(
    r'<object\b[^>]*?\bid="(\d+)"'
    r'|<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"'
    r'|<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"')


class Shadow:
    """the parts of a bed with something above them, in squares a mm across. unlike an
    outline it leaves the hole in a ring free"""

    def __init__(self, box):
        self.x0, self.y0 = box[0], box[1]
        self.columns, self.rows = math.ceil(box[2] - box[0]), math.ceil(box[3] - box[1])
        self.cells = [bytearray(self.columns) for _ in range(self.rows)]
        self._sums: list[list[int]] | None = None

    def _row(self, row: int, lo: int, hi: int) -> None:
        lo, hi = max(lo, 0), min(hi, self.columns - 1)
        if 0 <= row < self.rows and lo <= hi:
            self.cells[row][lo:hi + 1] = b"\1" * (hi + 1 - lo)

    def add(self, points: list[tuple[float, float]], triangles: list[tuple[int, int, int]]) -> None:
        """cover every square a triangle touches. points: in bed coordinates"""
        self._sums = None
        points = [(x - self.x0, y - self.y0) for x, y in points]
        squares = [(math.floor(x), math.floor(y)) for x, y in points]
        for corners in triangles:
            (ax, ay), (bx, by), (cx, cy) = (squares[i] for i in corners)
            lo_x, hi_x = min(ax, bx, cx), max(ax, bx, cx)
            lo_y, hi_y = min(ay, by, cy), max(ay, by, cy)
            if lo_y == hi_y or (hi_x - lo_x <= 1 and hi_y - lo_y <= 1):
                for row in range(lo_y, hi_y + 1):
                    self._row(row, lo_x, hi_x)
                continue
            a, b, c = (points[i] for i in corners)
            for row in range(max(lo_y, 0), min(hi_y, self.rows - 1) + 1):
                # how far the triangle reaches left and right within this row
                reach = []
                for (px, py), (qx, qy) in ((a, b), (b, c), (c, a)):
                    if min(py, qy) > row + 1 or max(py, qy) < row:
                        continue
                    if py == qy:
                        reach += [px, qx]
                        continue
                    for y in (min(max(py, row), row + 1), min(max(qy, row), row + 1)):
                        reach.append(px + (qx - px) * (y - py) / (qy - py))
                if reach:
                    self._row(row, math.floor(min(reach)), math.floor(max(reach)))

    def free(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        """nothing above this rectangle; off the bed counts as free"""
        if self._sums is None:
            self._sums = [[0] * (self.columns + 1)]
            for row in self.cells:
                above, total, line = self._sums[-1], 0, [0]
                for i, cell in enumerate(row, start=1):
                    total += cell
                    line.append(above[i] + total)
                self._sums.append(line)
        left, right = (min(max(v, 0), self.columns) for v in (math.floor(x0 - self.x0), math.ceil(x1 - self.x0)))
        low, high = (min(max(v, 0), self.rows) for v in (math.floor(y0 - self.y0), math.ceil(y1 - self.y0)))
        if left >= right or low >= high:
            return True
        s = self._sums
        return s[high][right] - s[low][right] - s[high][left] + s[low][left] == 0


def _meshes(xml: str, path: str) -> dict:
    """(path, id) -> (points, triangles) of every mesh in a model file"""
    found: dict = {}
    points: list = []
    triangles: list = []
    for m in _MESH.finditer(xml):
        kind = m.lastindex
        if kind == 1:
            points, triangles = found[(path, m.group(1))] = ([], [])
        elif kind == 4:
            points.append((float(m.group(2)), float(m.group(3)), float(m.group(4))))
        else:
            triangles.append((int(m.group(5)), int(m.group(6)), int(m.group(7))))
    return found


def _placed(objects, key, matrix, depth=0):
    """(mesh, where it sits) for every mesh an object is made of"""
    entry = objects.get(key)
    if entry is None or depth > 5:
        return
    if entry[0] == "mesh":
        yield key, matrix
        return
    for path, oid, sub in entry[1]:
        yield from _placed(objects, (path, oid), _compose(sub, matrix), depth + 1)


def shadows(model_files: dict[str, str], main_path: str, plate_of: dict, plate_centre, box) -> dict[int, Shadow]:
    """plate -> what its objects cover, from their real shapes. every triangle is looked
    at, a few seconds for a big model: footprints() is the quick answer"""
    objects = _parse_all(model_files)
    meshes: dict = {}
    for path, xml in model_files.items():
        meshes.update(_meshes(xml, path))
    mid_x, mid_y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    found: dict[int, Shadow] = {}
    for oid, plate, matrix, _ in _items(model_files, main_path, plate_of, objects):
        cx, cy = plate_centre(plate)
        shadow = found.setdefault(plate, Shadow(box))
        for key, m in _placed(objects, (main_path, oid), matrix):
            points, triangles = meshes[key]
            dx, dy = m[9] - cx + mid_x, m[10] - cy + mid_y
            shadow.add([(x * m[0] + y * m[3] + z * m[6] + dx, x * m[1] + y * m[4] + z * m[7] + dy)
                        for x, y, z in points], triangles)
    return found


def check(model_files: dict[str, str], main_path: str, plate_of: dict, plate_centre,
          box, height: float, names: dict[str, str]) -> list[str]:
    """model_files: path -> xml. plate_centre(index) -> (x, y) of that plate's middle.
    an object too big for the printer also gets the scale that would fit it"""
    warnings: list[str] = []
    width, depth = box[2] - box[0], box[3] - box[1]
    half_w, half_d = width / 2, depth / 2
    objects = _parse_all(model_files)
    for oid, plate, matrix, pts in _items(model_files, main_path, plate_of, objects):
        cx, cy = plate_centre(plate)
        xs, ys, zs = zip(*pts)
        over = max(cx - half_w - min(xs), max(xs) - cx - half_w,
                   cy - half_d - min(ys), max(ys) - cy - half_d)
        name = names.get(oid, f"object {oid}")
        before = len(warnings)
        if over > 0.5:
            warnings.append(f"{name} sticks out of plate {plate + 1} by about {over:.0f} mm")
        tall = max(zs) - min(zs)
        if height and tall > height + 0.5:
            warnings.append(f"{name} is {tall:.0f} mm tall, the printer takes {height:.0f} mm")
        if len(warnings) > before:
            flat = _outline(objects, (main_path, oid), matrix) or [p[:2] for p in pts]
            scale = fitting_scale(max(x for x, _ in flat) - min(x for x, _ in flat),
                                  max(y for _, y in flat) - min(y for _, y in flat), tall, width, depth, height)
            if scale is not None:
                warnings[-1] += f"; scale it to {scale}% to fit"
    return warnings


def fitting_scale(w: float, d: float, h: float, bed_w: float, bed_d: float, bed_h: float,
                  room: float = 1.0) -> int | None:
    """the whole percent an object w x d x h needs scaling to, to fit the printer with
    `room` mm to spare; None when it fits as it is (and only hangs off where it's put)"""
    limits = [(bed_w - room) / w if w > bed_w else None, (bed_d - room) / d if d > bed_d else None,
              (bed_h - room) / h if bed_h and h > bed_h else None]
    ratios = [r for r in limits if r is not None]
    if not ratios:
        return None
    smallest = min((bed_w - room) / w if w else 1, (bed_d - room) / d if d else 1,
                   (bed_h - room) / h if bed_h and h else 1)
    return max(1, math.floor(smallest * 100))


def plate_shifts(model_files: dict[str, str], main_path: str, plate_of: dict, plate_centre,
                 box, margin: float = 3.0) -> dict[int, tuple[float, float]]:
    """build item number -> (dx, dy) that brings everything on a plate inside the bed
    together, keeping the designer's layout. a plate whose objects together are too
    big for the bed is left alone"""
    objects = _parse_all(model_files)
    groups: dict[int, list] = {}
    for index, oid, plate, matrix, pts in _items(model_files, main_path, plate_of, objects, numbered=True):
        flat = _outline(objects, (main_path, oid), matrix) or [p[:2] for p in pts]
        groups.setdefault(plate, []).append((index, flat))
    shifts = {}
    for plate, members in groups.items():
        cx, cy = plate_centre(plate)
        xs = [x for _, flat in members for x, _ in flat]
        ys = [y for _, flat in members for _, y in flat]
        # the plate's objects in bed coordinates
        lo_x = min(xs) - cx + (box[0] + box[2]) / 2
        hi_x = max(xs) - cx + (box[0] + box[2]) / 2
        lo_y = min(ys) - cy + (box[1] + box[3]) / 2
        hi_y = max(ys) - cy + (box[1] + box[3]) / 2
        move = []
        for lo, hi, start, end in ((lo_x, hi_x, box[0], box[2]), (lo_y, hi_y, box[1], box[3])):
            slack = (end - start) - (hi - lo)
            if slack < 0:
                break
            edge = min(margin, slack / 2)
            if lo < start:
                move.append(start + edge - lo)
            elif hi > end:
                move.append(end - edge - hi)
            else:
                move.append(0.0)
        if len(move) == 2 and (abs(move[0]) > 1e-6 or abs(move[1]) > 1e-6):
            for index, _ in members:
                shifts[index] = (move[0], move[1])
    return shifts


CELL = 0.25     # mm: objects are compared in squares this big
GAP = 2.0       # mm left around an object that's moved


class _Shapes:
    """the build items' real shapes from above, worked out when asked for"""

    def __init__(self, model_files: dict[str, str], main_path: str, plate_of: dict):
        self.main, self.objects = main_path, _parse_all(model_files)
        self.meshes: dict = {}
        self.files = model_files
        self.items = {index: (oid, plate, matrix, pts) for index, oid, plate, matrix, pts in _items(
            model_files, main_path, plate_of, self.objects, numbered=True)}

    def box(self, index: int) -> tuple[float, float, float, float]:
        xs, ys, _ = zip(*self.items[index][3], strict=True)
        return min(xs), min(ys), max(xs), max(ys)

    def near(self, a: int, b: int) -> bool:
        p, q = self.box(a), self.box(b)
        return (self.items[a][1] == self.items[b][1]
                and p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3])

    def rows(self, index: int, box) -> list[int]:
        """what it covers of box, a number per row with a byte for each square"""
        oid, _, matrix, _ = self.items[index]
        shadow = Shadow([v / CELL for v in box])
        for (path, number), m in _placed(self.objects, (self.main, oid), matrix):
            if (path, number) not in self.meshes:
                self.meshes.update(_meshes(self.files[path], path))
            points, triangles = self.meshes[(path, number)]
            shadow.add([((x * m[0] + y * m[3] + z * m[6] + m[9]) / CELL, (x * m[1] + y * m[4] + z * m[7] + m[10]) / CELL)
                        for x, y, z in points], triangles)
        return [int.from_bytes(row, "little") for row in shadow.cells]

    def cross(self, a: int, b: int) -> bool:
        if not self.near(a, b):
            return False
        p, q = self.box(a), self.box(b)
        both = max(p[0], q[0]), max(p[1], q[1]), min(p[2], q[2]), min(p[3], q[3])
        return any(x & y for x, y in zip(self.rows(a, both), self.rows(b, both), strict=True))


def crossing(model_files: dict[str, str], main_path: str, plate_of: dict, changed: set[str]) -> set[frozenset[str]]:
    """the objects that cover the same bit of bed as one of `changed`, in pairs"""
    shapes = _Shapes(model_files, main_path, plate_of)
    return {frozenset((shapes.items[a][0], shapes.items[b][0])) for a in shapes.items for b in shapes.items
            if a != b and shapes.items[a][0] in changed and shapes.cross(a, b)}


def clear_moves(model_files: dict[str, str], main_path: str, plate_of: dict, plate_centre, box, changed: set[str],
                together: set[frozenset[str]]) -> tuple[dict[int, tuple[float, float]], dict[int, int]]:
    """changed objects that now run into another one, unless they did as designed (together):
    build item number -> the shortest (dx, dy) that takes it clear, and build item number ->
    plate for those with nowhere to go"""
    shapes = _Shapes(model_files, main_path, plate_of)
    items = shapes.items
    moves: dict[int, tuple[float, float]] = {}
    stuck: dict[int, int] = {}
    for _ in range(len(items)):
        options, tried = [], []
        for a in items:
            if items[a][0] not in changed or a in moves or a in stuck:
                continue
            if any(b != a and frozenset((items[a][0], items[b][0])) not in together and shapes.cross(a, b)
                   for b in items):
                tried.append(a)
                if move := _way_out(shapes, a, plate_centre(items[a][1]), box):
                    options.append((math.hypot(*move), a, move))
        if not options:
            if not tried:
                break
            stuck[tried[0]] = items[tried[0]][1]
            continue
        _, a, (dx, dy) = min(options)    # one that moves may clear the other too
        moves[a] = dx, dy
        oid, plate, m, pts = items[a]
        items[a] = (oid, plate, [*m[:9], m[9] + dx, m[10] + dy, m[11]], [(x + dx, y + dy, z) for x, y, z in pts])
    return moves, stuck


def _way_out(shapes: _Shapes, index: int, centre: tuple[float, float], box) -> tuple[float, float] | None:
    """the shortest move to a free part of the bed"""
    half_x, half_y = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
    bed = centre[0] - half_x, centre[1] - half_y, centre[0] + half_x, centre[1] + half_y
    mine = [(i, row) for i, row in enumerate(shapes.rows(index, bed)) if row]
    x0, y0, x1, y1 = shapes.box(index)
    if not mine or x0 < bed[0] or y0 < bed[1] or x1 > bed[2] or y1 > bed[3]:
        return None
    count = math.ceil((bed[3] / CELL) - (bed[1] / CELL))
    taken = [0] * count
    for other, (_, plate, _, _) in shapes.items.items():
        if other != index and plate == shapes.items[index][1]:
            taken = [a | b for a, b in zip(taken, shapes.rows(other, bed), strict=True)]
    gap = round(GAP / CELL)
    wide = []
    for row in taken:
        for step in range(gap):
            row |= row << 8 | row >> 8
        wide.append(row)
    taken = [0] * count
    for i, row in enumerate(wide):
        if row:
            for j in range(max(i - gap, 0), min(i + gap + 1, count)):
                taken[j] |= row
    step = round(1 / CELL)
    reach = math.ceil(max(half_x, half_y) * 2)
    for far in range(1, reach):
        spots = {(round(far * math.cos(k * math.pi / 8)), round(far * math.sin(k * math.pi / 8))) for k in range(16)}
        for dx, dy in sorted(spots, key=lambda s: (math.hypot(*s), s)):
            if x0 + dx < bed[0] or x1 + dx > bed[2] or y0 + dy < bed[1] or y1 + dy > bed[3]:
                continue
            across, up = 8 * step * dx, step * dy
            if not any(0 <= i + up < count and (row << across if across >= 0 else row >> -across) & taken[i + up]
                       for i, row in mine):
                return float(dx), float(dy)
    return None
