# SPDX-License-Identifier: AGPL-3.0-or-later
"""The new project settings: the printer's profiles, with the design's own settings kept over them."""

from __future__ import annotations

from .. import changes
from ..printers import Target
from ..profiles import ProfileLibrary, settings_only
from .common import (
    FILAMENT_INDEX_KEYS,
    KEEP_IF_SAME_NOZZLE,
    KEEP_PROCESS,
    KEEP_SPEEDS,
    NOZZLE_BOUND,
    PER_PLATE,
    PROJECT_KEYS,
    STANDARD_VARIANT,
    VALUE_NAMES,
    ConversionError,
    Mix,
    Plan,
    Report,
    SlotMapping,
    SourceFilament,
    _as_float,
    _as_list,
    _first,
    _fit,
    _plain_colour,
    mix_slicer,
)
from .mixes import _write_mixes
from .planning import _group, _lead, choose_filament, choose_process


def _slots(plan: Plan, target: Target, lib: ProfileLibrary, overrides: dict[int, str],
           colours: dict[int, str], report: Report) -> tuple[list[dict], list[int]]:
    """the preset for each toolhead, and which source filament stands for it"""
    chosen, reps = [], []
    for t in range(1, max(plan.merge) + 1):
        group = _group(plan, plan.merge, t)
        lead = _lead(group) if group else SourceFilament(0, "", "PLA", "#FFFFFF")
        reps.append(lead.index - 1 if group else 0)
        note = plan.notes.get(t, "")
        if overrides.get(t):
            profile, note = lib.resolve("filament", overrides[t]), "chosen by you"
        elif plan.presets.get(t):
            profile = lib.resolve("filament", plan.presets[t])
        else:
            profile, note = choose_filament(plan.candidates, lead.name, lead.type)
        if profile.get("_user"):
            note = f"your preset, from {profile['_user']}"
        if not group:
            note = "unused"
        colour = lead.colour
        new = _plain_colour(colours[t]) if colours.get(t) else colour
        if new != colour:
            note = "; ".join(x for x in (note, f"colour was {colour}") if x)
            colour = new
        chosen.append(profile)
        report.slots.append(SlotMapping(t, colour, lead.name or "(unnamed)", lead.type,
                                        profile["name"], note,
                                        [f.index for f in group if f.used] or [f.index for f in group]))
    return chosen, reps


def _temperature_clash(filaments: list[dict]) -> str | None:
    """'PLA (210°C) and PETG (240°C)' when one filament's printing temperature is
    outside another's recommended range; slicers refuse to mix those on one nozzle"""
    def temps(f):
        return (_as_float(f.get("nozzle_temperature"), 0), _as_float(f.get("nozzle_temperature_range_low"), 0),
                _as_float(f.get("nozzle_temperature_range_high"), 999))
    for i, a in enumerate(filaments):
        for b in filaments[i + 1:]:
            (ta, lo_a, hi_a), (tb, lo_b, hi_b) = temps(a), temps(b)
            if not (ta and tb):
                continue
            if not (lo_b <= ta <= hi_b and lo_a <= tb <= hi_a):
                return (f"{_first(a.get('filament_type'))} ({ta:.0f}°C) and "
                        f"{_first(b.get('filament_type'))} ({tb:.0f}°C)")
    return None


def _standard_nozzle(src: dict, value):
    """bambu studio 2.x keeps a print setting per nozzle type (print_extruder_variant):
    the standard nozzle's value, which is what other printers have"""
    if not isinstance(value, list):
        return value
    variants = src.get("print_extruder_variant")
    if isinstance(variants, list) and len(variants) == len(value) and STANDARD_VARIANT in variants:
        return value[variants.index(STANDARD_VARIANT)]
    return _first(value)


def _top_speed(machine: dict) -> float:
    """the printer's top speed in mm/s (normal mode, the slower axis), or 0 if not given"""
    speeds = [_as_float(machine.get(k), 0.0) for k in ("machine_max_speed_x", "machine_max_speed_y")]
    speeds = [v for v in speeds if v > 0]
    return min(speeds) if speeds else 0.0


