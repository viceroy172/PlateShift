# SPDX-License-Identifier: AGPL-3.0-or-later
"""PrusaSlicer projects (Printables), turned into the Bambu-style project the rest of
PlateShift reads.

a prusaslicer 3mf keeps its settings as ini lines in Metadata/Slic3r_PE.config, its
objects and parts in Metadata/Slic3r_PE_model.config (parts are ranges of one object's
triangles), painting as slic3rpe:mmu_segmentation (the same encoding as bambu's
paint_color) and colour changes in Metadata/Prusa_Slicer_custom_gcode_per_print_z.xml.
translated() writes the same project the bambu way, settings renamed to orca's names,
into a temporary file that the conversion then reads like any other"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr, unescape

CONFIG = "Metadata/Slic3r_PE.config"
MODEL_CONFIG = "Metadata/Slic3r_PE_model.config"
CUSTOM_GCODE = "Metadata/Prusa_Slicer_custom_gcode_per_print_z.xml"
WIPE_TOWER = "Metadata/Prusa_Slicer_wipe_tower_information.xml"
THUMBNAIL = "Metadata/thumbnail.png"
LAYERS = "Metadata/Slic3r_PE_layers.txt"
LAYER_RANGES = "Metadata/Prusa_Slicer_layer_config_ranges.xml"
MAIN_MODEL = "3D/3dmodel.model"
# what bambu studio and orca write; a file that says it comes from them gets its
# settings read, not just its shapes
APPLICATION = "BambuStudio-02.02.00.85"

# prusaslicer name -> orca name, for the settings the conversion keeps
RENAMES = {
    "perimeters": "wall_loops",
    "top_solid_layers": "top_shell_layers",
    "bottom_solid_layers": "bottom_shell_layers",
    "top_solid_min_thickness": "top_shell_thickness",
    "bottom_solid_min_thickness": "bottom_shell_thickness",
    "perimeter_generator": "wall_generator",
    "only_one_perimeter_first_layer": "only_one_wall_first_layer",
    "thin_walls": "detect_thin_wall",
    "ensure_vertical_shell_thickness": "ensure_vertical_shell_thickness",
    "seam_position": "seam_position",
    "spiral_vase": "spiral_mode",
    "xy_size_compensation": "xy_contour_compensation",
    "interface_shells": "interface_shells",
    "fill_density": "sparse_infill_density",
    "fill_pattern": "sparse_infill_pattern",
    "top_fill_pattern": "top_surface_pattern",
    "bottom_fill_pattern": "bottom_surface_pattern",
    "solid_fill_pattern": "internal_solid_infill_pattern",
    "fill_angle": "infill_direction",
    "solid_infill_below_area": "minimum_sparse_infill_area",
    "support_material": "enable_support",
    "support_material_threshold": "support_threshold_angle",
    "support_material_buildplate_only": "support_on_build_plate_only",
    "support_material_contact_distance": "support_top_z_distance",
    "support_material_interface_layers": "support_interface_top_layers",
    "support_material_bottom_interface_layers": "support_interface_bottom_layers",
    "support_material_interface_pattern": "support_interface_pattern",
    "support_material_interface_spacing": "support_interface_spacing",
    "support_material_pattern": "support_base_pattern",
    "support_material_spacing": "support_base_pattern_spacing",
    "support_material_angle": "support_angle",
    "support_material_enforce_layers": "enforce_support_layers",
    "support_tree_angle": "tree_support_branch_angle",
    "support_tree_branch_diameter": "tree_support_branch_diameter",
    "raft_layers": "raft_layers",
    "raft_contact_distance": "raft_contact_distance",
    "raft_expansion": "raft_expansion",
    "raft_first_layer_density": "raft_first_layer_density",
    "raft_first_layer_expansion": "raft_first_layer_expansion",
    "support_material_extruder": "support_filament",
    "support_material_interface_extruder": "support_interface_filament",
    "perimeter_extruder": "wall_filament",
    "infill_extruder": "sparse_infill_filament",
    "solid_infill_extruder": "solid_infill_filament",
    "brim_type": "brim_type",
    "brim_width": "brim_width",
    "brim_separation": "brim_object_gap",
    "skirts": "skirt_loops",
    "skirt_distance": "skirt_distance",
    "skirt_height": "skirt_height",
    "ironing_type": "ironing_type",
    "ironing_flowrate": "ironing_flow",
    "ironing_spacing": "ironing_spacing",
    "fuzzy_skin": "fuzzy_skin",
    "fuzzy_skin_thickness": "fuzzy_skin_thickness",
    "fuzzy_skin_point_dist": "fuzzy_skin_point_distance",
    "layer_height": "layer_height",
    "first_layer_height": "initial_layer_print_height",
    "wipe_tower_x": "wipe_tower_x",
    "wipe_tower_y": "wipe_tower_y",
    "wipe_tower_width": "prime_tower_width",
    "wipe_tower": "enable_prime_tower",
}

# orca name -> {prusaslicer value: orca value}; values not listed are the same in both
VALUES = {
    "seam_position": {"rear": "back"},
    "sparse_infill_pattern": {"rectilinear": "zig-zag", "stars": "tri-hexagon"},
    "top_surface_pattern": {"rectilinear": "zig-zag", "monotoniclines": "monotonicline"},
    "bottom_surface_pattern": {"rectilinear": "zig-zag", "monotoniclines": "monotonicline"},
    "internal_solid_infill_pattern": {"rectilinear": "zig-zag", "monotoniclines": "monotonicline"},
    "support_base_pattern": {"rectilinear-grid": "rectilinear-grid"},
    "fuzzy_skin": {"external": "external", "all": "all", "none": "none"},
}

# percentages of the line width, or "auto" (0), aren't distances orca can use
_DISTANCES = {"support_top_z_distance", "brim_object_gap", "skirt_distance", "support_base_pattern_spacing",
              "support_interface_spacing", "xy_contour_compensation"}

# part types: prusaslicer -> bambu
SUBTYPES = {"ModelPart": "normal_part", "NegativeVolume": "negative_part", "ParameterModifier": "modifier_part",
            "SupportBlocker": "support_blocker", "SupportEnforcer": "support_enforcer"}

# painting: prusaslicer attribute -> bambu attribute
PAINT = ((b' slic3rpe:mmu_segmentation="', b' paint_color="'),
         (b' slic3rpe:custom_supports="', b' paint_supports="'),
         (b' slic3rpe:custom_seam="', b' paint_seam="'))

def _q(value) -> str:
    """an attribute value, always in double quotes: bambu's files and our readers expect them"""
    return quoteattr(str(value), {chr(34): "&quot;", chr(10): "&#10;", chr(13): "&#13;"})


