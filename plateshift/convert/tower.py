# SPDX-License-Identifier: AGPL-3.0-or-later
"""The prime tower: its size, and where it goes so it misses the objects and stays on the bed."""

from __future__ import annotations

import math

from .common import _as_float, _as_list, _first


def _move_prime_towers(settings: dict, old_box, new_box) -> None:
    tower = _as_float(settings.get("prime_tower_width"), 35.0)
    for key, lo, hi in (("wipe_tower_x", 0, 2), ("wipe_tower_y", 1, 3)):
        values = settings.get(key)
        if not isinstance(values, list):
            continue
        old_lo, old_hi, new_lo, new_hi = old_box[lo], old_box[hi], new_box[lo], new_box[hi]
        moved = []
        for v in values:
            ratio = (_as_float(v) - old_lo) / ((old_hi - old_lo) or 1)
            pos = new_lo + ratio * (new_hi - new_lo)
            pos = min(max(pos, new_lo), max(new_lo, new_hi - tower))
            moved.append(f"{pos:.3f}".rstrip("0").rstrip("."))
        settings[key] = moved


TOWER_GAP = 3.0    # between the tower's brim and an object
TOWER_EDGE = 1.0   # between the brim and the edge of the bed
TOWER_ROOM = 10    # more room than that, where there is some, for a tower put inside an object
TOWER_PARK_INSET = 10.0   # how far inside the tower's corner a pause parks


def _tower_parks(settings: dict, plate_count: int, filaments: int) -> dict[int, tuple[float, float]]:
    """plate -> a spot over its prime tower, for pauses to park at. none without a tower
    (one toolhead printers just use the plain pause; the K1 Max one is clean)"""
    if not _has_prime_tower(settings, filaments):
        return {}
    xs, ys = _as_list(settings.get("wipe_tower_x")), _as_list(settings.get("wipe_tower_y"))
    if not xs or not ys:
        return {}
    inset = min(TOWER_PARK_INSET, _as_float(settings.get("prime_tower_width"), 35.0) / 2)
    return {plate: (_as_float(xs[min(plate, len(xs) - 1)]) + inset,
                    _as_float(ys[min(plate, len(ys) - 1)]) + inset) for plate in range(plate_count)}


def _has_prime_tower(settings: dict, filaments: int) -> bool:
    return filaments >= 2 and str(settings.get("enable_prime_tower", "1")) not in ("0", "false")


# slicers make tall prime towers deeper so they don't topple: (height, depth) mm
TOWER_DEPTH_BY_HEIGHT = ((5.0, 5.0), (100.0, 20.0), (250.0, 40.0), (350.0, 60.0))
ORCA_FLUSH = 280.0   # orca's flush volume when a profile has none


def _depth_for_height(height: float) -> float:
    points = TOWER_DEPTH_BY_HEIGHT
    if height <= points[0][0]:
        return points[0][1]
    for (h0, d0), (h1, d1) in zip(points, points[1:]):
        if height < h1:
            return d0 + (height - h0) / (h1 - h0) * (d1 - d0)
    return points[-1][1]


def _setting_at(settings: dict, key: str, index: int, default: float) -> float:
    values = _as_list(settings.get(key))
    return _as_float(values[min(index, len(values) - 1)], default) if values else default


def _on(value) -> bool:
    return str(_first(value)).strip().lower() not in ("0", "false", "", "none")


def _rib_side(width: float, depth: float, rib_width: float, extra_rib: float, height: float) -> float:
    """the square a rib walled tower covers: the ribs run along the diagonals, and a
    tower too small to stand up gets longer ribs, not a bigger body"""
    if width <= 0 or depth <= 0:
        return 0.0
    diagonal = math.hypot(width, depth)
    ribs = diagonal
    if depth < _depth_for_height(height):
        ribs = max(ribs, _depth_for_height(height) * math.sqrt(2))
    ribs = max(diagonal, ribs + extra_rib)
    rib = min(rib_width, min(width, depth) / 2)
    return max(width, depth) + 2 * ((ribs - diagonal) / 2 + rib / 2) / math.sqrt(2)