def _within_top_speed(out: dict, machine: dict, report: "Report") -> None:
    """kept speeds the printer can't reach come down to its top speed"""
    top = _top_speed(machine)
    if not top:
        return
    slowed = []
    for key in KEEP_SPEEDS:
        if key not in out or key == "enable_overhang_speed" or str(_first(out[key])).endswith("%"):
            continue
        speed = _as_float(out[key], 0.0)
        if speed > top:
            limit = f"{top:g}"
            out[key] = [limit] * len(out[key]) if isinstance(out[key], list) else limit
            slowed.append(f"{key.removesuffix('_speed').replace('_', ' ')} {speed:g} mm/s")
    if slowed:
        report.warnings.append(f"the designer's speeds go over this printer's top speed of {top:g} mm/s, "
                               f"so these print at {top:g} mm/s: " + ", ".join(slowed))


def _carry_over(src: dict, out: dict, process: dict, keep: list[str], merge: list[int]) -> list[str]:
    """copy the designer's choices over the target process; returns what differs from it"""
    changed = []
    for key in keep:
        if key not in src:
            continue
        value = _fit(src[key], process.get(key))
        if key in VALUE_NAMES:
            renames, allowed = VALUE_NAMES[key]
            value = renames.get(str(value).lower(), value)
            usable = value in allowed
        elif key in FILAMENT_INDEX_KEYS:
            n = int(_as_float(value, 0))
            value = str(merge[n - 1]) if 0 < n <= len(merge) else "0"
            usable = True
        else:
            # -1 means auto in bambu, orca wants >= 0
            usable = not (_as_float(src[key], 0.0) < 0 <= _as_float(process.get(key), 0.0))
        if not usable:
            if key in process:
                out[key] = process[key]
            else:
                out.pop(key, None)
            continue
        out[key] = value
        if key in process and value != process[key]:
            changed.append(key)
    return changed


def _any_nozzle(out: dict) -> str:
    """filament_printable for a filament that may use every nozzle: a bit each"""
    return str((1 << max(len(_as_list(out.get("nozzle_diameter"))), 1)) - 1)


def _filament_lists(out: dict, src: dict, chosen: list[dict], reps: list[int]) -> list[dict]:
    """one entry per toolhead for every setting the chosen presets define"""
    settings = [settings_only(p) for p in chosen]
    for key in sorted(set().union(*settings)):
        # a preset without the setting borrows it from the project, or failing that
        # from another toolhead's preset. an empty entry makes the slicer refuse the file
        other = next(_first(fs[key]) for fs in settings if key in fs)
        values = []
        for fs, r in zip(settings, reps, strict=True):
            if key in fs:
                values.append(_first(fs[key]))
            elif key in NOZZLE_BOUND:   # any of the target's nozzles
                values.append(_any_nozzle(out))
            else:
                fallback = src.get(key)
                values.append(fallback[r] if isinstance(fallback, list) and r < len(fallback)
                              else _first(fallback) if fallback is not None else other)
        out[key] = values
    return settings


def _variant_rows(src: dict, n_src: int) -> list[int] | None:
    """bambu 2.x per-nozzle-type lists hold filaments x variants; the standard
    nozzle's entry for each filament"""
    variants = src.get("filament_extruder_variant") or []
    owners = src.get("filament_self_index") or []
    if not (isinstance(variants, list) and len(variants) > n_src and len(owners) == len(variants)):
        return None
    pick = []
    for slot in range(1, n_src + 1):
        rows = [i for i, owner in enumerate(owners) if str(owner) == str(slot)]
        if not rows:
            return None
        standard = [i for i in rows if variants[i] == STANDARD_VARIANT]
        pick.append((standard or rows)[0])
    return pick


