# SPDX-License-Identifier: AGPL-3.0-or-later
"""What happened to each of the project's settings: kept from the design, adapted
(the same choice under the target slicer's name or numbering), taken from the new
printer's profiles, or left out. Worked out by comparing the project's settings with
the converted file's, so it covers everything the conversion did."""

from __future__ import annotations

from dataclasses import dataclass

KEPT, ADAPTED, REPLACED, DROPPED = "kept", "adapted", "replaced", "dropped"

HEADINGS = {
    KEPT: "Kept from the design (over the print profile's value)",
    ADAPTED: "Kept, adapted for the new slicer",
    REPLACED: "From the new printer's profiles",
    DROPPED: "Left out (the new printer or slicer doesn't use them)",
}

# which preset a setting comes from, to explain a replaced value
PRINTER, PROCESS, FILAMENT = "printer", "print profile", "filament"

# names and versions of presets, not choices about the print
_IDENTITY = {
    "name", "inherits", "from", "version", "print_settings_id", "printer_settings_id",
    "filament_settings_id", "printer_model", "printer_variant", "default_print_profile",
    "default_filament_profile", "compatible_printers", "compatible_printers_condition",
    "compatible_prints", "compatible_prints_condition", "print_compatible_printers",
    "upward_compatible_machine", "different_settings_to_system", "filament_ids",
    "inherits_group", "printer_technology", "print_host", "printhost_apikey",
    "bbl_use_printhost", "host_type", "thumbnails", "filament_vendor",
}

LABELS = {
    "layer_height": "Layer height", "initial_layer_print_height": "First layer height",
    "wall_loops": "Walls", "top_shell_layers": "Top layers", "bottom_shell_layers": "Bottom layers",
    "sparse_infill_density": "Infill density", "sparse_infill_pattern": "Infill pattern",
    "enable_support": "Supports", "support_type": "Support type", "support_style": "Support style",
    "support_threshold_angle": "Support angle", "support_on_build_plate_only": "Supports on the bed only",
    "brim_type": "Brim", "brim_width": "Brim width", "seam_position": "Seam",
    "ironing_type": "Ironing", "fuzzy_skin": "Fuzzy skin", "spiral_mode": "Vase mode",
    "print_sequence": "Print order", "raft_layers": "Raft layers", "skirt_loops": "Skirt loops",
    "top_surface_pattern": "Top surface pattern", "bottom_surface_pattern": "Bottom surface pattern",
    "outer_wall_speed": "Outer wall speed", "inner_wall_speed": "Inner wall speed",
    "sparse_infill_speed": "Infill speed", "travel_speed": "Travel speed",
    "default_acceleration": "Acceleration", "outer_wall_acceleration": "Outer wall acceleration",
    "nozzle_temperature": "Nozzle temperature",
    "nozzle_temperature_initial_layer": "First layer nozzle temperature",
    "hot_plate_temp": "Bed temperature (smooth plate)", "textured_plate_temp": "Bed temperature (textured plate)",
    "curr_bed_type": "Bed type", "printable_area": "Bed size", "printable_height": "Print height",
    "nozzle_diameter": "Nozzle", "machine_start_gcode": "Start G-code", "machine_end_gcode": "End G-code",
    "change_filament_gcode": "Filament change G-code", "enable_prime_tower": "Prime tower",
    "prime_tower_width": "Prime tower width", "wipe_tower_x": "Prime tower X", "wipe_tower_y": "Prime tower Y",
    "filament_colour": "Filament colours", "filament_type": "Filament types",
    "line_width": "Line width", "wall_filament": "Wall filament", "support_filament": "Support filament",
    "support_interface_filament": "Support interface filament",
    "sparse_infill_filament": "Infill filament", "solid_infill_filament": "Solid infill filament",
}


@dataclass
class Change:
    kind: str
    key: str
    design: str        # the project's value, "" if it had none
    now: str           # the converted file's value, "" if left out
    origin: str = ""   # for REPLACED: printer, print profile or filament

    @property
    def label(self) -> str:
        return LABELS.get(self.key) or self.key.replace("_", " ").capitalize()


def show(value) -> str:
    """a setting's value, short enough for one line"""
    if value is None:
        return ""
    if isinstance(value, list):
        items = [str(v) for v in value]
        if not items:
            return ""
        if all(i == items[0] for i in items) and "\n" not in items[0] and len(items[0]) <= 60:
            return items[0]
        if any("\n" in i or len(i) > 60 for i in items):
            return f"({len(items)} values)"
        text = ", ".join(items)
        return text if len(text) <= 80 else text[:77] + "..."
    text = str(value)
    if "\n" in text:
        return f"(G-code, {text.count(chr(10)) + 1} lines)"
    return text if len(text) <= 80 else text[:77] + "..."


def _one(v) -> str:
    text = str(v).strip()
    try:
        return repr(float(text.rstrip("%"))) + ("%" if text.endswith("%") else "")
    except ValueError:
        return text


def _norm(value):
    """for comparing: numbers as numbers (0.5 is 0.50), and a per-filament list whose
    entries are all alike as that one value"""
    if isinstance(value, list):
        items = [_one(v) for v in value]
        return items[0] if items and all(i == items[0] for i in items) else items
    return _one(value)


def _same(a, b) -> bool:
    return _norm(a) == _norm(b) or (show(a) == show(b) and show(a) != "")


def compare(src: dict, out: dict, kept: set[str], origins: dict[str, str]) -> list[Change]:
    """kept: settings the conversion carried over from the project. origins: setting ->
    which of the new presets it comes from"""
    found = []
    for key in sorted(set(src) | set(out)):
        if key in _IDENTITY or key.startswith("plateshift"):
            continue
        before, after = src.get(key), out.get(key)
        if key not in out:
            found.append(Change(DROPPED, key, show(before), ""))
        elif key not in src or _same(before, after):
            continue
        elif key in kept:
            found.append(Change(ADAPTED, key, show(before), show(after)))
        else:
            found.append(Change(REPLACED, key, show(before), show(after), origins.get(key, "")))
    return found


def kept_over_profile(src: dict, process: dict, kept: set[str]) -> list[Change]:
    """the designer's values that won over the print profile's"""
    return [Change(KEPT, k, show(src.get(k)), show(process.get(k))) for k in sorted(kept)
            if k in src and not _same(src.get(k), process.get(k))]


def lines(found: list[Change]) -> list[str]:
    out = []
    for kind in (KEPT, ADAPTED, REPLACED, DROPPED):
        group = [c for c in found if c.kind == kind]
        if not group:
            continue
        out.append(f"{HEADINGS[kind]}: {len(group)}")
        for c in sorted(group, key=lambda c: (c.key not in LABELS, c.label.lower())):
            if kind == KEPT:
                out.append(f"  {c.label}: {c.design}  (profile: {c.now})")
            elif kind == DROPPED:
                out.append(f"  {c.label}: {c.design}")
            else:
                where = f"  [{c.origin}]" if c.origin else ""
                out.append(f"  {c.label}: {c.design or '(none)'} -> {c.now or '(empty)'}{where}")
    return out


def summary(found: list[Change]) -> str:
    count = {k: sum(c.kind == k for c in found) for k in (KEPT, ADAPTED, REPLACED, DROPPED)}
    return (f"Settings: {count[KEPT] + count[ADAPTED]} kept from the design, "
            f"{count[REPLACED]} from the new printer's profiles, {count[DROPPED]} left out")