def _blocks_depth(purges: list[tuple[float, int]], width: float, layer: float, nozzle: float,
                  spacing: float) -> float:
    """depth of a bambu style tower (flashforge uses these) for a layer purging every
    filament but the first. purges: (volume, adhesion group) per filament"""
    line = nozzle * 1.25
    length = width - 2 * line
    if not purges or length <= 0:
        return 0.0
    area = layer * (line - layer * (1 - math.pi / 4))
    gap = line * spacing
    blocks: dict[int, list] = {}
    for volume, group in purges:
        depth = math.ceil(volume / area / length) * gap
        block = blocks.setdefault(group, [0.0, depth, 0])
        block[0] += depth
        block[1] = min(block[1], depth)
        block[2] += 1
    return line + sum(total - (least if count == len(purges) else 0) for total, least, count in blocks.values())


def _tower_size(settings: dict, filaments: int, height: float = 0.0) -> tuple[float, float, float]:
    """(width, depth, brim) of the prime tower, worked out the way orca does before it
    slices (WipeTowerEstimate.cpp). filaments: the most printed on one layer; height:
    where the last colour change is. the tower starts at wipe_tower_x/y and its brim
    goes all round. flash studio's towers came within a mm of this"""
    filaments = max(filaments, 2)
    layer = _as_float(settings.get("layer_height"), 0.2) or 0.2
    first = _as_float(settings.get("initial_layer_print_height"), 0.0)
    if first > 0:
        layer = min(layer, first)
    layer = max(layer, 0.05)
    # flashforge's towers are bambu's kind (type1), orca's own are type2
    type1 = str(_first(settings.get("wipe_tower_type")) or "type2") == "type1"
    width = _as_float(settings.get("prime_tower_width"), 60.0)
    prime = _as_float(settings.get("prime_volume"), 45.0)
    spacing = _as_float(settings.get("prime_tower_infill_gap" if type1 else "wipe_tower_extra_spacing"),
                        150.0 if type1 else 100.0) / 100
    rib_width = _as_float(settings.get("wipe_tower_rib_width"), 8.0)
    extra_rib = _as_float(settings.get("wipe_tower_extra_rib_length"), 0.0)
    nozzle = _as_float(settings.get("nozzle_diameter"), 0.4) or 0.4
    ribs = str(_first(settings.get("wipe_tower_wall_type")) or "rib") == "rib"
    line = nozzle * 1.25
    purge = max([prime] + [_setting_at(settings, "filament_minimal_purge_on_wipe_tower", i, 0.0)
                           for i in range(filaments)])
    volume = purge * (filaments - 1)
    semm = _on(settings.get("purge_in_prime_tower")) and _on(settings.get("single_extruder_multi_material"))
    if semm:
        # one nozzle fed by a filament changer flushes the old colour out into the tower
        flushes = [_as_float(v, 0.0) for v in _as_list(settings.get("flush_volumes_matrix"))]
        size = math.isqrt(len(flushes))
        rows = [flushes[i * size:(i + 1) * size] for i in range(size)] if size and size * size == len(flushes) else []
        worst = sum(max(r) for r in rows) / len(rows) if rows else ORCA_FLUSH
        volume = worst * _as_float(settings.get("flush_multiplier"), 1.0) * filaments * 0.6
    purges = [(15.0 if str(_first(settings.get("prime_volume_mode"))) == "saving"
               else _setting_at(settings, "filament_prime_volume", i, prime),
               int(_setting_at(settings, "filament_adhesiveness_category", i, 0)))
              for i in range(filaments)] if type1 else []
    if ribs:
        if purges:
            square = math.ceil(math.sqrt(_blocks_depth(purges, width, layer, nozzle, spacing) * width) / line) * line
            side = _rib_side(square, _blocks_depth(purges, square, layer, nozzle, spacing), rib_width,
                             extra_rib, height)
        else:
            square = math.sqrt(volume / layer * spacing)
            side = _rib_side(square, square, rib_width, extra_rib, height)
        tower_width = depth = side
    else:
        if type1:
            depth = max(_depth_for_height(height) + line, _blocks_depth(purges, width, layer, nozzle, spacing))
        else:
            depth = volume / (layer * width) * spacing
            if not semm:   # orca's own toolchanger towers come out deeper than its estimate
                depth = _type2_depth(settings, filaments, prime, width, layer, line, spacing)
            depth = max(_depth_for_height(height), depth)
        tower_width = width
    brim = _as_float(settings.get("prime_tower_brim_width"), 3.0)
    if brim < 0:   # automatic: wider for taller towers
        brim = min(height, 100.0) / 100 * 8
    loop = line - (first if first > 0 else layer) * (1 - math.pi / 4)
    if brim > 0 and loop > 0:   # whole loops
        brim = int((brim + loop / 2) / loop) * loop + (loop / 2 if type1 else 0)
    return tower_width, depth, max(brim, 0.0)


