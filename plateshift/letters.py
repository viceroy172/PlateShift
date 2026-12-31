# SPDX-License-Identifier: AGPL-3.0-or-later
"""Solid letters: a line of text in a font as one closed shape, the way the slicers' own
text tools make it.

Letters of a joined-up font overlap; their outlines are merged first, on a whole-number
grid so that nothing depends on rounding, then filled with triangles and given a depth."""

from __future__ import annotations

import math
from collections import defaultdict

from .fonts import Font

GRID = 32   # steps per font unit
Point = tuple[int, int]
Loop = list[Point]


class LettersError(Exception):
    """text that couldn't be made into a clean solid"""


def place(font: Font, text: str, gap: int = 0, line_gap: int = 0, horizontal: str = "center",
          vertical: str = "middle") -> list[Loop]:
    """the outlines of every letter, laid out as Bambu Studio and OrcaSlicer do: letters
    by their own widths (no kerning), lines apart by the font's line height"""
    lines = text.split("\n")
    height = font.line_height + line_gap
    rows: list[list[list[tuple[float, float]]]] = []
    for n, line in enumerate(lines):
        x, row = 0, []
        for c in line:
            for contour in font.outline(c):
                row.append([(px + x, py - n * height) for px, py in contour])
            x += font.advance(c) + gap
        rows.append(row)
    down = {"top": 0.0, "bottom": float(len(lines) - 1)}.get(vertical, (len(lines) - 1) / 2) * height

    def width(row):
        xs = [p[0] for contour in row for p in contour]
        return (min(xs), max(xs)) if xs else (0.0, 0.0)
    spans = [width(r) for r in rows]
    low, high = min(s[0] for s in spans), max(s[1] for s in spans)
    out = []
    for row, (left, right) in zip(rows, spans, strict=True):
        spare = (high - low) - (right - left)
        shift = {"left": 0.0, "right": -high + spare}.get(horizontal, -(low + high) / 2 + spare / 2)
        for contour in row:
            loop: Loop = []
            for px, py in contour:
                p = (round((px + shift) * GRID), round((py + down) * GRID))
                if not loop or loop[-1] != p:
                    loop.append(p)
            while len(loop) > 1 and loop[0] == loop[-1]:
                loop.pop()
            if len(loop) > 2:
                out.append(loop)
    return out


def _cross(o: Point, a: Point, b: Point) -> int:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def area(loop: Loop) -> float:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, loop[1:] + loop[:1], strict=True)) / 2