def _tidy_leftovers(out: dict, src: dict, covered: set, n_src: int, reps: list[int],
                    filament_keys: set) -> None:
    # settings the target presets don't define: per-filament lists follow the
    # toolheads, anything else from the source printer goes and the slicer uses
    # its default. bambu-only options (e.g. support_object_skip_flush) break
    # slicing on other printers otherwise
    pick = _variant_rows(src, n_src)
    variants = len(src.get("filament_extruder_variant") or [])
    for key, value in src.items():
        if key in covered or key in PER_PLATE:
            continue
        if key in NOZZLE_BOUND:
            out.pop(key, None)
            continue
        if not isinstance(value, list):
            if key not in PROJECT_KEYS:
                out.pop(key, None)
            continue
        per_filament = key.startswith("filament_") or key in filament_keys
        n = len(value)
        if n in (0, 1):
            continue
        if per_filament and n == n_src:
            out[key] = [value[r] for r in reps]
        elif key == "flush_volumes_matrix" and n == n_src * n_src:
            out[key] = [value[a * n_src + b] for a in reps for b in reps]
        elif per_filament and pick is not None and n == variants:
            out[key] = [value[pick[r]] for r in reps]
        else:
            out.pop(key, None)
    if pick is not None or "filament_self_index" in out:
        out["filament_self_index"] = [str(i) for i in range(1, len(reps) + 1)]


def _changed_by_you(lib: ProfileLibrary, process: dict) -> set[str]:
    """what your own print profile sets differently from the maker's profile it's based on"""
    base = process
    try:
        while base.get("_user"):
            base = lib.resolve("process", base.get("_parent", ""))
    except (KeyError, ValueError, OSError):
        return set()   # based on a profile that isn't here
    theirs = settings_only(base)
    return {k for k, v in settings_only(process).items() if v != theirs.get(k)}


def _identity(out: dict, lib: ProfileLibrary, machine: dict, process: dict,
              chosen: list[dict], changed: list[str], colours: list[str]) -> None:
    count = len(chosen)
    out["filament_colour"] = colours
    out["filament_settings_id"] = [p["name"] for p in chosen]
    out["filament_ids"] = [p.get("filament_id", "") for p in chosen]
    out["filament_map"] = ["1"] * count
    out["printer_settings_id"] = machine["name"]
    out["print_settings_id"] = process["name"]
    out["print_compatible_printers"] = process.get("compatible_printers", [machine["name"]])
    out["inherits_group"] = [""] + [p.get("_parent", "") for p in chosen] + [""]
    # with nothing listed at all, orca's command line keeps the file's printer settings and adds its
    # own for what's missing; with several toolheads that mixture crashes it. so there's always one
    listed = {k for k in (*changed, *_changed_by_you(lib, process)) if k in out} or {"layer_height"}
    out["different_settings_to_system"] = [";".join(sorted(listed))] + [""] * (count + 1)
    out.pop("inherits", None)
    # needs one entry per toolhead, slicing fails otherwise
    if isinstance(machine.get("default_nozzle_volume_type"), list):
        out["nozzle_volume_type"] = list(machine["default_nozzle_volume_type"])
    try:
        default_bed = lib.resolve("machine", machine.get("printer_model", "")).get("default_bed_type", "")
    except KeyError:
        default_bed = ""  # packed (.opc) profiles don't carry the printer model file
    out["curr_bed_type"] = _bed_type(default_bed or machine.get("default_bed_type") or "",
                                     str(out.get("curr_bed_type") or ""), chosen)


# plate name -> the filament setting that holds its bed temperature (0 = unsupported)
BED_TEMPS = {
    "Textured PEI Plate": "textured_plate_temp",
    "High Temp Plate": "hot_plate_temp",
    "Cool Plate": "cool_plate_temp",
    "Engineering Plate": "eng_plate_temp",
    "Textured Cool Plate": "textured_cool_plate_temp",
    "Supertack Plate": "supertack_plate_temp",
}


NOZZLE_TEMPS = ("nozzle_temperature", "nozzle_temperature_initial_layer")


BED_KEYS = tuple(k for plate in BED_TEMPS.values() for k in (plate, plate + "_initial_layer"))


