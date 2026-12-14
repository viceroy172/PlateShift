# SPDX-License-Identifier: AGPL-3.0-or-later
"""Convert Bambu Studio 3MF projects to another printer's presets."""

from __future__ import annotations

import dataclasses
import json
import math
import re
import shutil
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from . import changes, fit, heights, paint, preview, prusa, render, units
from .printers import Target
from .profiles import ProfileLibrary, settings_only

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

    def __iadd__(self, items):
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


# anything a damaged or unusual file can make the parsing code raise
_PARSE_ERRORS = (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError,
                 ET.ParseError, UnicodeDecodeError, zipfile.BadZipFile, zlib.error,
                 OverflowError, EOFError)


@contextmanager
def _plain_errors(name: str):
    """turn whatever a bad file causes into one ConversionError with a readable message"""
    try:
        yield
    except ConversionError:
        raise
    except OSError as exc:
        raise ConversionError(f"{name}: {exc.strerror or exc}") from exc
    except _PARSE_ERRORS as exc:
        detail = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        raise ConversionError(
            f"{name} couldn't be converted; it looks damaged or unusual "
            f"({type(exc).__name__}: {detail}).") from exc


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


# --- small helpers ---------------------------------------------------------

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


def _bed_box(printable_area) -> tuple[float, float, float, float]:
    if isinstance(printable_area, str):
        printable_area = printable_area.split(",")
    xs, ys = [], []
    for point in printable_area or []:
        x, _, y = str(point).partition("x")
        try:
            xs.append(float(x))
            ys.append(float(y))
        except ValueError:
            raise ConversionError(f"The bed size in the project is unreadable ({point!r}).") from None
    if not xs or not all(math.isfinite(v) for v in xs + ys):
        raise ConversionError("The project has no usable bed size (printable_area).")
    return min(xs), min(ys), max(xs), max(ys)


def _plate_columns(count: int) -> int:
    # same as orca's compute_colum_count
    value = math.sqrt(count)
    rounded = round(value)
    return rounded + 1 if value > rounded else rounded


def _plate_centre(index: int, columns: int, box) -> tuple[float, float]:
    x0, y0, x1, y1 = box
    width, depth = x1 - x0, y1 - y0
    row, col = divmod(index, columns)
    origin_x = col * width * (1 + PLATE_GAP)
    origin_y = -row * depth * (1 + PLATE_GAP)
    return origin_x + (x0 + x1) / 2, origin_y + (y0 + y1) / 2


def default_output(source: Path, target: Target) -> Path:
    source = Path(source)
    return source.with_name(f"{source.stem} - {target.suffix}.3mf")


def unique_output(path: Path) -> Path:
    """path, or 'name (2).3mf', 'name (3).3mf'... if it's taken"""
    path = Path(path)
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


# --- choosing presets ------------------------------------------------------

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


# --- reading a project -----------------------------------------------------

def _open(source: Path) -> zipfile.ZipFile:
    try:
        zin = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ConversionError(f"{source.name} is not a readable 3MF file ({exc}).") from None
    total = 0
    for info in zin.infolist():
        total += info.file_size
        if info.file_size > MAX_ENTRY_BYTES or total > MAX_TOTAL_BYTES:
            zin.close()
            raise ConversionError(f"{source.name} unpacks to an implausible size; not converting it.")
    if prusa.is_prusa(zin.namelist()):
        # a prusaslicer project (printables): read the bambu-style copy of it instead
        try:
            path, notes = prusa.translated(source, zin)
        except (OSError, ValueError, KeyError, ET.ParseError, zipfile.BadZipFile) as exc:
            raise ConversionError(f"{source.name} is a PrusaSlicer project PlateShift couldn't read ({exc}).") \
                from None
        finally:
            zin.close()
        zin = zipfile.ZipFile(path)
        zin.plateshift_notes = notes
    return zin