def _type2_depth(settings: dict, filaments: int, prime: float, width: float, layer: float,
                 line: float, spacing: float) -> float:
    """the depth orca's own tower (WipeTower2) really takes on a toolchanger: per change,
    whole rows of purge across the tower inside its walls, a row of ramming when the
    filament rams, then a wall. its estimate before slicing leaves out the rows and the
    ramming, and a tower placed by it can end up off the bed. each change purges the new
    filament's own prime volume; which filaments change on the busiest layer isn't known,
    so the biggest ones"""
    inner = max(width - 3 * line, line)

    def rows(volume: float, line_width: float) -> int:
        length = volume / (layer * (line_width - layer * (1 - math.pi / 4)))
        return int(max(length, 0.0) / inner) + 1

    def change(i: int) -> float:
        purge = (15.0 if str(_first(settings.get("prime_volume_mode"))) == "saving"
                 else _setting_at(settings, "filament_prime_volume", i, prime))
        depth = rows(purge, line) * line * spacing
        ram = _setting_at(settings, "filament_multitool_ramming_volume", i, 0.0)
        if (_on(_as_list(settings.get("filament_multitool_ramming"))[i:i + 1] or "0") and ram > 0
                and _setting_at(settings, "filament_multitool_ramming_flow", i, 0.0) > 0):
            depth += rows(ram, 2 * line) * 2 * line * spacing
        return depth

    count = max(len(_as_list(settings.get("filament_colour"))), filaments)
    changes = sorted((change(i) for i in range(count)), reverse=True)[:filaments - 1]
    # a line more than orca's own wall, as its purges don't always end on a row
    return sum(changes) + 2 * line


def tower_needs(plate_spans: dict[int, dict]) -> dict[int, tuple[int, float]]:
    """plate -> (most filaments printed on one layer, height of the last colour
    change), from heights.spans. the slicer sizes the tower for its busiest layer and
    stops it after the last change"""
    found = {}
    for plate, spans in plate_spans.items():
        if len(spans) < 2:
            continue
        cuts = sorted({v for span in spans.values() for v in (span.low, span.high)})
        # at each height and between them: a colour painted on a flat face (the bottom
        # of a model printed face down) has no height at all, yet prints a layer
        heights_ = cuts + [(a + b) / 2 for a, b in zip(cuts, cuts[1:])]
        busiest = max((sum(1 for span in spans.values() if span.low - 1e-6 <= z <= span.high + 1e-6)
                       for z in heights_), default=1)
        highs = sorted((span.high for span in spans.values()), reverse=True)
        found[plate] = (max(busiest, 2), max(highs[1], max(span.low for span in spans.values())))
    return found


def _clear_prime_towers(settings: dict, box, objects, filaments: int,
                        needs: dict[int, tuple[int, float]] | None = None, shade=None) -> list[int]:
    """move any plate's prime tower that sits on an object, or off the bed, to the
    nearest clear spot. objects: (plate, outline, height), the outline being the
    object's convex outline from above, anticlockwise in bed coordinates. a smaller bed
    squeezes objects together, and the slicer refuses a tower that runs into one. shade:
    plate -> its fit.Shadow, asked only when the outlines leave no room, for a spot
    inside an object. returns the plates with no room for a tower"""
    if not _has_prime_tower(settings, filaments):
        return []
    xs, ys = _as_list(settings.get("wipe_tower_x")), _as_list(settings.get("wipe_tower_y"))
    if not xs or not ys:
        return []
    x0, y0, x1, y1 = box
    crowded = []
    for plate in range(max(len(xs), len(ys))):
        outlines = [b for p, b, _ in objects if p == plate]
        height = max((h for p, _, h in objects if p == plate), default=0.0)
        # without the colours' heights: every filament on one layer, up to the top
        busiest, height = (needs or {}).get(plate, (filaments, height))
        width, depth, brim = _tower_size(settings, min(busiest, filaments), height)
        pad, edge = brim + TOWER_GAP, brim + TOWER_EDGE
        lo_x, hi_x = x0 + edge, x1 - width - edge
        lo_y, hi_y = y0 + edge, y1 - depth - edge

        def clear(x, y):
            # positions are stored rounded, so allow a hair over the edge
            return lo_x - 0.01 <= x <= hi_x + 0.01 and lo_y - 0.01 <= y <= hi_y + 0.01 and not any(
                _overlaps((x - pad, y - pad, x + width + pad, y + depth + pad), b) for b in outlines)

        x, y = _as_float(xs[min(plate, len(xs) - 1)]), _as_float(ys[min(plate, len(ys) - 1)])
        if clear(x, y):
            continue
        spots = [(abs(cx - x) + abs(cy - y), cx, cy) for cx in _steps(lo_x, hi_x) for cy in _steps(lo_y, hi_y)
                 if clear(cx, cy)]
        shadow = shade(plate) if shade is not None and not spots else None
        if shadow is not None:
            spots = _spots_inside(shadow, (x, y), (lo_x, hi_x, lo_y, hi_y), (width, depth), pad)
        if not spots:
            crowded.append(plate)
            continue
        _, x, y = min(spots)
        xs += [xs[-1]] * (plate + 1 - len(xs))
        ys += [ys[-1]] * (plate + 1 - len(ys))
        xs[plate], ys[plate] = _mm(x), _mm(y)
    settings["wipe_tower_x"], settings["wipe_tower_y"] = xs, ys
    return crowded