_LINE = re.compile(r"^; (\w+) = (.*)$", re.M)
_OBJECT = re.compile(rb'<object\b([^>]*)>(.*?)</object>', re.S)
_ATTR = re.compile(rb'([\w:]+)="([^"]*)"')
_ITEM = re.compile(rb'<item\b([^>]*?)/?>')
_VERTEX = re.compile(rb'<vertex\b[^>]*/>')
_TRIANGLE = re.compile(rb'<triangle\b([^>]*?)/>')
_TRI_VERTS = re.compile(rb'\bv([123])="(\d+)"')


def is_prusa(names) -> bool:
    names = set(names)
    return CONFIG in names and "Metadata/project_settings.config" not in names


# --- the settings ------------------------------------------------------------

def read_config(text: str) -> dict[str, str]:
    """the '; key = value' lines prusaslicer writes at the end of its config"""
    return {m.group(1): m.group(2).strip() for m in _LINE.finditer(text)}


def split(value: str) -> list[str]:
    """a prusaslicer list: "a";"b" for text, 1,2 for numbers, #RRGGBB;#RRGGBB for colours"""
    if value is None or value == "":
        return []
    parts = value.split(";") if ";" in value or value.startswith('"') else value.split(",")
    return [p.strip().strip('"') for p in parts]


