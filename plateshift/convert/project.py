# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a project needs: its colours, how much each is used, and plans for chosen plates or swaps."""

from __future__ import annotations

import dataclasses
import re
import zipfile
from pathlib import Path

from .. import heights, paint
from ..printers import Target
from ..profiles import ProfileLibrary
from .archive import _model_entries, _open, _plain_errors, _read_models, _read_project
from .common import (
    CUSTOM_GCODE,
    FILAMENT_INDEX_KEYS,
    MAIN_MODEL,
    MODEL_SETTINGS,
    Plan,
    SourceFilament,
    _as_float,
    _as_list,
    _family,
    _plain_colour,
    colour_distance,
)
from .mixes import _mixes_used, source_mixes
from .planning import auto_merge, fill_presets, needed
from .plates import _kept_plates, _plate_of_instances

_PLATE_MAPS = re.compile(r'\s*<metadata key="(?:filament_map_mode|filament_maps|filament_volume_maps|'
                         r'filament_nozzle_maps)" value="[^"]*"\s*/>')
_EXTRUDER_META = re.compile(
    r'(<metadata\b[^>]*key="(?:extruder|' + "|".join(FILAMENT_INDEX_KEYS) + r')"[^>]*value=")(\d+)(")')


def _source_filaments(settings: dict) -> list[SourceFilament]:
    names = _as_list(settings.get("filament_settings_id"))
    colours = _as_list(settings.get("filament_colour"))
    types = _as_list(settings.get("filament_type"))
    count = max(len(names), len(colours), len(types), 1)
    mixes = source_mixes(settings)
    return [SourceFilament(i + 1, str(names[i]) if i < len(names) else "",
                           str(types[i]) if i < len(types) else "PLA",
                           _plain_colour(colours[i] if i < len(colours) else "#FFFFFF"),
                           mix=mixes.get(i + 1, ()))
            for i in range(count)]


_LAYER_CHANGE = re.compile(r'<layer\b[^>]*\btype="[02]"[^>]*\bextruder="(\d+)"')


def _usage(zin: zipfile.ZipFile, settings: dict) -> dict[int, int]:
    """painted triangles per filament; filaments used some other way count as 0"""
    usage: dict[int, int] = {}
    for entry in _model_entries(zin):
        for state, n in paint.used_states(zin.read(entry).decode("utf-8", "replace")).items():
            usage[state] = usage.get(state, 0) + n
    if MODEL_SETTINGS in zin.namelist():
        for m in _EXTRUDER_META.finditer(zin.read(MODEL_SETTINGS).decode("utf-8", "replace")):
            usage.setdefault(int(m.group(2)), 0)
    # filaments switched to at a height, e.g. a bookmark that changes colour by layer
    if CUSTOM_GCODE in zin.namelist():
        for m in _LAYER_CHANGE.finditer(zin.read(CUSTOM_GCODE).decode("utf-8", "replace")):
            usage.setdefault(int(m.group(1)), 0)
    for key in FILAMENT_INDEX_KEYS:
        n = int(_as_float(settings.get(key), 0))
        if n:
            usage.setdefault(n, 0)
    return usage


def analyse(source: Path, target: Target, lib: ProfileLibrary) -> Plan:
    source = Path(source)
    with _plain_errors(source.name):
        with _open(source) as zin:
            settings = _read_project(zin, source.name)
            filaments = _source_filaments(settings)
            usage = _usage(zin, settings)
            for f in filaments:
                if f.index in usage:
                    f.used = True
                    f.usage = usage[f.index]
        candidates = lib.compatible("filament", target.machine, include_user=True)
        plan = Plan(filaments, auto_merge(filaments, target.toolheads), {}, candidates)
        fill_presets(plan)
        return plan


def _layer_heights(settings: dict) -> tuple[float, float]:
    """(first layer, every other layer) of a print profile"""
    height = _as_float(settings.get("layer_height"), 0.2) or 0.2
    return _as_float(settings.get("initial_layer_print_height"), height) or height, height


def _spans(models: dict[str, str], model_settings: str | None, plate_of: dict, events: dict,
           settings: dict) -> dict:
    first, height = _layer_heights(settings)
    return heights.spans(models, MAIN_MODEL, model_settings, plate_of, events, height, first)


def swap_layout(source: Path, target: Target, plan: Plan) -> list[int] | None:
    """a toolhead per filament keeping every used colour by swapping spools at
    pauses, when there are more colours than toolheads and that's possible; also
    kept as plan.swap_merge. slower than analyse() on big models, so it's separate.
    never raises: an odd file just means no swap layout"""
    if len(needed(plan.filaments)) <= target.toolheads or _mixes_used(plan.filaments):
        return None
    try:
        with _open(Path(source)) as zin:
            plan.swap_merge = _swap_merge(zin, _read_project(zin, Path(source).name), plan.filaments,
                                          target.toolheads)
    except Exception:
        plan.swap_merge = None
    return plan.swap_merge


