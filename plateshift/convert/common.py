# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a conversion works with: its options, the plan, the report, errors and small helpers."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from ..printers import Target

PROJECT_SETTINGS = "Metadata/project_settings.config"
MODEL_SETTINGS = "Metadata/model_settings.config"
MAIN_MODEL = "3D/3dmodel.model"
MODEL_SETTINGS_RELS = "Metadata/_rels/model_settings.config.rels"
SLICE_INFO = "Metadata/slice_info.config"
# colour changes, tool changes and pauses at set heights (orca names it per_layer,
# prusaslicer per_print_z)
CUSTOM_GCODE = "Metadata/custom_gcode_per_layer.xml"
FILAMENT_SEQUENCE = "Metadata/filament_sequence.json"
CUT_INFO = "Metadata/cut_information.xml"
GCODE_ENTRY = re.compile(r"^Metadata/plate_\d+\.gcode(\.md5)?$", re.IGNORECASE)

# real projects are tens of mb; these only stop zip bombs
MAX_ENTRY_BYTES = 2_000_000_000
MAX_TOTAL_BYTES = 4_000_000_000

_BARE_AMPERSAND = re.compile(r"&(?!#\d+;|#x[0-9a-fA-F]+;|\w+;)")


def repaired(xml: str) -> str:
    """a font called "&Something" is written as it is by some slicers, which no xml reader takes"""
    return _BARE_AMPERSAND.sub("&amp;", xml)


def settings_root(xml: str) -> ET.Element:
    """model_settings.config, parsed. orcaslicer and those built on it write <slic3rpe:text>
    for editable text without ever saying what slic3rpe is"""
    return ET.fromstring(re.sub(r"<(/?)slic3rpe:", r"<\1", repaired(xml)))


# copied from the source project; speeds/temps come form the target preset
KEEP_PROCESS = (
    # layers and shells
    "layer_height", "wall_loops", "top_shell_layers", "bottom_shell_layers",
    "top_shell_thickness", "bottom_shell_thickness", "wall_generator", "wall_sequence",
    "only_one_wall_top", "only_one_wall_first_layer", "detect_thin_wall",
    "ensure_vertical_shell_thickness", "seam_position", "spiral_mode",
    "xy_hole_compensation", "xy_contour_compensation", "interface_shells",
    # infill
    "sparse_infill_density", "sparse_infill_pattern", "top_surface_pattern",
    "bottom_surface_pattern", "internal_solid_infill_pattern", "infill_direction",
    "infill_combination", "minimum_sparse_infill_area",
    # supports and raft
    "enable_support", "support_type", "support_style", "support_threshold_angle",
    "support_on_build_plate_only", "support_critical_regions_only",
    "support_remove_small_overhang", "support_top_z_distance", "support_bottom_z_distance",
    "support_object_xy_distance", "support_interface_top_layers",
    "support_interface_bottom_layers", "support_interface_pattern",
    "support_interface_spacing", "support_base_pattern", "support_base_pattern_spacing",
    "support_angle", "support_expansion", "independent_support_layer_height",
    "enforce_support_layers", "tree_support_branch_angle", "tree_support_branch_diameter",
    "tree_support_branch_distance", "tree_support_wall_count",
    "raft_layers", "raft_contact_distance", "raft_expansion",
    "raft_first_layer_density", "raft_first_layer_expansion",
    # filament assignment
    "support_filament", "support_interface_filament", "wall_filament",
    "sparse_infill_filament", "solid_infill_filament",
    # adhesion and surface
    "brim_type", "brim_width", "brim_object_gap", "skirt_loops", "skirt_distance",
    "skirt_height", "draft_shield", "ironing_type", "ironing_pattern", "ironing_flow",
    "ironing_spacing", "fuzzy_skin", "fuzzy_skin_thickness", "fuzzy_skin_point_distance",
    "print_sequence",
)

# settings holding a filament number (1-based, 0 = default)
FILAMENT_INDEX_KEYS = ("support_filament", "support_interface_filament", "wall_filament",
                       "sparse_infill_filament", "solid_infill_filament")