def _spots_inside(shadow, wanted, limits, size, pad: float) -> list[tuple[float, float, float]]:
    """(distance from where it was wanted, x, y) of the spots with the most room round the
    tower. room, as the slicers don't agree on its size: orca printed a 4 colour tower
    10 mm wider than flash studio does with the same settings"""
    (x, y), (lo_x, hi_x, lo_y, hi_y), (width, depth) = wanted, limits, size

    def spots(room):
        reach = pad + room
        return [(abs(cx - x) + abs(cy - y), cx, cy)
                for cx in _steps(lo_x + room, hi_x - room, 1) for cy in _steps(lo_y + room, hi_y - room, 1)
                if shadow.free(cx - reach, cy - reach, cx + width + reach, cy + depth + reach)]
    return next((found for room in range(TOWER_ROOM, -1, -1) if (found := spots(room))), [])


def _overlaps(rect, outline) -> bool:
    """does the rectangle (x0, y0, x1, y1) overlap the anticlockwise convex outline"""
    if not outline:
        return False
    x0, y0, x1, y1 = rect
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    if max(xs) <= x0 or min(xs) >= x1 or max(ys) <= y0 or min(ys) >= y1:
        return False
    if len(outline) < 3:
        return True
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1]):
        # every corner outside this edge: the edge's line separates them
        if all((bx - ax) * (cy - ay) - (by - ay) * (cx - ax) <= 0 for cx, cy in corners):
            return False
    return True


def _steps(lo: float, hi: float, step: float = 5) -> list[float]:
    if hi < lo:
        return []
    n = max(1, int((hi - lo) // step))
    return [lo + (hi - lo) * i / n for i in range(n + 1)]


def _mm(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _fit_prime_towers(settings: dict, box, plate_count: int, filaments: int) -> None:
    """keep every plate's prime tower on the bed. a position chosen for a bambu
    tower can push a bigger multi-toolhead tower off the edge, and with no
    position at all orca's default (15, 220) is too far back on a 256 mm bed"""
    if not _has_prime_tower(settings, filaments):
        return
    width, depth, brim = _tower_size(settings, filaments)
    margin = TOWER_EDGE
    x0, y0, x1, y1 = box
    xs = _as_list(settings.get("wipe_tower_x")) or ["15"]
    ys = _as_list(settings.get("wipe_tower_y")) or ["220"]
    count = max(len(xs), len(ys), plate_count)

    def clamp(v, lo, hi):
        return f"{min(max(v, lo), max(lo, hi)):.3f}".rstrip("0").rstrip(".")
    settings["wipe_tower_x"] = [clamp(_as_float(xs[min(i, len(xs) - 1)], 15.0), x0 + brim + margin,
                                      x1 - width - brim - margin) for i in range(count)]
    settings["wipe_tower_y"] = [clamp(_as_float(ys[min(i, len(ys) - 1)], 220.0), y0 + brim + margin,
                                      y1 - depth - brim - margin) for i in range(count)]