def _value(key: str, value: str) -> str:
    value = VALUES.get(key, {}).get(value, value)
    if key in ("enable_support", "spiral_mode", "detect_thin_wall", "interface_shells",
               "support_on_build_plate_only", "only_one_wall_first_layer", "enable_prime_tower"):
        return "1" if value in ("1", "true") else "0"
    return value


def _orca_settings(config: dict[str, str], keys=None) -> dict[str, str]:
    """the settings we carry, renamed; values orca can't take are left out"""
    out = {}
    for prusa, orca in RENAMES.items():
        if prusa not in config or (keys is not None and prusa not in keys):
            continue
        value = _value(orca, config[prusa])
        if orca in _DISTANCES and (value.endswith("%") or value == ""):
            continue
        out[orca] = value
    # one-of settings prusaslicer spreads over two
    if "ironing" in config and (keys is None or "ironing" in keys):
        if config["ironing"] in ("0", "false"):
            out["ironing_type"] = "no ironing"
    elif "ironing_type" in out and "ironing" not in config:
        out.pop("ironing_type")
    if "external_perimeters_first" in config and (keys is None or "external_perimeters_first" in keys):
        out["wall_sequence"] = ("outer wall/inner wall" if config["external_perimeters_first"] in ("1", "true")
                                else "inner wall/outer wall")
    if "support_material_style" in config and (keys is None or "support_material_style" in keys):
        tree = config["support_material_style"] == "organic"
        auto = config.get("support_material_auto", "1") in ("1", "true")
        out["support_type"] = f"{'tree' if tree else 'normal'}({'auto' if auto else 'manual'})"
    if "complete_objects" in config and (keys is None or "complete_objects" in keys):
        out["print_sequence"] = "by object" if config["complete_objects"] in ("1", "true") else "by layer"
    if "top_one_perimeter_type" in config and (keys is None or "top_one_perimeter_type" in keys):
        out["only_one_wall_top"] = "0" if config["top_one_perimeter_type"] == "none" else "1"
    # 0 means "the object's own" in both, so only real choices count
    for key in ("support_filament", "support_interface_filament", "wall_filament",
                "sparse_infill_filament", "solid_infill_filament"):
        if out.get(key) in ("0", "1"):
            out.pop(key)
    return out


def project_settings(config: dict[str, str], towers: list[tuple] | None = None) -> dict:
    """a bambu-style project_settings.config made from prusaslicer's"""
    names = split(config.get("filament_settings_id", ""))
    count = max(len(names), len(split(config.get("nozzle_diameter", ""))), 1)

    def per_filament(key: str, default: str) -> list[str]:
        values = split(config.get(key, ""))
        return [values[i] if i < len(values) and values[i] else (values[0] if values and values[0] else default)
                for i in range(count)]

    # the colour prusaslicer shows: the extruder's own colour if it has one, else the filament's
    filament = per_filament("filament_colour", "#FFFFFF")
    extruder = split(config.get("extruder_colour", ""))
    colours = [extruder[i] if i < len(extruder) and re.fullmatch(r"#[0-9A-Fa-f]{6}", extruder[i] or "")
               else filament[i] for i in range(count)]
    bed = split(config.get("bed_shape", "")) or ["0x0", "250x0", "250x210", "0x210"]
    out = {
        "from": "project",
        "version": "02.02.00.85",
        "printer_model": config.get("printer_model", ""),
        "printer_settings_id": config.get("printer_settings_id", "").strip('"'),
        "print_settings_id": config.get("print_settings_id", "").strip('"'),
        "filament_settings_id": [n or "" for n in per_filament("filament_settings_id", "")],
        "filament_type": per_filament("filament_type", "PLA"),
        "filament_colour": colours,
        "nozzle_temperature": per_filament("temperature", "215"),
        "nozzle_diameter": split(config.get("nozzle_diameter", "0.4"))[:1] or ["0.4"],
        "printable_area": bed,
        "printable_height": config.get("max_print_height", "250"),
    }
    out.update(_orca_settings(config))
    # the tower is placed per plate in bambu projects
    towers = towers or [(out.get("wipe_tower_x"), out.get("wipe_tower_y"))]
    for i, key in enumerate(("wipe_tower_x", "wipe_tower_y")):
        values = [str(t[i]) for t in towers if t[i] not in (None, "")]
        if len(values) == len(towers):
            out[key] = values
        else:
            out.pop(key, None)
    return out