# key: (bambu value -> orca value, values orca accepts)
VALUE_NAMES = {
    "ensure_vertical_shell_thickness": (
        {"enabled": "ensure_all", "true": "ensure_all", "1": "ensure_all",
         "partial": "ensure_moderate", "disabled": "none", "false": "none", "0": "none"},
        {"none", "ensure_critical_only", "ensure_moderate", "ensure_all"},
    ),
}

# the designer's print speeds, kept only when asked: they were chosen for another
# printer. moving about (travel) and accelerations stay the printer's own
KEEP_SPEEDS = (
    "outer_wall_speed", "inner_wall_speed", "small_perimeter_speed", "sparse_infill_speed",
    "internal_solid_infill_speed", "top_surface_speed", "gap_infill_speed", "support_speed",
    "support_interface_speed", "bridge_speed", "internal_bridge_speed", "initial_layer_speed",
    "initial_layer_infill_speed", "ironing_speed", "skirt_speed", "enable_overhang_speed",
    "overhang_1_4_speed", "overhang_2_4_speed", "overhang_3_4_speed", "overhang_4_4_speed",
)

KEEP_IF_SAME_NOZZLE = (
    "line_width", "initial_layer_line_width", "outer_wall_line_width",
    "inner_wall_line_width", "top_surface_line_width", "sparse_infill_line_width",
    "internal_solid_infill_line_width", "support_line_width",
)

_BRAND_WORDS = {"bambu", "lab", "bbl", "generic", "flashforge", "ff", "sunlu", "polymaker",
                "esun", "elegoo", "creality", "overture", "jayo", "kingroon", "cr"}

_PLAIN_WORDS = {"basic"}  # preset-name words that mean "the ordinary one"

PLATE_GAP = 1 / 5  # space between plates, fraction of bed size
STANDARD_VARIANT = "Direct Drive Standard"
PER_PLATE = frozenset({"wipe_tower_x", "wipe_tower_y"})
# which of the source printer's nozzles a filament may use (a bit per nozzle: 3 on a
# two-nozzle H2C means nozzles 1 and 2). on a creator 5 pro that keeps the filament off
# toolheads 3 and 4 and the slicer refuses the file. only the target's presets say
NOZZLE_BOUND = frozenset({"filament_printable"})
PROJECT_KEYS = frozenset({"version", "from", "curr_bed_type", "filament_map_mode"})


class ConversionError(Exception):
    pass


# what a warning says would help, for a front end to offer it
SPLIT = "split"   # converting one file per plate keeps every colour


class Problem(str):
    """a warning: words to show, and a code saying what would help ("" if nothing in particular)"""
    code: str

    def __new__(cls, text: str, code: str = ""):
        made = super().__new__(cls, text)
        made.code = code
        return made


class Warnings(list):
    """a report's warnings: plain text put in becomes a Problem with no code, so every
    one has a code to look at"""

    def append(self, item) -> None:
        super().append(item if isinstance(item, Problem) else Problem(str(item)))

    def extend(self, items) -> None:
        super().extend(i if isinstance(i, Problem) else Problem(str(i)) for i in items)

    def __iadd__(self, items):  # type: ignore[misc]  # adds Problems, as extend does
        self.extend(items)
        return self


@dataclass
class ConvertOptions:
    """how to convert, the same from the window, the command line and the tests"""
    overrides: dict[int, str] = field(default_factory=dict)   # toolhead -> filament preset
    merge: list[int] | None = None          # toolhead per source colour (default: the plan's)
    plan: Plan | None = None                # worked out already by analyse()
    colours: dict[int, str] = field(default_factory=dict)     # toolhead -> #RRGGBB shown
    process: str | None = None              # a print profile instead of the closest system one
    keep_design: bool = False               # and the designer's choices still over it
    keep_speeds: bool = False               # the designer's speeds, no faster than the printer
    plates: list[int] | None = None         # plate numbers (from 1) to keep; default all
    prices: dict[str, float] = field(default_factory=dict)    # filament preset -> price per kg
    pause_swaps: bool = False               # pause to swap spools rather than merge colours
    texts: dict[str, str] = field(default_factory=dict)       # text.Editable.key -> what it says instead
    font_files: dict[str, Path] = field(default_factory=dict)   # font name -> its file, when not installed
    text_fit: str = "size"                  # new text: letters the same "size", "shrink" to be no
    #                                         wider than the old, or the same "width" either way


