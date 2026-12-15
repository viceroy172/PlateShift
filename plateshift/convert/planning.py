# SPDX-License-Identifier: AGPL-3.0-or-later
"""Choosing presets for the new printer, and which colours share a toolhead."""

from __future__ import annotations

import dataclasses

from ..printers import Target
from ..profiles import ProfileLibrary
from .common import (
    _PLAIN_WORDS,
    ConversionError,
    Plan,
    SourceFilament,
    _as_float,
    _family,
    _first,
    _tokens,
    colour_distance,
)


def process_choices(lib: ProfileLibrary, target: Target) -> list[dict]:
    """print profiles for the printer: the user's own first, then the system ones, by name"""
    found = lib.compatible("process", target.machine, include_user=True)
    return sorted(found, key=lambda p: (not p.get("_user"), p["name"].lower()))


def choose_process(lib: ProfileLibrary, target: Target, layer_height: float) -> dict:
    candidates = lib.compatible("process", target.machine)
    if not candidates:
        return lib.resolve("process", target.default_process)

    def rank(p):
        return (abs(_as_float(p.get("layer_height"), 0.2) - layer_height),
                p["name"] != target.default_process,
                "standard" not in p["name"].lower(),
                p["name"])
    return min(candidates, key=rank)


def choose_filament(candidates: list[dict], source_name: str, source_type: str) -> tuple[dict, str]:
    def ftype(p):
        return str(_first(p.get("filament_type")) or "").upper()

    candidates = [p for p in candidates if not p.get("_user")]  # auto picks system presets only
    wanted = str(source_type).upper()
    note = ""
    same = [p for p in candidates if _family(ftype(p)) == _family(wanted)]
    if not same:
        same = [p for p in candidates if ftype(p) == "PLA"]
        note = f"no {source_type} preset for this printer, used PLA: check it"
    if not same:
        raise ConversionError("The target printer has no filament presets installed.")

    want = _tokens(str(source_name)) | {wanted.lower()}

    def score(p):
        have = _tokens(p["name"])
        # "Basic" names the plain preset, not a variant: unlike LW, Silk or CF it costs
        # nothing, so plain PLA beats "PLA LW" instead of losing on name length
        return (len(want & have) - 0.1 * len(have - want - _PLAIN_WORDS)
                + (0.5 if ftype(p) == wanted else 0.0)
                + (0.3 if p["name"].lower().startswith("generic") else 0.0)
                # tuned for this printer beats the brand's printer-neutral version
                + (1.0 if p.get("_explicit") else 0.0))
    best = max(same, key=lambda p: (score(p), -len(p["name"]), p["name"]))
    return best, note


def _lead(group: list[SourceFilament]) -> SourceFilament:
    return max(group, key=lambda f: (f.used, f.usage, -f.index))


def _group(plan: Plan, merge: list[int], toolhead: int) -> list[SourceFilament]:
    """the real filaments on a toolhead (mixed colours aren't loaded anywhere)"""
    return [f for f, h in zip(plan.filaments, merge, strict=True) if h == toolhead and not f.mix]


def needed(filaments: list[SourceFilament]) -> list[SourceFilament]:
    """the real filaments printed: used ones and the ones a used mix is made of"""
    parts = {n for f in filaments if f.used and f.mix for n, _ in f.mix}
    return [f for f in filaments if not f.mix and (f.used or f.index in parts)]


def mix_heads(filaments: list[SourceFilament], merge: list[int]) -> list[int]:
    """a mixed colour goes with the toolhead of its biggest share, for when it can't
    be mixed (and so the layout always has a toolhead for it)"""
    head = {f.index: h for f, h in zip(filaments, merge) if not f.mix}
    out = list(merge)
    for i, f in enumerate(filaments):
        if f.mix:
            shares: dict[int, float] = {}
            for n, share in f.mix:
                if head.get(n):
                    shares[head[n]] = shares.get(head[n], 0.0) + share
            if shares:
                out[i] = max(shares, key=lambda h: (shares[h], -h))
    return out


def auto_merge(filaments: list[SourceFilament], toolheads: int) -> list[int]:
    """toolhead for each source filament; merges the closest colours when there are too many"""
    solid = [f for f in filaments if not f.mix]
    if len(solid) <= toolheads:
        return mix_heads(filaments, [n if not f.mix else 1 for n, f in
                                     zip(_solid_numbers(filaments), filaments)])
    used = needed(filaments) or solid[:1]
    groups = [[f] for f in used]
    while len(groups) > toolheads:
        pairs = ((colour_distance(_lead(groups[i]).colour, _lead(groups[j]).colour), i, j)
                 for i in range(len(groups)) for j in range(i + 1, len(groups)))
        _, i, j = min(pairs)
        groups[i] += groups.pop(j)
    groups.sort(key=lambda g: min(f.index for f in g))
    head = {f.index: t for t, g in enumerate(groups, start=1) for f in g}
    for f in solid:
        if f.index not in head:
            nearest = min(range(len(groups)),
                          key=lambda k: colour_distance(f.colour, _lead(groups[k]).colour))
            head[f.index] = nearest + 1
    return mix_heads(filaments, [head.get(f.index, 1) for f in filaments])


def _solid_numbers(filaments: list[SourceFilament]) -> list[int]:
    """the real filaments numbered 1, 2, 3.. in order, skipping mixes"""
    out, n = [], 0
    for f in filaments:
        if not f.mix:
            n += 1
        out.append(n)
    return out


def suggest(plan: Plan, merge: list[int], toolhead: int) -> tuple[str, str]:
    """(preset name, note) the automatic choice gives a toolhead under this merge"""
    group = _group(plan, merge, toolhead)
    if not group:
        return "", ""
    lead = _lead(group)
    profile, note = choose_filament(plan.candidates, lead.name, lead.type)
    return profile["name"], note


def suggest_preset(plan: Plan, merge: list[int], toolhead: int) -> str:
    return suggest(plan, merge, toolhead)[0]


def lead_colour(plan: Plan, merge: list[int], toolhead: int) -> str:
    group = _group(plan, merge, toolhead)
    return _lead(group).colour if group else "#FFFFFF"


def fill_presets(plan: Plan) -> None:
    """auto-pick a preset for any toolhead that doesn't have one"""
    for t in plan.toolheads():
        if t not in plan.presets:
            plan.presets[t], plan.notes[t] = suggest(plan, plan.merge, t)


def with_merge(plan: Plan, merge: list[int] | None) -> Plan:
    """the plan for another toolhead layout. presets chosen for the old layout
    belong to other colours now, so they're picked again (never edits `plan`)"""
    if merge is None or list(merge) == plan.merge:
        return plan
    if len(merge) != len(plan.filaments):
        raise ConversionError(f"The project has {len(plan.filaments)} filaments; give a toolhead for each.")
    new = dataclasses.replace(plan, merge=mix_heads(plan.filaments, list(merge)), presets={}, notes={})
    fill_presets(new)
    return new