# --- the objects ---------------------------------------------------------------

def _attrs(raw: bytes) -> dict[str, str]:
    return {k.decode(): v.decode("utf-8", "replace") for k, v in _ATTR.findall(raw)}


def model_config(text: str) -> dict[str, dict]:
    """object id -> {'meta': {...}, 'volumes': [{'first', 'last', 'meta': {...}}]}"""
    import xml.etree.ElementTree as ET
    found = {}
    for obj in ET.fromstring(text).findall("object"):
        meta = {m.get("key"): m.get("value", "") for m in obj.findall("metadata") if m.get("type") == "object"}
        volumes = []
        for v in obj.findall("volume"):
            volumes.append({"first": int(v.get("firstid", 0)), "last": int(v.get("lastid", -1)),
                            "meta": {m.get("key"): m.get("value", "") for m in v.findall("metadata")}})
        found[obj.get("id", "")] = {"meta": meta, "volumes": volumes}
    return found


def _split_mesh(body: bytes, volumes: list[dict]) -> list[bytes]:
    """an object's mesh cut into one mesh per part, each with only its own vertices"""
    vertices = _VERTEX.findall(body)
    triangles = _TRIANGLE.findall(body)
    meshes = []
    for v in volumes:
        used: dict[int, int] = {}
        tris = []
        for raw in triangles[v["first"]:v["last"] + 1]:
            ids = dict((k, int(n)) for k, n in _TRI_VERTS.findall(raw))
            for k in (b"1", b"2", b"3"):
                used.setdefault(ids[k], len(used))
            rest = _TRI_VERTS.sub(lambda m: b'v' + m.group(1) + b'="' + str(used[int(m.group(2))]).encode() + b'"',
                                  raw)
            tris.append(b"<triangle" + rest + b"/>")
        verts = [vertices[i] for i in sorted(used, key=used.__getitem__)]
        meshes.append(b"<mesh><vertices>" + b"".join(verts) + b"</vertices><triangles>" + b"".join(tris)
                      + b"</triangles></mesh>")
    return meshes


# --- beds (prusaslicer 2.9 can have several, bambu calls them plates) ----------

_QUADRANT = (2 ** 31 - 1) // 4


def _grid_index(x: int, y: int) -> int:
    """prusaslicer's number for the bed at grid position x, y: a spiral out from bed 0
    (BedsGrid::grid_coords2index)"""
    ax, ay = abs(x) + 1, abs(y) + 1
    a = max(ax, ay)
    if ax == a and ay == a:
        index = a * a - 1
    elif ax == a:
        index = a * a - 2 * (a - 1) + abs(y) - 1
    else:
        index = a * a - (a - 1) + abs(x) - 1
    quadrant = 0 if x >= 0 and y >= 0 else 1 if x >= 0 else 2 if y >= 0 else 3
    return quadrant * _QUADRANT + index