def _makers_hottest(lib: ProfileLibrary, machine: str) -> tuple[float, float]:
    """the hottest nozzle and bed the maker's own filament presets for this printer ask
    for: what the printer really takes, which can be more than its published figure"""
    cache = lib.__dict__.setdefault("_hottest", {})
    if machine not in cache:
        nozzle = bed = 0.0
        try:
            presets = lib.compatible("filament", machine)
        except (KeyError, ValueError, OSError):
            presets = []
        # only presets naming this printer: a brand's presets for all its printers say nothing
        # about this one
        for f in (f for f in presets if f.get("_explicit")):
            nozzle = max([nozzle] + [_as_float(f.get(k), 0.0) for k in NOZZLE_TEMPS])
            bed = max([bed] + [_as_float(f.get(k), 0.0) for k in BED_KEYS])
        cache[machine] = (nozzle, bed)
    return cache[machine]


def _within_heat_limits(out: dict, target: Target, chosen: list[dict], report: "Report",
                        lib: ProfileLibrary | None = None) -> None:
    """no filament set hotter than the printer's nozzle or bed goes: firmware refuses a
    temperature past its limit and stops the print. the limit is the maker's published
    figure, or the hottest its own presets for the printer go if that's more"""
    from ..printers import heat_limits
    nozzle_max, bed_max = heat_limits(target)
    if lib is not None and (nozzle_max or bed_max):
        hottest = _makers_hottest(lib, target.machine)
        nozzle_max = nozzle_max and max(nozzle_max, int(hottest[0]))
        bed_max = bed_max and max(bed_max, int(hottest[1]))
    word = target.slot_word
    bed_keys = BED_KEYS
    plate_key = BED_TEMPS.get(str(out.get("curr_bed_type") or ""))
    for limit, keys, shown, part in ((nozzle_max, NOZZLE_TEMPS, NOZZLE_TEMPS, "nozzle"),
                                     (bed_max, bed_keys, (plate_key, f"{plate_key}_initial_layer"), "bed")):
        if not limit:
            continue
        too_hot: dict[int, float] = {}
        for key in keys:
            values = out.get(key)
            if not isinstance(values, list):
                continue
            for i, v in enumerate(values):
                t = _as_float(v, 0.0)
                if t > limit:
                    values[i] = str(limit)
                    if key in shown:
                        too_hot[i] = max(too_hot.get(i, 0.0), t)
        if too_hot:
            names = ", ".join(f"{word} {i + 1} {chosen[i].get('name', '') if i < len(chosen) else ''} {t:g}°C"
                              for i, t in sorted(too_hot.items()))
            report.warnings.append(f"the {target.label}'s {part} goes up to {limit}°C, "
                                   f"so these print at {limit}°C: {names}")


def _bed_type(default: str, current: str, filaments: list[dict]) -> str:
    """the printer's default plate if every filament can use it, else the project's,
    else the first plate they all can. slicers refuse e.g. PETG on a Cool Plate"""
    def suits(plate: str) -> bool:
        key = BED_TEMPS.get(plate)
        if key is None:
            return False
        return all(_as_float(f.get(key), 1.0) > 0 for f in filaments)
    for plate in (default, current, *BED_TEMPS):
        if plate and suits(plate):
            return plate
    return default or current