def _swap_merge(zin: zipfile.ZipFile, settings: dict, filaments: list[SourceFilament],
                toolheads: int) -> list[int] | None:
    used = [f for f in filaments if f.used]
    names = zin.namelist()
    # a mixed colour changes filament every layer; no room for spool swaps in that
    if len(used) <= toolheads or MAIN_MODEL not in names or _mixes_used(filaments):
        return None
    model_settings = zin.read(MODEL_SETTINGS).decode("utf-8", "replace") if MODEL_SETTINGS in names else None
    if heights.own_layer_heights(model_settings, names):
        return None
    models = _read_models(zin)
    events = heights.layer_events(zin.read(CUSTOM_GCODE).decode("utf-8", "replace")
                                  if CUSTOM_GCODE in names else None)
    plate_of, _ = _plate_of_instances(model_settings)
    # a toolhead keeps one filament preset, so only the same material can share it
    family = {f.index: _family(f.type.upper()) for f in filaments}
    head = heights.swap_merge(_spans(models, model_settings, plate_of, events, settings),
                              [f.index for f in used], toolheads, lambda a, b: family[a] == family[b])
    if head is None:
        return None
    leads: dict = {}
    for f in used:
        leads.setdefault(head[f.index], f)
    # unused colours go with the nearest colour, as when merging
    return [head.get(f.index) or min(leads, key=lambda t: colour_distance(f.colour, leads[t].colour))
            for f in filaments]


def _plate_spans(zin: zipfile.ZipFile, settings: dict) -> dict:
    """plate (0-based) -> what each filament prints on it"""
    names = zin.namelist()
    if MAIN_MODEL not in names:
        return {}
    model_settings = zin.read(MODEL_SETTINGS).decode("utf-8", "replace") if MODEL_SETTINGS in names else None
    models = _read_models(zin)
    events = heights.layer_events(zin.read(CUSTOM_GCODE).decode("utf-8", "replace")
                                  if CUSTOM_GCODE in names else None)
    plate_of, _ = _plate_of_instances(model_settings)
    return _spans(models, model_settings, plate_of, events, settings)


def _plate_colours(zin: zipfile.ZipFile, settings: dict, keep: list[int], found: dict | None = None) -> set[int]:
    """the filaments printed on the kept plates (0-based)"""
    if found is None:
        found = _plate_spans(zin, settings)
    on = set()
    for plate in keep:
        on |= set(found.get(plate, {}))
    if on:
        # wall and infill filament numbers give way to each part's own filament;
        # supports come from their own whichever plate they're on
        for key in ("support_filament", "support_interface_filament"):
            n = int(_as_float(settings.get(key), 0))
            if n:
                on.add(n)
    return on


def _plan_for_plates(plan: Plan, zin: zipfile.ZipFile, settings: dict, plates: list[int] | None,
                     toolheads: int) -> Plan:
    """with too many colours for the toolheads, plates printed on their own only need
    their own colours: a project with a plate per colour gets each one right. only
    when the toolheads were matched automatically; a layout chosen by hand stays"""
    if not plates or len(needed(plan.filaments)) <= toolheads:
        return plan
    if plan.merge != auto_merge(plan.filaments, toolheads):
        return plan
    model_settings = (zin.read(MODEL_SETTINGS).decode("utf-8", "replace")
                      if MODEL_SETTINGS in zin.namelist() else None)
    keep = _kept_plates(plates, _plate_of_instances(model_settings)[1])
    if keep is None:
        return plan
    try:
        on = _plate_colours(zin, settings, keep)
    except Exception:   # an odd file just keeps the whole project's layout
        return plan
    if not on:
        return plan
    filaments = [dataclasses.replace(f, used=f.used and f.index in on) for f in plan.filaments]
    new = Plan(filaments, auto_merge(filaments, toolheads), {}, plan.candidates)
    fill_presets(new)
    return new


def _split_would_keep(plan: Plan, zin: zipfile.ZipFile, settings: dict, keep: list[int], toolheads: int) -> bool:
    """converting the plates `keep` (0-based) together merges colours, but none of them
    prints more colours than there are toolheads, so a file per plate keeps them all.
    only for toolheads matched automatically: a layout chosen by hand is the user's"""
    if len(keep) < 2 or len(needed(plan.filaments)) <= toolheads:
        return False
    if plan.merge != auto_merge(plan.filaments, toolheads):
        return False
    found = _plate_spans(zin, settings)
    printed = 0
    for plate in keep:
        on = _plate_colours(zin, settings, [plate], found)
        if not on:
            continue   # an empty plate
        alone = needed([dataclasses.replace(f, used=f.used and f.index in on) for f in plan.filaments])
        if len(alone) > toolheads:
            return False
        printed += 1
    return printed > 1


def split_keeps_colours(source: Path, target: Target, plan: Plan) -> bool:
    """whether one file per plate would keep every colour that converting the whole
    project merges. slower than analyse() on big models. never raises"""
    try:
        with _open(Path(source)) as zin:
            names = zin.namelist()
            model_settings = (zin.read(MODEL_SETTINGS).decode("utf-8", "replace")
                              if MODEL_SETTINGS in names else None)
            count = _plate_of_instances(model_settings)[1]
            return _split_would_keep(plan, zin, _read_project(zin, Path(source).name), list(range(count)),
                                     target.toolheads)
    except Exception:
        return False


def plan_for_plates(source: Path, target: Target, plan: Plan, plates: list[int] | None) -> Plan:
    """the plan when only `plates` (from 1) are converted: with more colours than
    toolheads, just the colours those plates print. slower than analyse() on big
    models. never raises: an odd file keeps the plan it was given"""
    if not plates:
        return plan
    try:
        with _open(Path(source)) as zin:
            return _plan_for_plates(plan, zin, _read_project(zin, Path(source).name), plates, target.toolheads)
    except Exception:
        return plan