class Beds:
    """prusaslicer's beds: the size of one and the gap between them (MultipleBeds::bed_gap)"""

    def __init__(self, bed_shape: list[str]):
        points = [tuple(float(v) for v in p.split("x")) for p in bed_shape if "x" in p] or [(0, 0), (250, 210)]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        self.box = (min(xs), min(ys), max(xs), max(ys))
        width, depth = self.box[2] - self.box[0], self.box[3] - self.box[1]
        gap = min(100.0, (width * width + depth * depth) ** 0.5 * 0.3)
        self.size = (width, depth)
        self.stride = (width + gap, depth + gap)

    def of(self, x: float, y: float) -> tuple[int, tuple[float, float]]:
        """(the bed a point is on, that bed's offset from bed 0)"""
        cx, cy = (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2
        gx, gy = round((x - cx) / self.stride[0]), round((y - cy) / self.stride[1])
        return _grid_index(gx, gy), (gx * self.stride[0], gy * self.stride[1])

    def plate_offset(self, plate: int, plates: int) -> tuple[float, float]:
        """where bambu studio and orca put a plate (as convert._plate_centre)"""
        value = plates ** 0.5
        columns = round(value) + 1 if value > round(value) else round(value)
        row, col = divmod(plate, columns)
        return col * self.size[0] * 1.2, -row * self.size[1] * 1.2


_TRANSFORM = re.compile(rb'\btransform="([^"]*)"')


def _metadata(key: str, value) -> str:
    return f"<metadata key={_q(key)} value={_q(str(value))}/>"


def _rebuild_model(model: bytes, objects: dict[str, dict], beds: Beds | None = None,
                   ids: dict[str, str] | None = None) -> tuple[bytes, str, dict[int, int]]:
    """(the main model, bambu's model_settings.config, prusaslicer bed -> plate, 0-based).
    ids, if given, gets each prusaslicer object id -> the new one"""
    for old, new in PAINT:
        model = model.replace(old, new)
    resources, settings, new_id = [], [], {}
    next_id = 1
    for m in _OBJECT.finditer(model):
        attrs = _attrs(m.group(1))
        oid = attrs.get("id", "")
        info = objects.get(oid, {"meta": {}, "volumes": []})
        volumes = info["volumes"]
        meta = info["meta"]
        lines = ['<object id="{id}">', _metadata("name", meta.get("name", f"Object {oid}"))]
        extruder = meta.get("extruder", "0")
        if len(volumes) <= 1:
            if volumes and volumes[0]["meta"].get("extruder", "0") not in ("", "0") and extruder in ("", "0"):
                extruder = volumes[0]["meta"]["extruder"]
            pid = next_id
            next_id += 1
            resources.append(b'<object id="%d" type="model">' % pid + m.group(2) + b"</object>")
        else:
            parts = []
            for v, mesh in zip(volumes, _split_mesh(m.group(2), volumes)):
                part = next_id
                next_id += 1
                resources.append(b'<object id="%d" type="model">' % part + mesh + b"</object>")
                parts.append((part, v))
            pid = next_id
            next_id += 1
            resources.append(b'<object id="%d" type="model"><components>' % pid
                             + b"".join(b'<component objectid="%d"/>' % p for p, _ in parts)
                             + b"</components></object>")
            for part, v in parts:
                vm = v["meta"]
                lines.append(f'<part id="{part}" subtype="{SUBTYPES.get(vm.get("volume_type"), "normal_part")}">')
                lines.append(_metadata("name", vm.get("name", "")))
                if vm.get("extruder", "0") not in ("", "0"):
                    lines.append(_metadata("extruder", vm["extruder"]))
                for key, value in _orca_settings(vm).items():
                    lines.append(_metadata(key, value))
                lines.append("</part>")
        if extruder not in ("", "0"):
            lines.insert(2, _metadata("extruder", extruder))
        for key, value in _orca_settings(meta).items():
            lines.insert(2, _metadata(key, value))
        lines.append("</object>")
        new_id[oid] = str(pid)
        if ids is not None:
            ids[oid] = str(pid)
        settings.append("\n".join(lines).replace("{id}", str(pid)))

    # the build: items now point at the new ids; each is an instance on the plate made
    # from its prusaslicer bed
    beds = beds or Beds([])
    placed: list = []
    seen: dict[str, int] = {}
    for m in _ITEM.finditer(model):
        attrs = _attrs(m.group(1))
        old_id = attrs.get("objectid", "")
        if old_id not in new_id:
            continue
        n = seen.get(old_id, 0)
        seen[old_id] = n + 1
        rest = re.sub(rb'\bobjectid="[^"]*"', b'objectid="%s"' % new_id[old_id].encode(), m.group(1))
        numbers = (attrs.get("transform") or "1 0 0 0 1 0 0 0 1 0 0 0").split()
        bed, shift = beds.of(float(numbers[9]), float(numbers[10])) if len(numbers) == 12 else (0, (0, 0))
        placed.append((rest, new_id[old_id], n, bed, shift, numbers))
    plate_of = {bed: plate for plate, bed in enumerate(sorted({p[3] for p in placed}))}
    items: list = []
    instances: dict[int, list] = {plate: [] for plate in plate_of.values()}
    for rest, oid, n, bed, shift, numbers in placed:
        plate = plate_of[bed]
        if len(plate_of) > 1 and len(numbers) == 12:
            ox, oy = beds.plate_offset(plate, len(plate_of))
            numbers[9] = f"{float(numbers[9]) - shift[0] + ox:.6g}"
            numbers[10] = f"{float(numbers[10]) - shift[1] + oy:.6g}"
            rest = _TRANSFORM.sub(b'transform="' + " ".join(numbers).encode() + b'"', rest)
        items.append(b"<item" + rest.rstrip(b"/") + b"/>")
        instances[plate].append(f'<model_instance>{_metadata("object_id", oid)}{_metadata("instance_id", n)}'
                                f'</model_instance>')
    head_end = model.find(b"<resources")
    head = model[:head_end] if head_end >= 0 else b'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter">'
    head = re.sub(rb'<metadata name="Application">[^<]*</metadata>',
                  b'<metadata name="Application">' + APPLICATION.encode() + b"</metadata>", head)
    if b'name="Application"' not in head:
        head = re.sub(rb"(<model\b[^>]*>)", rb'\1\n <metadata name="Application">' + APPLICATION.encode()
                      + b"</metadata>", head, count=1)
    # without this orca would take it for prusaslicer's file again and read only the shapes
    head = re.sub(rb'\s*<metadata name="slic3rpe:Version3mf">[^<]*</metadata>', b"", head)
    out = (head + b"<resources>\n" + b"\n".join(resources) + b"\n</resources>\n<build>\n"
           + b"\n".join(items) + b"\n</build>\n</model>\n")
    plates = "".join(f'\n<plate>\n{_metadata("plater_id", plate + 1)}{_metadata("plater_name", "")}\n'
                     + "\n".join(instances[plate]) + "\n</plate>" for plate in sorted(instances))
    config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "\n".join(settings)
              + plates + "\n</config>\n")
    return out, config, plate_of