def _read_project(zin: zipfile.ZipFile, name: str) -> dict:
    if PROJECT_SETTINGS not in set(zin.namelist()):
        raise ConversionError(
            f"{name} has no slicer project settings, so it is a bare model. "
            "Open it in your slicer directly; there is nothing to convert.")
    try:
        settings = json.loads(zin.read(PROJECT_SETTINGS).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ConversionError(f"The project settings in {name} are damaged ({exc}).") from None
    if not isinstance(settings, dict):
        raise ConversionError(f"The project settings in {name} aren't in the expected form.")
    return settings


def _model_entries(zin: zipfile.ZipFile) -> list[str]:
    return [n for n in zin.namelist() if n.startswith("3D/") and n.endswith(".model")]


def _read_models(zin: zipfile.ZipFile) -> dict[str, str]:
    """the project's model files, in millimetres (see units)"""
    return {n: units.to_millimetres(zin.read(n).decode("utf-8", "replace"))[0] for n in _model_entries(zin)}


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


def _mixes_used(filaments: list[SourceFilament]) -> bool:
    return any(f.mix and f.used for f in filaments)


def mix_slicer(target: Target) -> str:
    """the slicer mixed colours are written for: the target's main one. flash studio
    and creality print list them in one setting, orcaslicer gives each a filament
    slot; neither reads the other's. '' when the printer has one filament"""
    if target.toolheads < 2 or not target.slicers:
        return ""
    return target.slicers[0]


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
    leads = {}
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


# --- the new project settings ----------------------------------------------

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
    out["different_settings_to_system"] = [";".join(sorted(changed))] + [""] * (count + 1)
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
    from .printers import heat_limits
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


# --- the model files -------------------------------------------------------

def _plate_of_instances(model_settings: str | None) -> tuple[dict[tuple[str, str], int], int]:
    if not model_settings:
        return {}, 1
    root = ET.fromstring(model_settings)
    plates = root.findall("plate")
    where = {}
    for index, plate in enumerate(plates):
        meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
        try:
            plate_index = int(meta.get("plater_id") or index + 1) - 1
        except ValueError:
            plate_index = index
        for inst in plate.findall("model_instance"):
            imeta = {m.get("key"): m.get("value") or "" for m in inst.findall("metadata")}
            where[(imeta.get("object_id", ""), imeta.get("instance_id", "0"))] = plate_index
    return where, max(len(plates), 1)


def _object_names(model_settings: str | None) -> dict[str, str]:
    if not model_settings:
        return {}
    names = {}
    for obj in ET.fromstring(model_settings).findall("object"):
        for m in obj.findall("metadata"):
            if m.get("key") == "name":
                names[obj.get("id", "")] = m.get("value", "")
    return names


_ITEM = re.compile(r"<item\b[^>]*>")
_ATTR = re.compile(r'([\w:]+)="([^"]*)"')


def _move_build_items(model_xml: str, plate_of: dict, plate_count: int,
                      old_box, new_box) -> tuple[str, int]:
    columns = _plate_columns(plate_count)
    seen: dict[str, int] = {}
    moved = 0

    def shift(match: re.Match) -> str:
        nonlocal moved
        tag = match.group(0)
        attrs = dict(_ATTR.findall(tag))
        obj = attrs.get("objectid", "")
        instance = seen.get(obj, 0)
        seen[obj] = instance + 1
        transform = attrs.get("transform")
        if not transform:
            return tag
        # one left beside the plates moves with plate 1
        plate = fit.plate_for(plate_of, obj, instance) or 0
        ox, oy = _plate_centre(plate, columns, old_box)
        nx, ny = _plate_centre(plate, columns, new_box)
        numbers = transform.split()
        if len(numbers) != 12 or (abs(nx - ox) < 1e-9 and abs(ny - oy) < 1e-9):
            return tag
        numbers[9] = repr(float(numbers[9]) + nx - ox)
        numbers[10] = repr(float(numbers[10]) + ny - oy)
        moved += 1
        return tag.replace(f'transform="{transform}"', f'transform="{" ".join(numbers)}"')

    return _ITEM.sub(shift, model_xml), moved


def _label_model(model_xml: str, target: Target) -> str:
    model_xml = re.sub(r'(<metadata name="Application">BambuStudio-)[\d.]+(</metadata>)',
                       rf"\g<1>{target.file_version}\2", model_xml, count=1)
    orca = f'<metadata name="OrcaSlicer">{target.orca_version}</metadata>'
    if re.search(r'<metadata name="OrcaSlicer">', model_xml):
        return re.sub(r'<metadata name="OrcaSlicer">[^<]*</metadata>', orca, model_xml, count=1)
    return re.sub(r'(<metadata name="Application">[^<]*</metadata>)', rf"\1\n {orca}", model_xml, count=1)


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


def _unmixed(plate_spans: dict[int, dict], mixes: list[Mix]) -> dict[int, dict]:
    """the spans with each mixed colour counted as the filaments it's made of: those
    are what the tower purges"""
    if not mixes:
        return plate_spans
    parts = {m.number: [t for t, _ in m.parts] for m in mixes}
    out = {}
    for plate, spans in plate_spans.items():
        new = {}
        for f, span in spans.items():
            for t in parts.get(f, [f]):
                old = new.get(t)
                new[t] = span if old is None else heights.Span(min(old.low, span.low),
                                                               max(old.high, span.high))
        out[plate] = new
    return out


def _clear_prime_towers(settings: dict, box, objects, filaments: int,
                        needs: dict[int, tuple[int, float]] | None = None) -> list[int]:
    """move any plate's prime tower that sits on an object, or off the bed, to the
    nearest clear spot. objects: (plate, outline, height), the outline being the
    object's convex outline from above, anticlockwise in bed coordinates. a smaller bed squeezes objects together, and the slicer refuses a
    tower that runs into one. returns the plates with no room for a tower"""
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
        if not spots:
            crowded.append(plate)
            continue
        _, x, y = min(spots)
        xs += [xs[-1]] * (plate + 1 - len(xs))
        ys += [ys[-1]] * (plate + 1 - len(ys))
        xs[plate], ys[plate] = _mm(x), _mm(y)
    settings["wipe_tower_x"], settings["wipe_tower_y"] = xs, ys
    return crowded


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


def _steps(lo: float, hi: float) -> list[float]:
    if hi < lo:
        return []
    n = max(1, int((hi - lo) // 5))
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


# --- choosing plates -------------------------------------------------------

MODEL_RELS = "3D/_rels/3dmodel.model.rels"
# pictures, json and g-code saved per plate, eg Metadata/plate_no_light_2.png
_PLATE_FILE = re.compile(r"(Metadata/(?:plate|plate_no_light|top|pick)_)(\d+)(?=[._])")
_PLATE_ENTRY = re.compile(r"Metadata/(?:plate|plate_no_light|top|pick)_\d+(?:_small)?\.(?:png|json|gcode|gcode\.md5)$",
                          re.IGNORECASE)
_PLATE_BLOCK = re.compile(r"[ \t]*<plate>.*?</plate>[ \t]*\r?\n?", re.DOTALL)
_ITEM_LINE = re.compile(r"([ \t]*)(<item\b[^>]*>)([ \t]*\r?\n)?")


def _plate_names(model_settings: str | None) -> list[str]:
    if not model_settings:
        return ["Plate 1"]
    plates = ET.fromstring(model_settings).findall("plate")
    names = []
    for index, plate in enumerate(plates, start=1):
        meta = {m.get("key"): m.get("value") or "" for m in plate.findall("metadata")}
        name = meta.get("plater_name", "").strip()
        names.append(f"Plate {index}: {name}" if name else f"Plate {index}")
    return names or ["Plate 1"]


def plate_names(source: Path) -> list[str]:
    """"Plate 1", "Plate 2: Base"... one for each plate in the project"""
    source = Path(source)
    with _plain_errors(source.name), _open(source) as zin:
        settings = zin.read(MODEL_SETTINGS).decode("utf-8") if MODEL_SETTINGS in zin.namelist() else None
        return _plate_names(settings)


def first_layer_into(profiles: str, first: float) -> str:
    """objects' own layer heights ("object_id=N|z;h;z;h...") starting with the printer's
    first layer. orca drops a profile whose first height isn't the print profile's
    first layer; after it the designer's heights carry on, without a ramp between"""
    lines = []
    for line in profiles.splitlines():
        head, bar, values = line.partition("|")
        numbers = values.split(";")
        if bar and len(numbers) >= 4 and abs(_as_float(numbers[1]) - first) > 1e-6:
            after = [f"{first:f}", numbers[1]] if _as_float(numbers[2]) > first + 1e-6 else []
            numbers = numbers[:1] + [f"{first:f}"] + after + numbers[2:]
            line = f"{head}|{';'.join(numbers)}"
        lines.append(line)
    return "\n".join(lines) + "\n"


MAX_DRAWN = 20   # plates drawn for a project without pictures; big models are slow


def plate_previews(source: Path) -> list[bytes | None]:
    """a picture of each plate, plate 1 first: the one the project saved, else one
    drawn from its models. None for a plate with nothing on it. never raises"""
    try:
        with _open(Path(source)) as zin:
            return _previews(zin)
    except Exception:
        return list(preview.plate_pictures(Path(source)))


def _previews(zin: zipfile.ZipFile) -> list[bytes | None]:
    infos = {i.filename: i for i in zin.infolist()}
    model_settings = zin.read(MODEL_SETTINGS).decode("utf-8", "replace") if MODEL_SETTINGS in infos else None
    plate_of, count = _plate_of_instances(model_settings)
    # a project that doesn't list its plates still numbers its pictures
    count = max([count] + [int(m.group(1)) for n in infos if (m := preview.PLATE_PICTURE.match(n))])

    def saved(name: str) -> bytes | None:
        info = infos.get(name)
        if info is None or info.file_size > preview.MAX_PNG:
            return None
        data = zin.read(name)
        return data if data.startswith(b"\x89PNG") else None

    pictures = [saved(f"Metadata/plate_{n}.png") for n in range(1, count + 1)]
    if count == 1 and pictures[0] is None:
        pictures[0] = next((p for p in map(saved, preview.FALLBACKS) if p), None)
    missing = [i for i, p in enumerate(pictures) if p is None][:MAX_DRAWN]
    if missing and MAIN_MODEL in infos:
        models = _read_models(zin)
        settings = json.loads(zin.read(PROJECT_SETTINGS).decode("utf-8-sig")) if PROJECT_SETTINGS in infos else {}
        colours = [_plain_colour(c) for c in _as_list(settings.get("filament_colour"))]
        events = heights.layer_events(zin.read(CUSTOM_GCODE).decode("utf-8", "replace")
                                      if CUSTOM_GCODE in infos else None)
        for plate in missing:
            pictures[plate] = render.picture(models, MAIN_MODEL, model_settings, plate_of, plate, colours,
                                             events.get(plate))
    return pictures


def parse_plates(text: str) -> list[int]:
    """"1,3-4" -> [1, 3, 4]"""
    plates: set[int] = set()
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        first, _, last = part.partition("-")
        if not first.isdigit() or (last and not last.isdigit()) or int(first) < 1 \
                or int(last or first) < int(first):
            raise ValueError(f"{part!r} isn't a plate number or a range like 2-4")
        plates.update(range(int(first), int(last or first) + 1))
    if not plates:
        raise ValueError("no plates given")
    return sorted(plates)


def plate_output(output: Path, number: int) -> Path:
    """the output for one plate when each plate gets its own file"""
    output = Path(output)
    return output.with_name(f"{output.stem} - plate {number}{output.suffix}")


def _kept_plates(plates: list[int] | None, count: int) -> list[int] | None:
    """0-based plates to keep, or None for all of them"""
    if not plates:
        return None
    wanted = sorted(set(plates))
    bad = [p for p in wanted if p < 1 or p > count]
    if bad:
        raise ConversionError(f"This project has {count} plate{'s' if count != 1 else ''}; "
                              f"there is no plate {bad[0]}.")
    return None if len(wanted) == count else [p - 1 for p in wanted]


def _pick_plates(settings: dict, keep: list[int]) -> None:
    # per-plate settings (prime tower spots) follow their plates
    for key in PER_PLATE:
        values = settings.get(key)
        if isinstance(values, list) and values:
            settings[key] = [values[min(i, len(values) - 1)] for i in keep]


def _renumber_blocks(xml: str, number_re: str, renumber: dict[int, int], extra=None) -> str:
    """drop the <plate> blocks of plates that go and renumber the rest. number_re
    finds a block's 1-based plate number (else its position counts)"""
    position = [-1]

    def block(match: re.Match) -> str:
        text = match.group(0)
        position[0] += 1
        found = re.search(number_re, text)
        old = int(found.group(2)) - 1 if found else position[0]
        if old not in renumber:
            return ""
        new = renumber[old] + 1
        if found:
            text = text[:found.start(2)] + str(new) + text[found.end(2):]
        return extra(text, new) if extra else text
    return _PLATE_BLOCK.sub(block, xml)


def _drop_gcode_rels(rels_xml: str) -> str | None:
    """the relationships file without links to sliced g-code; None if nothing else is left"""
    kept = [r for r in re.findall(r"<Relationship\b[^>]*/>", rels_xml)
            if not re.search(r'Target="[^"]*\.gcode"', r, re.IGNORECASE)]
    root = re.search(r"<Relationships\b[^>]*>", rels_xml)
    if not kept or not root:
        return None
    return rels_xml[:root.end()] + "\n " + "\n ".join(kept) + "\n</Relationships>\n"


def _remap_numbers(pattern: str, text: str, mapping: dict[int, int]) -> str:
    return re.sub(pattern, lambda m: m.group(1) + str(mapping.get(int(m.group(2)), int(m.group(2))))
                  + m.group(3), text)


class _Conversion:
    """one source file being turned into one output file"""

    def __init__(self, zin: zipfile.ZipFile, source: Path, output: Path, target: Target,
                 lib: ProfileLibrary):
        self.zin, self.source, self.output, self.target, self.lib = zin, source, output, target, lib
        self.entries = {i.filename: i for i in zin.infolist()}
        self.replacements: dict[str, bytes | None] = {}
        self.renames: dict[str, str] = {}   # entry -> the name it's written under
        self.models = {name: zin.read(name).decode("utf-8") for name in _model_entries(zin)}
        self.touched: set[str] = set()
        self.report = Report(source, output, "", "")
        self._to_millimetres()
        self.model_settings = (zin.read(MODEL_SETTINGS).decode("utf-8")
                               if MODEL_SETTINGS in self.entries else None)
        self.model_settings_changed = False
        self.mixes: list[Mix] = []

    def _to_millimetres(self) -> None:
        """model files in inches, centimetres... are rewritten in millimetres, which
        everything else here assumes"""
        converted, odd = set(), set()
        for name, xml in self.models.items():
            new_xml, unit = units.to_millimetres(xml)
            if unit:
                self.models[name] = new_xml
                self.touched.add(name)
                converted.add(unit)
            elif (bad := units.unknown(xml)):
                odd.add(bad)
        if converted:
            names = ", ".join(sorted(units.NAMES[u] for u in converted))
            self.report.extra.append(f"Converted the model from {names} to millimetres (same size)")
        if odd:
            self.report.warnings.append(
                "the model gives its size in an unknown unit (" + ", ".join(sorted(odd))
                + "); it was read as millimetres, so check its size in the slicer")

    def text(self, name: str) -> str:
        return self.zin.read(name).decode("utf-8")

    def current(self, name: str) -> str:
        """an entry's text as changed so far"""
        data = self.replacements.get(name)
        return data.decode("utf-8") if data is not None else self.text(name)

    def recolour(self, plan: Plan, numbers: dict[int, int] | None = None) -> None:
        """repaint triangles and renumber filaments for the toolhead layout; `numbers`
        gives mixed colours their new filament numbers"""
        numbers = numbers or {}
        mapping = {f.index: numbers.get(f.index, h) for f, h in zip(plan.filaments, plan.merge, strict=True)}
        if all(k == v for k, v in mapping.items()):
            return
        for name, xml in self.models.items():
            new_xml, n = paint.remap_model(xml, mapping)
            if n:
                self.models[name] = new_xml
                self.touched.add(name)
                self.report.repainted += n
        if self.model_settings is not None:
            self.model_settings = _remap_numbers(_EXTRUDER_META.pattern, self.model_settings, mapping)
            self.model_settings_changed = True
        if CUSTOM_GCODE in self.entries:
            xml = _remap_numbers(r'(\bextruder=")(\d+)(")', self.current(CUSTOM_GCODE), mapping)
            self.replacements[CUSTOM_GCODE] = xml.encode("utf-8")
        if len(set(plan.merge)) < len(plan.filaments) and FILAMENT_SEQUENCE in self.entries:
            try:
                seq = json.loads(self.current(FILAMENT_SEQUENCE))
                for plate in seq.values():
                    if isinstance(plate, dict):
                        for k in plate:
                            plate[k] = []
                self.replacements[FILAMENT_SEQUENCE] = json.dumps(seq).encode("utf-8")
            except (ValueError, AttributeError):
                self.replacements[FILAMENT_SEQUENCE] = None

    def plan_pauses(self, plan: Plan, settings: dict, plate_of: dict) -> list:
        """where to pause to swap spools, worked out before the colours are renumbered"""
        if heights.own_layer_heights(self.model_settings, self.entries):
            self.report.warnings.append("no pauses to swap filament: some objects have their own "
                                        "layer heights")
            return []
        xml = self.current(CUSTOM_GCODE) if CUSTOM_GCODE in self.entries else None
        events = heights.layer_events(xml)
        toolhead_of = {f.index: h for f, h in zip(plan.filaments, plan.merge, strict=True)}
        first, height = _layer_heights(settings)
        spans = _spans(self.models, self.model_settings, plate_of, events, settings)
        found = heights.pauses(spans, toolhead_of, first, height)
        self.report.pauses = found
        self.report.names = {f.index: f"{(f.name or '').split('@')[0].strip()} {_plain_colour(f.colour)}".strip()
                             for f in plan.filaments}
        # a toolhead is shown in its lead colour; say when a plate starts with another
        lead = {h: _lead(_group(plan, plan.merge, h)).index for h in set(plan.merge)}
        shared = {h for h in set(plan.merge) if len(_group(plan, plan.merge, h)) > 1}
        self.report.loads = sorted((plate, h, f) for (plate, h), f in heights.first_loaded(spans, toolhead_of).items()
                                   if h in shared and f != lead.get(h))
        return found

    def drop_plate_maps(self) -> None:
        """a plate's own choice of which filament goes to which nozzle belongs to the source
        printer (an H2C's two nozzles); the target's own mapping applies instead. left in,
        orcaslicer refuses a U1 project with every filament it maps past nozzle 2"""
        if self.model_settings is None:
            return
        ms = _PLATE_MAPS.sub("", self.model_settings)
        if ms != self.model_settings:
            self.model_settings = ms
            self.model_settings_changed = True

    def write_pauses(self, found: list, plan: Plan, settings: dict,
                     park: dict[int, tuple[float, float]] | None = None) -> None:
        names = {f.index: f for f in plan.filaments}

        def message(p) -> str:
            f = names.get(p.new)
            what = f"{f.name} {_plain_colour(f.colour)}" if f else f"colour {p.new}"
            return f"Swap {self.report.slot_word.lower()} {p.toolhead} to {what}"

        xml = self.current(CUSTOM_GCODE) if CUSTOM_GCODE in self.entries else None
        relative = str(_first(settings.get("use_relative_e_distances")) or "1") not in ("0", "false")
        text = heights.add_pauses(xml, found, str(_first(settings.get("machine_pause_gcode")) or ""), message,
                                  park, retract=1.0 if relative else 0.0)
        self.replacements[CUSTOM_GCODE] = text.encode("utf-8")

    def choose_plates(self, keep: list[int], plate_of: dict, plate_count: int, box):
        """keep only the plates in `keep` (0-based, in order), renumbered from 1 and
        moved to where the slicer lays out that many plates. returns the new
        (plate_of, plate_count)"""
        renumber = {old: new for new, old in enumerate(keep)}
        old_columns, new_columns = _plate_columns(plate_count), _plate_columns(len(keep))
        seen: dict[str, int] = {}
        kept: dict[str, int] = {}
        instances: dict[tuple[str, str], str] = {}   # (object, old instance) -> new instance
        new_plate_of: dict[tuple[str, str], int] = {}

        def item(match: re.Match) -> str:
            tag = match.group(2)
            attrs = dict(_ATTR.findall(tag))
            obj = attrs.get("objectid", "")
            old = seen.get(obj, 0)
            seen[obj] = old + 1
            plate = fit.plate_for(plate_of, obj, old)
            if plate not in renumber:
                return ""
            new = kept.get(obj, 0)
            kept[obj] = new + 1
            instances[(obj, str(old))] = str(new)
            new_plate_of[(obj, str(new))] = renumber[plate]
            ox, oy = _plate_centre(plate, old_columns, box)
            nx, ny = _plate_centre(renumber[plate], new_columns, box)
            transform = attrs.get("transform", "")
            numbers = transform.split()
            if len(numbers) == 12 and (abs(nx - ox) > 1e-9 or abs(ny - oy) > 1e-9):
                numbers[9] = repr(float(numbers[9]) + nx - ox)
                numbers[10] = repr(float(numbers[10]) + ny - oy)
                tag = tag.replace(f'transform="{transform}"', f'transform="{" ".join(numbers)}"')
            return match.group(1) + tag + (match.group(3) or "")

        gone: list[str] = []
        order_before = prusa.object_order(self.models.get(MAIN_MODEL, ""))
        if MAIN_MODEL in self.models:
            model = self.models[MAIN_MODEL]
            used_before = set(re.findall(r'p:path="/?([^"]+)"', model))
            model = _ITEM_LINE.sub(item, model)
            # objects still used as parts of others in this file (components with
            # a p:path point into another file, so they don't count)
            parts = {dict(_ATTR.findall(c)).get("objectid") for c in re.findall(r"<component\b[^>]*>", model)
                     if "p:path=" not in c}
            for obj in seen:
                if obj in kept or obj in parts:
                    continue
                model, n = re.subn(rf'[ \t]*<object\b[^>]*\bid="{re.escape(obj)}"[^>]*>.*?</object>[ \t]*\r?\n?',
                                   "", model, count=1, flags=re.DOTALL)
                if n:
                    gone.append(obj)
            self.models[MAIN_MODEL] = model
            self.touched.add(MAIN_MODEL)
            # object files only the dropped objects used
            unused = used_before - set(re.findall(r'p:path="/?([^"]+)"', model))
            for name in unused:
                self.models.pop(name, None)
                if name in self.entries:
                    self.replacements[name] = None
            if unused and MODEL_RELS in self.entries:
                rels = re.sub(r'[ \t]*<Relationship\b[^>]*Target="/?([^"]+)"[^>]*/>[ \t]*\r?\n?',
                              lambda m: "" if m.group(1) in unused else m.group(0), self.current(MODEL_RELS))
                self.replacements[MODEL_RELS] = rels.encode("utf-8")

        # layer heights per object go by the objects' order, which dropping changes
        order_after = prusa.object_order(self.models.get(MAIN_MODEL, ""))
        number = {n: order_after.index(obj) + 1 for n, obj in enumerate(order_before, start=1)
                  if obj in order_after}
        for name, redo in ((prusa.BAMBU_LAYERS, prusa.renumber_profiles),
                           (prusa.BAMBU_LAYER_RANGES, prusa.renumber_ranges)):
            if name in self.entries and order_before != order_after:
                text = redo(self.current(name), number)
                self.replacements[name] = text.encode("utf-8") if text else None

        def files(text: str, new: int) -> str:
            return _PLATE_FILE.sub(lambda m: m.group(1) + str(new), text)

        if self.model_settings is not None:
            ms = self.model_settings
            for obj in gone:
                ms = re.sub(rf'[ \t]*<object id="{re.escape(obj)}">.*?</object>[ \t]*\r?\n?', "", ms,
                            count=1, flags=re.DOTALL)

            def instance(text: str, new: int) -> str:
                def one(m: re.Match) -> str:
                    t = m.group(0)
                    o = re.search(r'key="object_id" value="([^"]*)"', t)
                    i = re.search(r'(key="instance_id" value=")([^"]*)(")', t)
                    if o and i and (o.group(1), i.group(2)) in instances:
                        t = t[:i.start(2)] + instances[(o.group(1), i.group(2))] + t[i.end(2):]
                    return t
                return files(re.sub(r"<model_instance>.*?</model_instance>", one, text, flags=re.DOTALL), new)
            ms = _renumber_blocks(ms, r'(key="plater_id" value=")(\d+)(")', renumber, instance)

            def assembled(m: re.Match) -> str:
                a = dict(_ATTR.findall(m.group(0)))
                key = (a.get("object_id", ""), a.get("instance_id", "0"))
                if key not in instances:
                    return ""
                return m.group(0).replace(f'instance_id="{key[1]}"', f'instance_id="{instances[key]}"')
            self.model_settings = re.sub(r"[ \t]*<assemble_item\b[^>]*>[ \t]*\r?\n?", assembled, ms)
            self.model_settings_changed = True

        for name in self.entries:
            m = _PLATE_FILE.match(name)
            if not m or not _PLATE_ENTRY.match(name):
                continue
            old = int(m.group(2)) - 1
            if old in renumber:
                if renumber[old] != old:
                    self.renames[name] = files(name, renumber[old] + 1)
            else:
                self.replacements[name] = None
        if SLICE_INFO in self.entries:
            info = _renumber_blocks(self.current(SLICE_INFO), r'(key="index" value=")(\d+)(")', renumber)
            self.replacements[SLICE_INFO] = info.encode("utf-8")
        if CUSTOM_GCODE in self.entries:
            xml = _renumber_blocks(self.current(CUSTOM_GCODE), r'(<plate_info id=")(\d+)(")', renumber)
            self.replacements[CUSTOM_GCODE] = xml.encode("utf-8")
        if FILAMENT_SEQUENCE in self.entries:
            try:
                seq = json.loads(self.current(FILAMENT_SEQUENCE))
                seq = {f"plate_{renumber[int(k[6:]) - 1] + 1}": v for k, v in seq.items()
                       if k.startswith("plate_") and k[6:].isdigit() and int(k[6:]) - 1 in renumber}
                self.replacements[FILAMENT_SEQUENCE] = json.dumps(seq).encode("utf-8")
            except (ValueError, AttributeError):
                self.replacements[FILAMENT_SEQUENCE] = None
        if CUT_INFO in self.entries and gone:
            cut = self.current(CUT_INFO)
            for obj in gone:
                cut = re.sub(rf'[ \t]*<object id="{re.escape(obj)}">.*?</object>[ \t]*\r?\n?', "", cut,
                             count=1, flags=re.DOTALL)
            self.replacements[CUT_INFO] = cut.encode("utf-8")
        self.report.plates = [p + 1 for p in keep]
        self.report.plate_count = plate_count
        return new_plate_of, len(keep)

    def relocate(self, settings: dict, old_box, new_box, plate_of, plate_count) -> None:
        if old_box == new_box:
            return
        _move_prime_towers(settings, old_box, new_box)
        if MAIN_MODEL in self.models:
            self.models[MAIN_MODEL], self.report.moved_objects = _move_build_items(
                self.models[MAIN_MODEL], plate_of, plate_count, old_box, new_box)
            self.touched.add(MAIN_MODEL)
        self.nudge_inside(new_box, plate_of, plate_count)
        if (new_box[2] - new_box[0] < old_box[2] - old_box[0]
                or new_box[3] - new_box[1] < old_box[3] - old_box[1]):
            self.report.warnings.append("the new bed is smaller than the original; check that every object fits")

    def nudge_inside(self, new_box, plate_of, plate_count) -> None:
        """objects the designer put near the edge of a bigger bed hang off a smaller
        one; slide each plate's objects back on together when they fit"""
        columns = _plate_columns(plate_count)
        try:
            shifts = fit.plate_shifts(self.models, MAIN_MODEL, plate_of,
                                      lambda i: _plate_centre(i, columns, new_box), new_box)
        except (ValueError, KeyError, IndexError, ET.ParseError):
            return
        if not shifts:
            return
        count = -1

        def shift(match: re.Match) -> str:
            nonlocal count
            count += 1
            tag = match.group(0)
            if count not in shifts:
                return tag
            transform = dict(_ATTR.findall(tag)).get("transform", "")
            numbers = transform.split()
            if len(numbers) != 12:
                return tag
            dx, dy = shifts[count]
            numbers[9] = repr(float(numbers[9]) + dx)
            numbers[10] = repr(float(numbers[10]) + dy)
            return tag.replace(f'transform="{transform}"', f'transform="{" ".join(numbers)}"')

        self.models[MAIN_MODEL] = _ITEM.sub(shift, self.models[MAIN_MODEL])
        self.touched.add(MAIN_MODEL)

    def fit_layer_profiles(self, settings: dict) -> None:
        name = prusa.BAMBU_LAYERS
        if name not in self.entries or self.replacements.get(name, b"") is None:
            return
        first = _as_float(settings.get("initial_layer_print_height"), 0.0)
        if first > 0:
            self.replacements[name] = first_layer_into(self.current(name), first).encode("utf-8")

    def relabel(self, src: dict, settings: dict) -> None:
        # label the file the way the target slicer labels its own projects. flash studio
        # compares a bambu file's version with its own (2.4), so even bambu studio 2.5
        # files get a "newer version" warning, and its command line refuses them
        target = self.target
        settings["version"] = target.file_version
        if MAIN_MODEL in self.models:
            self.models[MAIN_MODEL] = _label_model(self.models[MAIN_MODEL], target)
            self.touched.add(MAIN_MODEL)
        if SLICE_INFO in self.entries:
            info = re.sub(r'(key="X-BBL-Client-Version" value=")[^"]*(")',
                          rf"\g<1>{target.file_version}\2", self.current(SLICE_INFO))
            if "OrcaSlicer-Version" not in info:
                info = re.sub(r'(<header_item key="X-BBL-Client-Version"[^>]*/>)',
                              rf'\1\n    <header_item key="OrcaSlicer-Version" value="{target.orca_version}"/>',
                              info)
            self.replacements[SLICE_INFO] = info.encode("utf-8")

    def clear_prime_towers(self, settings: dict, new_box, plate_of, plate_count, filaments: int) -> None:
        if MAIN_MODEL not in self.models or not _has_prime_tower(settings, filaments):
            return
        columns = _plate_columns(plate_count)
        try:
            objects = fit.footprints(self.models, MAIN_MODEL, plate_of,
                                     lambda i: _plate_centre(i, columns, new_box), new_box)
        except (ValueError, KeyError, IndexError, ET.ParseError):
            return
        # the colours are toolheads by now, so these are the tool changes the slicer makes
        try:
            xml = self.current(CUSTOM_GCODE) if CUSTOM_GCODE in self.entries else None
            needs = tower_needs(_unmixed(_spans(self.models, self.model_settings, plate_of,
                                                heights.layer_events(xml), settings), self.mixes))
        except (ValueError, KeyError, IndexError, ET.ParseError):
            needs = None
        for plate in _clear_prime_towers(settings, new_box, objects, filaments, needs):
            self.report.warnings.append(
                f"no room for the prime tower on plate {plate + 1}; move an object or the tower in the slicer")

    def check_fit(self, settings: dict, new_box, plate_of, plate_count) -> None:
        if MAIN_MODEL not in self.models:
            return
        columns = _plate_columns(plate_count)
        try:
            self.report.warnings += fit.check(
                self.models, MAIN_MODEL, plate_of, lambda i: _plate_centre(i, columns, new_box),
                new_box, _as_float(settings.get("printable_height"), 0.0),
                _object_names(self.model_settings))
        except (ValueError, KeyError, IndexError, ET.ParseError):
            self.report.warnings.append("couldn't check that objects fit the bed")

    def drop_gcode(self) -> None:
        for name in self.entries:
            if GCODE_ENTRY.match(name):
                self.replacements[name] = None
                self.report.removed_gcode = True
        if not self.report.removed_gcode or self.model_settings is None:
            return
        self.model_settings = re.sub(r'(<metadata key="gcode_file" value=")[^"]*(")', r"\1\2",
                                     self.model_settings)
        self.model_settings_changed = True
        if MODEL_SETTINGS_RELS in self.entries:
            rels = _drop_gcode_rels(self.text(MODEL_SETTINGS_RELS))
            self.replacements[MODEL_SETTINGS_RELS] = rels.encode("utf-8") if rels else None

    def write(self, settings: dict) -> None:
        self.replacements[PROJECT_SETTINGS] = json.dumps(settings, indent=4, ensure_ascii=False).encode("utf-8")
        for name in self.touched & set(self.models):
            self.replacements[name] = self.models[name].encode("utf-8")
        if self.model_settings_changed and self.model_settings is not None:
            self.replacements[MODEL_SETTINGS] = self.model_settings.encode("utf-8")

        self.output.parent.mkdir(parents=True, exist_ok=True)
        partial = self.output.with_name(self.output.name + ".partial")
        written: set[str] = set()
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zout:
                for entry in self.zin.infolist():
                    name = self.renames.get(entry.filename, entry.filename)
                    if name in written:
                        continue  # a duplicate entry in the source zip
                    if entry.filename in self.replacements:
                        data = self.replacements[entry.filename]
                        if data is not None:
                            written.add(name)
                            zout.writestr(_fresh_info(entry, name), data)
                        continue
                    written.add(name)
                    with self.zin.open(entry) as src_fh, \
                            zout.open(_fresh_info(entry, name), "w", force_zip64=True) as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh, 1024 * 1024)
                # files the source didn't have, e.g. the first per-layer pause
                for name, data in self.replacements.items():
                    if data is not None and name not in self.entries and name not in written:
                        written.add(name)
                        zout.writestr(name, data, zipfile.ZIP_DEFLATED)
            partial.replace(self.output)
        finally:
            if partial.exists():
                partial.unlink()


def _fresh_info(info: zipfile.ZipInfo, name: str | None = None) -> zipfile.ZipInfo:
    fresh = zipfile.ZipInfo(name or info.filename, date_time=info.date_time)
    fresh.compress_type = zipfile.ZIP_DEFLATED
    fresh.external_attr = info.external_attr
    return fresh


def _set_prices(settings: dict, prices: dict[str, float], report: Report) -> None:
    """your prices over the presets' own (filament_cost, per kg); the slicer then
    shows the same cost. notes each slot's price in the report"""
    names = _as_list(settings.get("filament_settings_id"))
    costs = [str(c) for c in _as_list(settings.get("filament_cost"))]
    costs += [costs[-1] if costs else "0"] * (len(names) - len(costs))
    for i, name in enumerate(names):
        if name in prices:
            costs[i] = f"{prices[name]:g}"
    if names:
        settings["filament_cost"] = costs[:max(len(names), 1)]
    for i, cost in enumerate(costs[:len(names)], start=1):
        report.prices[i] = _as_float(cost, 0.0)


def _check_diameters(src: dict, settings: dict, plan: Plan, report: Report) -> None:
    """warn when a toolhead's filament diameter isn't the one the project was made for.
    a 2.85 mm setting for 1.75 mm filament slices without complaint and prints with a
    third of the plastic (found on a Creator 5 Pro)"""
    before = _as_list(src.get("filament_diameter"))
    after = _as_list(settings.get("filament_diameter"))
    if not before or not after:
        return
    for slot in sorted(set(plan.merge)):
        wanted = {round(_as_float(before[i], 0.0), 2) for i, head in enumerate(plan.merge)
                  if head == slot and i < len(before)} - {0.0}
        have = round(_as_float(after[min(slot, len(after)) - 1], 0.0), 2)
        if wanted and have and have not in wanted:
            was = " or ".join(f"{d:g}" for d in sorted(wanted))
            report.warnings.append(
                f"{report.slot_word.lower()} {slot}'s filament is set up for {have:g} mm filament, the project "
                f"used {was} mm; check that filament preset before printing")


def _check_colours(colours: dict[int, str] | None) -> dict[int, str]:
    bad = [c for c in (colours or {}).values() if not re.fullmatch(r"#?[0-9A-Fa-f]{6}", str(c).strip())]
    if bad:
        raise ConversionError(f"{bad[0]} isn't a colour; use #RRGGBB, e.g. #2E7D32.")
    return {t: c if str(c).startswith("#") else "#" + str(c) for t, c in (colours or {}).items()}


def convert(source: Path, output: Path, target: Target, lib: ProfileLibrary,
            options: ConvertOptions | None = None, **given) -> Report:
    """write `output`, the project in `source` set up for `target`, as `options` say
    (see ConvertOptions; keywords change single ones, as in convert(..., merge=[1, 1, 2])).
    plates: the rest are left out and the kept ones renumbered. pause_swaps: colours
    sharing a toolhead that never print at the same height get a pause between them to
    swap the spool, instead of printing in one filament.
    Every problem with the file comes back as a ConversionError."""
    o = dataclasses.replace(options or ConvertOptions(), **given)   # a mistyped name: TypeError
    overrides, merge, plan, process, plates = o.overrides, o.merge, o.plan, o.process, o.plates
    keep_design, keep_speeds, prices, pause_swaps = o.keep_design, o.keep_speeds, o.prices, o.pause_swaps
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ConversionError("The output would overwrite the original file.")
    colours = _check_colours(o.colours)
    with _plain_errors(source.name), _open(source) as zin:
        src = _read_project(zin, source.name)
        if src.get("printer_settings_id") == target.machine:
            raise ConversionError(
                f"{source.name} is already set up for the {target.label}. "
                "Open it in your slicer directly; there is nothing to convert.")
        plan = _plan_for_plates(with_merge(plan or analyse(source, target, lib), merge),
                                zin, src, plates, target.toolheads)
        if max(plan.merge) > target.toolheads:
            raise ConversionError(
                f"This project uses {len(plan.filaments)} filaments and the {target.label} has "
                f"{target.toolheads}. Choose which toolhead each colour goes to.")

        job = _Conversion(zin, source, output, target, lib)
        job.report.warnings.extend(getattr(zin, "plateshift_notes", []))
        plate_of, plate_count = _plate_of_instances(job.model_settings)
        keep = _kept_plates(plates, plate_count)
        together = keep if keep is not None else list(range(plate_count))
        numbers, job.mixes = plan_mixes(plan) if mix_slicer(target) else ({}, [])
        settings = _rewrite_settings(src, lib, target, overrides or {}, plan, job.report, colours,
                                     process, keep_design, job.mixes, keep_speeds)
        _set_prices(settings, prices or {}, job.report)
        _check_diameters(src, settings, plan, job.report)
        old_box = _bed_box(src.get("printable_area"))
        new_box = _bed_box(settings.get("printable_area"))
        if keep is not None:
            plate_of, plate_count = job.choose_plates(keep, plate_of, plate_count, old_box)
            _pick_plates(settings, keep)
        job.report.plates_out = plate_count
        found = job.plan_pauses(plan, settings, plate_of) if pause_swaps else []
        try:
            if not found and _split_would_keep(plan, zin, src, together, target.toolheads):
                word = target.slot_word.lower()
                job.report.warnings.append(Problem(
                    f"colours were merged to fit {target.toolheads} {word}s, but every plate prints "
                    f"{target.toolheads} colours or fewer on its own: convert one file per plate to keep every colour",
                    SPLIT))
        except (ValueError, KeyError, IndexError, ET.ParseError):
            pass   # only a hint
        if target.toolheads == 1 and len(plan.filaments) > 1 and not found and not job.report.loads:
            job.report.warnings.append("all colours print in one filament on this printer")
        job.recolour(plan, numbers)
        job.drop_plate_maps()
        job.relocate(settings, old_box, new_box, plate_of, plate_count)
        _fit_prime_towers(settings, new_box, plate_count, max(plan.merge))
        job.clear_prime_towers(settings, new_box, plate_of, plate_count, max(plan.merge))
        if found:   # after the towers have settled, the pauses park over them
            job.write_pauses(found, plan, settings, _tower_parks(settings, plate_count, max(plan.merge)))
        job.fit_layer_profiles(settings)
        job.relabel(src, settings)
        job.check_fit(settings, new_box, plate_of, plate_count)
        job.drop_gcode()
        job.write(settings)
        r = job.report
        r.changes = (changes.kept_over_profile(src, r.process_values, set(r.kept))
                     + changes.compare(src, settings, set(r.carried), r.origins))
        return r