@dataclass
class SourceFilament:
    index: int          # 1-based, as in the project
    name: str
    type: str
    colour: str
    usage: int = 0      # painted triangles
    used: bool = False
    # a colour the slicer mixes from other filaments, a layer of each in turn:
    # (filament, share) pairs. empty for a real filament
    mix: tuple[tuple[int, float], ...] = ()


@dataclass
class Plan:
    filaments: list[SourceFilament]
    merge: list[int]                 # toolhead for each source filament
    presets: dict[int, str]          # toolhead -> preset name
    candidates: list[dict]           # filament presets for the target
    notes: dict[int, str] = field(default_factory=dict)
    # a toolhead layout keeping every colour, where colours sharing a toolhead never
    # print at the same height and are swapped at a pause; None if there's none
    swap_merge: list[int] | None = None

    def toolheads(self) -> list[int]:
        return sorted(set(self.merge))


@dataclass
class SlotMapping:
    slot: int
    colour: str
    source: str
    source_type: str
    target: str
    note: str = ""
    sources: list[int] = field(default_factory=list)


@dataclass
class Mix:
    """a mixed colour in the new file"""
    number: int                          # the filament number it's painted with
    parts: tuple[tuple[int, int], ...]   # (toolhead, percent)
    colour: str
    sources: list[int] = field(default_factory=list)


@dataclass
class Report:
    source: Path
    output: Path
    printer: str
    process: str
    slot_word: str = "Toolhead"
    slots: list[SlotMapping] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    moved_objects: int = 0
    repainted: int = 0
    removed_gcode: bool = False
    plates: list[int] = field(default_factory=list)   # plates kept, when not all of them
    prices: dict[int, float] = field(default_factory=dict)   # slot -> filament price per kg
    plate_count: int = 0
    warnings: list[str] = field(default_factory=Warnings)   # each a Problem
    extra: list[str] = field(default_factory=list)
    pauses: list = field(default_factory=list)   # heights.Pause, to swap a spool
    # (plate, slot, source filament): a slot that starts a plate with another colour
    # than the one it's shown with, when spools are swapped
    loads: list[tuple[int, int, int]] = field(default_factory=list)
    plates_out: int = 1   # plates in the converted file
    names: dict[int, str] = field(default_factory=dict)   # source filament -> short name, for swaps
    mixes: list[Mix] = field(default_factory=list)
    mix_slicer: str = ""   # the slicer the mixes are written for
    changes: list = field(default_factory=list)   # changes.Change, one per setting that changed
    # for working out `changes`: which preset each setting came from, the print
    # profile's values, and the settings carried over from the project
    origins: dict = field(default_factory=dict, repr=False)
    process_values: dict = field(default_factory=dict, repr=False)
    carried: list = field(default_factory=list, repr=False)

    def swap_lines(self) -> list[str]:
        """when to load which spool, for colours that share a toolhead by swapping"""
        def colour(f: int) -> str:
            return f"colour {f} ({self.names[f]})" if self.names.get(f) else f"colour {f}"
        word = self.slot_word.lower()
        out = []
        for plate, slot, f in self.loads:
            when = f"Before plate {plate + 1}" if self.plates_out > 1 else "Before printing"
            out.append(f"{when}: put {colour(f)} in {word} {slot}")
        for p in self.pauses:
            where = f" on plate {p.plate + 1}" if self.plates_out > 1 else ""
            out.append(f"Pause at {p.z:g} mm{where}: put {colour(p.new)} in {word} {p.toolhead}")
        return out

    def lines(self) -> list[str]:
        out = [f"{self.source.name} -> {self.output.name}",
               f"  Printer: {self.printer}",
               f"  Process: {self.process}"]   # what was kept from the design: the settings line
        swapped = {p.toolhead for p in self.pauses} | {slot for _, slot, _ in self.loads}
        for s in self.slots:
            extra = f"  [{s.note}]" if s.note else ""
            if len(s.sources) > 1 and s.slot in swapped:
                src = "colours " + " + ".join(map(str, s.sources)) + f", swapped ({s.source})"
            elif len(s.sources) > 1:
                src = "colours " + " + ".join(map(str, s.sources)) + f" merged ({s.source})"
            else:
                src = f"{s.source} ({s.source_type})"
            out.append(f"  {self.slot_word} {s.slot} {s.colour}: {src} -> {s.target}{extra}")
        out.extend(f"  {line}" for line in self.swap_lines())
        for m in self.mixes:
            src = " + ".join(map(str, m.sources))
            parts = " + ".join(f"{self.slot_word.lower()} {t}" for t, _ in m.parts)
            shares = "/".join(str(p) for _, p in m.parts)
            out.append(f"  Mixed colour {m.number} {m.colour}: colour {src} -> {parts} ({shares})")
        if self.mixes and self.mix_slicer:
            out.append(f"  Mixed colours are set up for {self.mix_slicer}")
        if self.repainted:
            out.append(f"  Repainted {self.repainted} triangles for the merged colours")
        if self.moved_objects:
            out.append(f"  Moved {self.moved_objects} object(s) to fit the new bed size")
        if self.plates:
            which = ", ".join(map(str, self.plates))
            word = "plate" if len(self.plates) == 1 else "plates"
            now = "" if self.plates == list(range(1, len(self.plates) + 1)) else \
                (" (now plate 1)" if len(self.plates) == 1 else f" (now plates 1-{len(self.plates)})")
            out.append(f"  Kept {word} {which} of {self.plate_count}{now}")
        if self.removed_gcode:
            out.append("  Removed G-code sliced for the original printer")
        out.extend(f"  Warning: {w}" for w in self.warnings)
        out.extend(f"  {e}" for e in self.extra)
        return out