def _rewrite_settings(src: dict, lib: ProfileLibrary, target: Target, overrides: dict[int, str],
                      plan: Plan, report: Report, colours: dict[int, str] | None = None,
                      process_name: str | None = None, keep_design: bool = False,
                      mixes: list[Mix] | None = None, keep_speeds: bool = False) -> dict:
    if max(plan.merge) > target.toolheads or min(plan.merge) < 1:
        raise ConversionError(f"Toolheads must be between 1 and {target.toolheads}.")
    machine = lib.resolve("machine", target.machine)
    layer_height = _as_float(src.get("layer_height"), 0.2)
    if process_name:
        try:
            process = lib.resolve("process", process_name)
        except (KeyError, ValueError, OSError) as exc:
            raise ConversionError(f"Can't use the print profile {process_name!r}: {exc}") from None
    else:
        process = choose_process(lib, target, layer_height)
    report.printer, report.process = machine["name"], process["name"]
    if process.get("_user"):
        report.process += f" (yours, from {process['_user']})"
    report.slot_word = target.slot_word

    chosen, reps = _slots(plan, target, lib, overrides, colours or {}, report)
    toolheads = len(chosen)
    slot_colours = [s.colour for s in report.slots]
    mixes = mixes or []
    slicer = mix_slicer(target) if mixes else ""
    if slicer == "OrcaSlicer":
        # a slot each, with the filament of its first toolhead
        for m in mixes:
            first = m.parts[0][0] - 1
            chosen.append(chosen[first])
            reps.append(reps[first])
            slot_colours.append(m.colour)
    report.mixes, report.mix_slicer = mixes, slicer

    out = dict(src)
    out.update(settings_only(machine))
    process_settings = settings_only(process)
    out.update(process_settings)

    src_nozzle = _as_float(src.get("nozzle_diameter"), 0.4)
    dst_nozzle = _as_float(machine.get("nozzle_diameter"), 0.4)
    same_nozzle = abs(src_nozzle - dst_nozzle) < 1e-6
    if process_name and not keep_design:
        # the chosen profile wins; only which filament prints what follows the project
        keep = list(FILAMENT_INDEX_KEYS)
    else:
        keep = list(KEEP_PROCESS) + (list(KEEP_IF_SAME_NOZZLE) if same_nozzle else [])
    designer = src
    if keep_speeds:
        keep += [k for k in KEEP_SPEEDS if k not in keep]
        designer = dict(src, **{k: _standard_nozzle(src, src[k]) for k in KEEP_SPEEDS if k in src})
    report.kept = changed = _carry_over(designer, out, process_settings, keep, plan.merge)
    if keep_speeds:
        _within_top_speed(out, machine, report)
    report.process_values, report.carried = process_settings, list(keep)

    filament_settings = _filament_lists(out, src, chosen, reps)
    report.origins = ({k: changes.FILAMENT for k in set().union(*filament_settings)}
                      | {k: changes.PRINTER for k in settings_only(machine)}
                      | {k: changes.PROCESS for k in process_settings})
    covered = (set(settings_only(machine)) | set(process_settings)
               | set().union(*filament_settings) | set(keep))
    filament_keys = set().union(*(settings_only(p) for p in plan.candidates)) if plan.candidates else set()
    _tidy_leftovers(out, src, covered, len(plan.filaments), reps, filament_keys)
    # said outright: orca's default (3) means nozzles 1 and 2 only, and on a printer with
    # more its command line refuses whatever is on the others
    for key in NOZZLE_BOUND:
        if key not in out:
            out[key] = [_any_nozzle(out)] * len(reps)
    _identity(out, lib, machine, process, chosen, changed, slot_colours)
    _within_heat_limits(out, target, chosen, report, lib)
    _write_mixes(out, src, mixes, slicer, toolheads)
    if mixes and target.slot == "Slot":
        report.warnings.append(
            "mixed colours change filament every layer, and this printer changes filament by "
            "unloading the one nozzle: expect a lot of purging and a long print")
    gradients = [i + 1 for i, v in enumerate(_as_list(src.get("filament_mixed_gradient")))
                 if str(v) == "1" and any(i + 1 in m.sources for m in mixes)]
    if gradients:
        report.warnings.append(
            "mixed colour " + ", ".join(map(str, gradients)) + " fades from one filament to "
            "another up the print; it comes across as an even mix")

    one_nozzle = len(_as_list(machine.get("nozzle_diameter"))) <= 1
    clash = _temperature_clash([settings_only(p) for p in chosen]) if one_nozzle else None
    if clash:
        report.warnings.append(
            f"{clash} need different nozzle temperatures, and this printer has one nozzle. "
            "Flash Studio and OrcaSlicer refuse to slice that unless 'Remove mixed temperature "
            "restriction' is turned on in their preferences; better to use materials that suit "
            "one temperature")

    min_lh = _as_float(machine.get("min_layer_height"), 0.0)
    max_lh = _as_float(machine.get("max_layer_height"), 99.0)
    if not min_lh <= layer_height <= max_lh:
        report.warnings.append(
            f"layer height {layer_height} mm is outside this printer's {min_lh}-{max_lh} mm range")
    if not same_nozzle:
        report.warnings.append(
            f"project was set up for a {src_nozzle} mm nozzle; line widths now use the "
            f"{dst_nozzle} mm defaults")
    return out
