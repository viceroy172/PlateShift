# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mixed colours: filaments printed alternately, layer by layer, to show another colour."""

from __future__ import annotations

import math
import re

from .. import heights
from .common import Mix, Plan, SourceFilament, _as_list, _first

# bambu studio 2.9 and orcaslicer 2.5 keep a mixed colour as a filament slot of its own
MIX_LISTS = ("filament_is_mixed", "filament_mixed_components", "filament_mixed_sublayer_ratios",
             "filament_mixed_gradient", "filament_mixed_gradient_curve",
             "filament_mixed_gradient_per_part", "filament_mixed_gradient_range")


def source_mixes(settings: dict) -> dict[int, tuple[tuple[int, float], ...]]:
    """filament -> the (filament, share) pairs it's mixed from"""
    flags = [str(v) for v in _as_list(settings.get("filament_is_mixed"))]
    parts = _as_list(settings.get("filament_mixed_components"))
    ratios = _as_list(settings.get("filament_mixed_sublayer_ratios"))
    found = {}
    for i, flag in enumerate(flags):
        if flag != "1" or i >= len(parts):
            continue
        ids = [int(n) for n in re.findall(r"\d+", str(parts[i]))]
        shares = [float(r) for r in re.findall(r"\d+(?:\.\d*)?", str(ratios[i]))] if i < len(ratios) else []
        if len(shares) != len(ids) or sum(shares) <= 0:
            shares = [1.0] * len(ids)
        pairs: dict[int, float] = {}
        for n, share in zip(ids, shares):
            # only real filaments; a mix of mixes isn't something the slicers make
            if share > 0 and 1 <= n <= len(flags) and flags[n - 1] != "1":
                pairs[n] = pairs.get(n, 0.0) + share
        total = sum(pairs.values())
        if pairs:
            found[i + 1] = tuple((n, share / total) for n, share in pairs.items())
    return found


def _mixes_used(filaments: list[SourceFilament]) -> bool:
    return any(f.mix and f.used for f in filaments)


def plan_mixes(plan: Plan) -> tuple[dict[int, int], list[Mix]]:
    """the filament number each used mixed colour is painted with in the new file,
    and the mixes it defines, numbered after the toolheads. a mix whose filaments
    ended up sharing a toolhead is just that toolhead; the same mix twice is one"""
    head = {f.index: h for f, h in zip(plan.filaments, plan.merge, strict=True) if not f.mix}
    count = max(plan.merge)
    numbers: dict[int, int] = {}
    mixes: dict[tuple, Mix] = {}
    for f in plan.filaments:
        if not (f.mix and f.used):
            continue
        shares: dict[int, float] = {}
        for n, share in f.mix:
            if head.get(n):
                shares[head[n]] = shares.get(head[n], 0.0) + share
        if len(shares) < 2:
            continue
        parts = tuple(zip(shares, _percentages(list(shares.values()))))
        mix = mixes.get(parts)
        if mix is None:
            mix = mixes[parts] = Mix(count + len(mixes) + 1, parts, f.colour)
        mix.sources.append(f.index)
        numbers[f.index] = mix.number
    return numbers, list(mixes.values())


def _percentages(shares: list[float]) -> list[int]:
    """whole percentages adding up to 100, none of them 0"""
    total = sum(shares)
    exact = [100 * s / total for s in shares]
    out = [math.floor(e) for e in exact]
    for i in sorted(range(len(exact)), key=lambda i: out[i] - exact[i])[:100 - sum(out)]:
        out[i] += 1
    for i, v in enumerate(out):
        if v == 0:
            big = out.index(max(out))
            out[big] -= 1
            out[i] = 1
    return out


def _mix_rows(mixes: list[Mix], toolheads: int) -> str:
    """flash studio's (and creality print's) mixed_filament_definitions: a row per mix
    (a,b,enabled,custom,percent of b, then tagged extras), its filament number following
    the order. the slicer adds a mix of every pair of toolheads itself unless they're
    listed, so they're listed after ours as deleted"""
    rows, uid = [], 0

    def row(a, b, enabled, custom, mix_b, ids="", weights="", mode=2, deleted=0):
        nonlocal uid
        uid += 1
        rows.append(f"{a},{b},{enabled},{custom},{mix_b},0,g{ids},w{weights},m{mode},d{deleted},"
                    f"o{1 - custom},u{uid},c,p0,e0,i0")

    for m in mixes:
        (a, pa), (b, pb), *more = m.parts
        mix_b = round(100 * pb / (pa + pb))
        if more:   # three or more: a layer of each in turn, by weight
            row(a, b, 1, 1, mix_b, "".join(str(t) for t, _ in m.parts),
                "/".join(str(p) for _, p in m.parts), mode=0)
        else:
            row(a, b, 1, 1, mix_b)
    for a in range(1, toolheads + 1):
        for b in range(a + 1, toolheads + 1):
            row(a, b, 0, 0, 50, deleted=1)
    return ";".join(rows)


def _write_mixes(out: dict, src: dict, mixes: list[Mix], slicer: str, toolheads: int) -> None:
    """the new file's mixed colours, in the form `slicer` reads"""
    for key in MIX_LISTS:
        out.pop(key, None)
    if not mixes:
        return
    if slicer == "OrcaSlicer":
        n = toolheads + len(mixes)
        out["filament_is_mixed"] = ["0"] * toolheads + ["1"] * len(mixes)
        out["filament_mixed_components"] = [""] * toolheads + [
            ",".join(str(t) for t, _ in m.parts) for m in mixes]
        out["filament_mixed_sublayer_ratios"] = [""] * toolheads + [
            ",".join(f"{p / 100:.4f}" for _, p in m.parts) for m in mixes]
        out["filament_mixed_gradient"] = ["0"] * n
        out["filament_mixed_gradient_curve"] = [""] * n
        out["filament_mixed_gradient_per_part"] = ["0"] * n
        out["filament_mixed_gradient_range"] = [""] * n
        out["enable_mixed_color_sublayer"] = str(_first(src.get("enable_mixed_color_sublayer")) or "0")
    else:
        out["mixed_filament_definitions"] = _mix_rows(mixes, toolheads)


def _unmixed(plate_spans: dict[int, dict], mixes: list[Mix]) -> dict[int, dict]:
    """the spans with each mixed colour counted as the filaments it's made of: those
    are what the tower purges"""
    if not mixes:
        return plate_spans
    parts = {m.number: [t for t, _ in m.parts] for m in mixes}
    out = {}
    for plate, spans in plate_spans.items():
        new: dict = {}
        for f, span in spans.items():
            for t in parts.get(f, [f]):
                old = new.get(t)
                new[t] = span if old is None else heights.Span(min(old.low, span.low),
                                                               max(old.high, span.high))
        out[plate] = new
    return out