def _on(a: Point, b: Point, p: Point) -> bool:
    """p is on the line a-b, not at its ends"""
    return (p not in (a, b) and _cross(a, b, p) == 0 and min(a[0], b[0]) <= p[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= p[1] <= max(a[1], b[1]))


def _split(segments: list[tuple[Point, Point]]) -> list[tuple[Point, Point]]:
    """cut every line where another crosses or touches it"""
    for _ in range(12):
        cuts: dict[int, set[Point]] = defaultdict(set)
        order = sorted(range(len(segments)), key=lambda i: min(segments[i][0][0], segments[i][1][0]))
        active: list[int] = []
        for i in order:
            a, b = segments[i]
            left, low, high = min(a[0], b[0]), min(a[1], b[1]), max(a[1], b[1])
            active = [j for j in active if max(segments[j][0][0], segments[j][1][0]) >= left]
            for j in active:
                c, d = segments[j]
                if max(c[1], d[1]) < low or min(c[1], d[1]) > high:
                    continue
                s1, s2, s3, s4 = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
                if ((s1 > 0) != (s2 > 0)) and s1 and s2 and ((s3 > 0) != (s4 > 0)) and s3 and s4:
                    p = (a[0] + round((b[0] - a[0]) * s3 / (s3 - s4)), a[1] + round((b[1] - a[1]) * s3 / (s3 - s4)))
                    for k, ends in ((i, (a, b)), (j, (c, d))):
                        if p not in ends:
                            cuts[k].add(p)
                    continue
                for k, x, y, points in ((i, a, b, (c, d)), (j, c, d, (a, b))):
                    for p in points:
                        if _on(x, y, p):
                            cuts[k].add(p)
            active.append(i)
        if not cuts:
            return segments
        out = []
        for i, (a, b) in enumerate(segments):
            stops = [a, *sorted(cuts.get(i, ()), key=lambda p, a=a: (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2), b]
            out += [(p, q) for p, q in zip(stops, stops[1:], strict=False) if p != q]
        segments = out
    raise LettersError("the letters' outlines are too tangled to join")


def merge(loops: list[Loop]) -> list[Loop]:
    """the outline of everything inside any of the loops: solid to the left of each line,
    so outer edges go anticlockwise and holes clockwise"""
    segments = _split([(a, b) for loop in loops for a, b in zip(loop, loop[1:] + loop[:1], strict=True)])
    net: dict[tuple[Point, Point], int] = defaultdict(int)   # lines on top of each other, once
    for a, b in segments:
        if a < b:
            net[a, b] += 1
        else:
            net[b, a] -= 1
    lines = [(a, b, n) for (a, b), n in net.items() if n]
    if not lines:
        return []
    # how many times the outlines go round a point: count the lines to one side of it
    band = max(1, (max(max(a[1], b[1]) for a, b, _ in lines) - min(min(a[1], b[1]) for a, b, _ in lines)) // 64)
    rows: dict[int, list] = defaultdict(list)
    columns: dict[int, list] = defaultdict(list)
    for line in lines:
        a, b, _ = line
        for r in range(min(a[1], b[1]) // band, max(a[1], b[1]) // band + 1):
            rows[r].append(line)
        for c in range(min(a[0], b[0]) // band, max(a[0], b[0]) // band + 1):
            columns[c].append(line)

    def beyond(a: Point, b: Point, flat: bool) -> int:
        """times round the point just right of the middle of a-b (just above it, if a-b is level)"""
        u, v = (1, 0) if flat else (0, 1)
        mu, mv = a[u] + b[u], a[v] + b[v]        # the middle, doubled
        total = 0
        for c, d, n in (columns if flat else rows)[mv // 2 // band]:
            if (c is a and d is b) or (c == a and d == b) or (2 * c[v] <= mv) == (2 * d[v] <= mv):
                continue
            # where the line passes the middle's level: right of it?
            side = (2 * c[u] - mu) * (d[v] - c[v]) + (mv - 2 * c[v]) * (d[u] - c[u])
            if (side > 0) == (d[v] > c[v]) and side:
                total += n if (d[v] > c[v]) != flat else -n
        return total

    kept: dict[Point, list[Point]] = defaultdict(list)
    for a, b, n in lines:
        flat = a[1] == b[1]
        far = beyond(a, b, flat)
        up = b[1] > a[1]
        # crossing the line changes the count by n, one way or the other
        near = far + (n if flat or up else -n) * (-1 if flat else 1)
        if (far == 0) == (near == 0):
            continue
        if flat:   # far is above; a is left of b, so above is to the left of a -> b
            forward = far != 0
        else:      # far is right; going up, right isn't the left-hand side
            forward = (near != 0) if up else (far != 0)
        if forward:
            kept[a].append(b)
        else:
            kept[b].append(a)

    out: list[Loop] = []
    for start in list(kept):
        while kept[start]:
            loop, here, before = [start], kept[start].pop(), start
            while here != start or _continues(kept, loop, before, here):
                loop.append(here)
                following = kept.get(here)
                if not following:
                    raise LettersError("a letter's outline doesn't close")
                turns = [(_clockwise(here, before, p), p) for p in following]
                nxt = min(turns)[1]
                following.remove(nxt)
                before, here = here, nxt
                if len(loop) > 200_000:
                    raise LettersError("a letter's outline doesn't close")
            loop = _straightened(loop)
            if len(loop) > 2 and area(loop):
                out.append(loop)
    return out


def _continues(kept, loop: Loop, before: Point, here: Point) -> bool:
    """back at the start of a loop, but the solid carries on round another way: two shapes
    touch in this point"""
    options = kept.get(here)
    if not options:
        return False
    first = loop[1] if len(loop) > 1 else None
    return first is not None and min([*options, first], key=lambda p: _clockwise(here, before, p)) != first


def _clockwise(at: Point, start: Point, p: Point) -> float:
    """how far to turn clockwise at `at`, from facing `start` to facing `p`"""
    turn = (math.atan2(start[1] - at[1], start[0] - at[0]) - math.atan2(p[1] - at[1], p[0] - at[0])) % math.tau
    return turn or math.tau


def _straightened(loop: Loop) -> Loop:
    """without the points in the middle of a straight line"""
    out: Loop = []
    n = len(loop)
    for i, p in enumerate(loop):
        a, b = (out[-1] if out else loop[-1]), loop[(i + 1) % n]
        if _cross(a, p, b) or (p[0] - a[0]) * (b[0] - p[0]) + (p[1] - a[1]) * (b[1] - p[1]) < 0:
            out.append(p)
    return out


def _inside(p: tuple[float, float], loop: Loop) -> bool:
    found = False
    for (x1, y1), (x2, y2) in zip(loop, loop[1:] + loop[:1], strict=True):
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            found = not found
    return found


Ring = list[tuple[Point, int]]   # points with their numbers


def _bridge(outer: Ring, hole: Ring) -> Ring:
    """one ring round both, by a cut from the hole's rightmost point to a corner it can see"""
    h = max(range(len(hole)), key=lambda i: hole[i][0])
    p = hole[h][0]
    best, corner = math.inf, None
    n = len(outer)
    for i in range(n):
        a, b = outer[i][0], outer[(i + 1) % n][0]
        if a[1] <= p[1] <= b[1] and a[1] != b[1]:   # solid on the left: these face the hole
            x = a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if p[0] <= x < best:
                best = x
                corner = i if a[0] > b[0] else (i + 1) % n
                if x in (a[0], b[0]) and p[1] in (a[1], b[1]):
                    corner = i if p[1] == a[1] else (i + 1) % n
    if corner is None:
        raise LettersError("a letter's hole is outside it")
    m, q = (best, p[1]), outer[corner][0]
    if q[1] != p[1]:
        # corners inside the triangle hide the one found: take the nearest to level
        tightest = math.inf
        for i in range(n):
            r = outer[i][0]
            if r == q or r[0] < p[0] or _cross(outer[i - 1][0], r, outer[(i + 1) % n][0]) > 0:
                continue
            tri = (p, m, q) if q[1] > p[1] else (p, q, m)
            if all((v[0] - u[0]) * (r[1] - u[1]) - (v[1] - u[1]) * (r[0] - u[0]) >= 0
                   for u, v in zip(tri, tri[1:] + tri[:1], strict=True)):
                slope = abs(r[1] - p[1]) / max(r[0] - p[0], 1e-9)
                if slope < tightest or (slope == tightest and r[0] < outer[corner][0][0]):
                    tightest, corner = slope, i
        # a corner the outline passes twice: the pass that can see the hole
        q = outer[corner][0]
    same = [i for i in range(n) if outer[i][0] == q]
    if len(same) > 1:
        corner = next((i for i in same if _sees(outer[i - 1][0], q, outer[(i + 1) % n][0], p)), corner)
    return outer[:corner + 1] + hole[h:] + hole[:h + 1] + outer[corner:]


def _sees(before: Point, at: Point, after: Point, p: Point) -> bool:
    if _cross(before, at, after) > 0:
        return _cross(before, at, p) >= 0 and _cross(at, after, p) >= 0
    return not (_cross(before, at, p) < 0 and _cross(at, after, p) < 0)


def _fill(ring: Ring) -> list[tuple[int, int, int]]:
    """triangles by cutting off one corner at a time"""
    n = len(ring)
    before, after = [*range(-1, n - 1)], [*range(1, n), 0]
    before[0] = n - 1
    at = [p for p, _ in ring]
    dented = {i for i in range(n) if _cross(at[before[i]], at[i], at[after[i]]) <= 0}
    out = []
    i, left, tried = 0, n, 0
    while left > 3:
        a, b = before[i], after[i]
        pa, p, pb = at[a], at[i], at[b]
        turn = _cross(pa, p, pb)
        ear = turn > 0
        if ear:
            x0, x1 = min(pa[0], p[0], pb[0]), max(pa[0], p[0], pb[0])
            y0, y1 = min(pa[1], p[1], pb[1]), max(pa[1], p[1], pb[1])
            for j in dented:
                q = at[j]
                if (x0 <= q[0] <= x1 and y0 <= q[1] <= y1 and q not in (pa, p, pb)
                        and _cross(pa, p, q) >= 0 and _cross(p, pb, q) >= 0 and _cross(pb, pa, q) >= 0):
                    ear = False
                    break
        if ear or (turn == 0 and tried > left):
            out.append((ring[a][1], ring[i][1], ring[b][1]))
            after[a], before[b] = b, a
            dented.discard(i)
            for k in (a, b):
                if _cross(at[before[k]], at[k], at[after[k]]) > 0:
                    dented.discard(k)
                else:
                    dented.add(k)
            left -= 1
            tried = 0
            i = after[b]   # not the neighbour: fewer slivers
            continue
        i = b
        tried += 1
        if tried > 2 * left + 2:
            raise LettersError("a letter couldn't be filled")
    out.append((ring[before[i]][1], ring[i][1], ring[after[i]][1]))
    return out


Solid = tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]


def solid(loops: list[Loop], z: tuple[float, float] = (0.0, 1.0)) -> Solid:
    """(corners in grid steps, triangles) of merged outlines, from z[0] up to z[1].
    LettersError unless it's closed: a slicer never gets a broken shape"""
    outers = [loop for loop in loops if area(loop) > 0]
    holes: dict[int, list[Loop]] = defaultdict(list)
    for hole in (loop for loop in loops if area(loop) < 0):
        # just to the left of an edge is solid: the shape the hole is in
        (x1, y1), (x2, y2) = max(zip(hole, hole[1:] + hole[:1], strict=True),
                                 key=lambda e: math.dist(*e))
        length = math.dist((x1, y1), (x2, y2))
        p = ((x1 + x2) / 2 - (y2 - y1) / length * 0.01, (y1 + y2) / 2 + (x2 - x1) / length * 0.01)
        owner = [i for i, o in enumerate(outers) if _inside(p, o)]
        if not owner:
            raise LettersError("a letter's hole is outside it")
        holes[min(owner, key=lambda i: area(outers[i]))].append(hole)

    flat: list[Point] = []
    caps: list[tuple[int, int, int]] = []
    walls: list[tuple[int, int]] = []
    for i, outer in enumerate(outers):
        rings: list[Ring] = []
        for loop in (outer, *holes[i]):
            first = len(flat)
            flat += loop
            ring = [(p, first + k) for k, p in enumerate(loop)]
            rings.append(ring)
            walls += [(first + k, first + (k + 1) % len(loop)) for k in range(len(loop))]
        ring = rings[0]
        for hole_ring in sorted(rings[1:], key=lambda r: -max(p[0][0] for p in r)):
            ring = _bridge(ring, hole_ring)
        caps += _fill(ring)
    n = len(flat)
    corners = [(float(x), float(y), h) for h in z for x, y in flat]
    triangles = [(c, b, a) for a, b, c in caps] + [(a + n, b + n, c + n) for a, b, c in caps]
    for a, b in walls:
        triangles += [(a, b, b + n), (a, b + n, a + n)]
    _check(flat, caps, triangles, sum(area(loop) for loop in loops))
    return corners, triangles


def _check(flat, caps, triangles, expected: float) -> None:
    edges: dict[tuple[int, int], int] = defaultdict(int)
    for a, b, c in triangles:
        for e in ((a, b), (b, c), (c, a)):
            edges[e] += 1
    if any(n != edges.get((b, a), 0) for (a, b), n in list(edges.items())):
        raise LettersError("the letters didn't close up")
    filled = sum(_cross(flat[a], flat[b], flat[c]) for a, b, c in caps) / 2
    if abs(filled - expected) > 1e-6 * abs(expected) + 1:
        raise LettersError("the letters didn't fill properly")