_BED_BLOCK = re.compile(r"<custom_gcodes_per_print_z\b([^>]*)>(.*?)</custom_gcodes_per_print_z>", re.S)
_CODE = re.compile(r"<code\b([^>]*?)/?>")
_MODE = re.compile(r'<mode\b[^>]*\bvalue="([^"]*)"')
_TOWER = re.compile(r"<wipe_tower_information\b([^>]*?)/?>")


def _xml_attrs(raw: str) -> dict[str, str]:
    return {k: unescape(v, {"&quot;": '"', "&apos;": "'"}) for k, v in re.findall(r'([\w:]+)="([^"]*)"', raw)}


def _bed_number(attrs: dict) -> int:
    try:
        return int(attrs.get("bed_idx", 0))
    except ValueError:
        return 0


def _custom_gcode(text: str, plate_of: dict[int, int]) -> str | None:
    """prusaslicer's colour changes by height, the bambu way: a block per plate"""
    named = {"M600": "0", "M601": "1", "tool_change": "2"}
    blocks = []
    for b in _BED_BLOCK.finditer(text):
        plate = plate_of.get(_bed_number(_xml_attrs(b.group(1))))
        codes = [_xml_attrs(c.group(1)) for c in _CODE.finditer(b.group(2))]
        if plate is None or not codes:
            continue
        lines = ["<plate>", f'<plate_info id="{plate + 1}"/>']
        for c in codes:
            kind = c.get("type") or named.get(c.get("gcode", ""), "4")
            lines.append(f'<layer top_z={_q(c.get("print_z", "0"))} type={_q(kind)} '
                         f'extruder={_q(c.get("extruder", "1"))} color={_q(c.get("color", ""))} '
                         f'extra={_q(c.get("extra", ""))} gcode={_q(c.get("gcode", ""))}/>')
        mode = _MODE.search(b.group(2))
        lines.append(f"<mode value={_q(mode.group(1) if mode else 'MultiAsSingle')}/>")
        lines.append("</plate>")
        blocks.append((plate, lines))
    if not blocks:
        return None
    out = ['<?xml version="1.0" encoding="utf-8"?>', "<custom_gcodes_per_layer>"]
    for _, lines in sorted(blocks):
        out += lines
    return "\n".join(out + ["</custom_gcodes_per_layer>", ""])