def _first(value):
    return value[0] if isinstance(value, list) and value else value


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def _fit(source_value, target_value):
    if target_value is None:
        return source_value
    if isinstance(target_value, list):
        if isinstance(source_value, list):
            if len(source_value) == len(target_value):
                return source_value
            return [_first(source_value)] * len(target_value)
        return [source_value] * len(target_value)
    return _first(source_value) if isinstance(source_value, list) else source_value


def _as_float(value, default=0.0) -> float:
    try:
        number = float(str(_first(value)).rstrip("%"))
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _plain_colour(colour: str) -> str:
    # bambu 2.x adds alpha (#RRGGBBAA)
    colour = str(colour).strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{8}", colour):
        return colour[:7].upper()
    return colour.upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", colour) else "#FFFFFF"


def _rgb(colour: str) -> tuple[int, int, int]:
    c = _plain_colour(colour)
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def colour_distance(a: str, b: str) -> float:
    # "redmean" approximation of perceived difference
    (r1, g1, b1), (r2, g2, b2) = _rgb(a), _rgb(b)
    rm = (r1 + r2) / 2
    return math.sqrt((2 + rm / 256) * (r1 - r2) ** 2 + 4 * (g1 - g2) ** 2
                     + (2 + (255 - rm) / 256) * (b1 - b2) ** 2)


def _tokens(name: str) -> set[str]:
    base = name.split("@")[0]
    words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", base.lower())
    return {w for w in words if w not in _BRAND_WORDS}


_TYPE_ALIASES = {"SILK": "PLA", "PLA-SILK": "PLA", "FLEX": "TPU"}  # flashforge uses SILK


def _family(filament_type: str) -> str:
    t = filament_type.upper().strip()
    return _TYPE_ALIASES.get(t, t.split("-")[0].split(" ")[0])


def mix_slicer(target: Target) -> str:
    """the slicer mixed colours are written for: the target's main one. flash studio
    and creality print list them in one setting, orcaslicer gives each a filament
    slot; neither reads the other's. '' when the printer has one filament"""
    if target.toolheads < 2 or not target.slicers:
        return ""
    return target.slicers[0]