def _wipe_towers(text: str) -> dict[int, tuple[str, str]]:
    """prusaslicer bed -> where its prime tower is"""
    found = {}
    for m in _TOWER.finditer(text):
        a = _xml_attrs(m.group(1))
        if "position_x" in a and "position_y" in a:
            found[_bed_number(a)] = (a["position_x"], a["position_y"])
    return found


# --- layer heights per object -------------------------------------------------

BAMBU_LAYERS = "Metadata/layer_heights_profile.txt"
BAMBU_LAYER_RANGES = "Metadata/layer_config_ranges.xml"
_PROFILE = re.compile(r"^object_id=(\d+)\|(.*)$", re.MULTILINE)
_RANGE_OBJECT = re.compile(r'<object\b[^>]*\bid="(\d+)"[^>]*>(.*?)</object>', re.S)
_RANGE = re.compile(r"<range\b([^>]*)>(.*?)</range>", re.S)
_OPTION = re.compile(r'<option\b[^>]*\bopt_key="([^"]+)"[^>]*>([^<]*)</option>')
# kept in a height range as they are: the same name and meaning in orca
RANGE_KEYS = ("layer_height", "extruder")


def object_order(model: str) -> list[str]:
    """object ids in the order bambu studio and orca number them for per-object files
    like the layer heights: as the build first uses each"""
    order: list[str] = []
    for m in re.finditer(r'<item\b[^>]*?\bobjectid="([^"]+)"', model):
        if m.group(1) not in order:
            order.append(m.group(1))
    return order


def renumber_profiles(text: str, number: dict[int, int]) -> str | None:
    """layer height profiles ("object_id=N|z;h;...") with each object's number changed;
    objects not in number are left out. None if none are left"""
    lines = [f"object_id={number[int(m.group(1))]}|{m.group(2).strip()}" for m in _PROFILE.finditer(text)
             if int(m.group(1)) in number]
    return "\n".join(sorted(lines, key=lambda line: int(line[10:line.index("|")]))) + "\n" if lines else None


def renumber_ranges(text: str, number: dict[int, int], translate: bool = False) -> str | None:
    """height ranges with their own settings, with each object's number changed; from
    prusaslicer (translate) the settings are renamed for orca and ones it lacks left out"""
    objects = []
    for m in _RANGE_OBJECT.finditer(text):
        if int(m.group(1)) not in number:
            continue
        ranges = []
        for r in _RANGE.finditer(m.group(2)):
            options = {k: unescape(v) for k, v in _OPTION.findall(r.group(2))}
            if translate:
                options = {**{k: v for k, v in options.items() if k in RANGE_KEYS}, **_orca_settings(options)}
            a = _xml_attrs(r.group(1))
            lines = [f'  <range min_z={_q(a.get("min_z", "0"))} max_z={_q(a.get("max_z", "0"))}>']
            lines += [f"   <option opt_key={_q(k)}>{escape(v)}</option>" for k, v in options.items()]
            ranges.append("\n".join(lines + ["  </range>"]))
        if ranges:
            objects.append((number[int(m.group(1))], f' <object id="{number[int(m.group(1))]}">\n'
                            + "\n".join(ranges) + "\n </object>"))
    if not objects:
        return None
    return ('<?xml version="1.0" encoding="utf-8"?>\n<objects>\n'
            + "\n".join(text for _, text in sorted(objects)) + "\n</objects>\n")


# --- the whole file ------------------------------------------------------------

def translate(zin: zipfile.ZipFile, target: Path) -> list[str]:
    """write the bambu-style project to target; returns notes on what didn't come across"""
    names = set(zin.namelist())
    config = read_config(zin.read(CONFIG).decode("utf-8", "replace"))
    objects = model_config(zin.read(MODEL_CONFIG).decode("utf-8", "replace")) if MODEL_CONFIG in names else {}
    beds = Beds(split(config.get("bed_shape", "")))
    ids: dict[str, str] = {}
    original = zin.read(MAIN_MODEL)
    model, model_settings, plate_of = _rebuild_model(original, objects, beds, ids)
    towers = _wipe_towers(zin.read(WIPE_TOWER).decode("utf-8", "replace")) if WIPE_TOWER in names else {}
    default = towers.get(0) or (config.get("wipe_tower_x"), config.get("wipe_tower_y"))
    settings = project_settings(config, [towers.get(bed, default) for bed in sorted(plate_of)] or [default])
    notes: list[str] = []
    # prusaslicer numbers objects in the order they're listed, orca as the build uses them
    order = object_order(model.decode("utf-8", "replace"))
    listed = [_attrs(m.group(1)).get("id", "") for m in _OBJECT.finditer(original)]
    number = {n: order.index(ids[oid]) + 1 for n, oid in enumerate(listed, start=1)
              if oid in ids and ids[oid] in order}
    layers = renumber_profiles(zin.read(LAYERS).decode("utf-8", "replace"), number) if LAYERS in names else None
    ranges = (renumber_ranges(zin.read(LAYER_RANGES).decode("utf-8", "replace"), number, translate=True)
              if LAYER_RANGES in names else None)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as out:
        for name in ("[Content_Types].xml", "_rels/.rels"):
            if name in names:
                out.writestr(name, zin.read(name))
        out.writestr(MAIN_MODEL, model)
        out.writestr("Metadata/project_settings.config", json.dumps(settings, indent=4))
        out.writestr("Metadata/model_settings.config", model_settings)
        if layers:
            out.writestr(BAMBU_LAYERS, layers)
        if ranges:
            out.writestr(BAMBU_LAYER_RANGES, ranges)
        if CUSTOM_GCODE in names:
            xml = _custom_gcode(zin.read(CUSTOM_GCODE).decode("utf-8", "replace"), plate_of)
            if xml:
                out.writestr("Metadata/custom_gcode_per_layer.xml", xml)
        if THUMBNAIL in names:
            png = zin.read(THUMBNAIL)
            out.writestr("Metadata/plate_1.png", png)
            out.writestr(THUMBNAIL, png)
    return notes


def _cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "PlateShift" / "prusaslicer"


def translated(source: Path, zin: zipfile.ZipFile) -> tuple[Path, list[str]]:
    """the bambu-style copy of a prusaslicer project, made once per version of the file"""
    source = Path(source)
    stat = source.stat()
    key = hashlib.sha1(f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:16]
    folder = _cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{key}.3mf"
    notes_file = folder / f"{key}.json"
    if target.exists() and notes_file.exists():
        return target, json.loads(notes_file.read_text(encoding="utf-8"))
    # only the latest few are kept: big models make big copies
    for old in sorted(folder.glob("*.3mf"), key=lambda p: p.stat().st_mtime)[:-4]:
        for path in (old, old.with_suffix(".json")):
            try:
                path.unlink()
            except OSError:
                pass
    partial = target.with_suffix(".part")
    notes = translate(zin, partial)
    os.replace(partial, target)
    notes_file.write_text(json.dumps(notes), encoding="utf-8")
    return target, notes
