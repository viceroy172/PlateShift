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
from xml.sax.saxutils import quoteattr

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


def project_settings(config: dict[str, str], wipe_tower: tuple[str, str] | None = None) -> dict:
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
    x, y = wipe_tower or (out.get("wipe_tower_x"), out.get("wipe_tower_y"))
    for key, value in (("wipe_tower_x", x), ("wipe_tower_y", y)):
        if value not in (None, ""):
            out[key] = [str(value)]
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
        verts = [vertices[i] for i in sorted(used, key=used.get)]
        meshes.append(b"<mesh><vertices>" + b"".join(verts) + b"</vertices><triangles>" + b"".join(tris)
                      + b"</triangles></mesh>")
    return meshes


def _metadata(key: str, value) -> str:
    return f"<metadata key={quoteattr(key)} value={quoteattr(str(value))}/>"


def _rebuild_model(model: bytes, objects: dict[str, dict]) -> tuple[bytes, str, dict[str, str]]:
    """(the main model, bambu's model_settings.config, old object id -> new)"""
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
        lines = [f'<object id="{{id}}">', _metadata("name", meta.get("name", f"Object {oid}"))]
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
        settings.append("\n".join(lines).replace("{id}", str(pid)))

    # the build: items now point at the new ids, and each is an instance on plate 1
    instances, seen = [], {}
    items = []
    for m in _ITEM.finditer(model):
        attrs = _attrs(m.group(1))
        old = attrs.get("objectid", "")
        if old not in new_id:
            continue
        n = seen.get(old, 0)
        seen[old] = n + 1
        rest = re.sub(rb'\bobjectid="[^"]*"', b'objectid="%s"' % new_id[old].encode(), m.group(1))
        items.append(b"<item" + rest.rstrip(b"/") + b"/>")
        instances.append(f'<model_instance>{_metadata("object_id", new_id[old])}{_metadata("instance_id", n)}'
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
    config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "\n".join(settings)
              + '\n<plate>\n' + _metadata("plater_id", 1) + _metadata("plater_name", "") + "\n"
              + "\n".join(instances) + "\n</plate>\n</config>\n")
    return out, config, new_id


def _custom_gcode(text: str) -> str | None:
    """prusaslicer's colour changes by height, the bambu way (one plate)"""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(text)
    codes = root.findall("code")
    if not codes:
        return None
    named = {"M600": "0", "M601": "1", "tool_change": "2"}
    lines = ['<?xml version="1.0" encoding="utf-8"?>', "<custom_gcodes_per_layer>", "<plate>",
             '<plate_info id="1"/>']
    for c in codes:
        kind = c.get("type") or named.get(c.get("gcode", ""), "4")
        lines.append(f'<layer top_z={quoteattr(c.get("print_z", "0"))} type={quoteattr(kind)} '
                     f'extruder={quoteattr(c.get("extruder", "1"))} color={quoteattr(c.get("color", ""))} '
                     f'extra={quoteattr(c.get("extra", ""))} gcode={quoteattr(c.get("gcode", ""))}/>')
    mode = root.find("mode")
    value = mode.get("value", "MultiAsSingle") if mode is not None else "MultiAsSingle"
    lines.append(f"<mode value={quoteattr(value)}/>")
    lines += ["</plate>", "</custom_gcodes_per_layer>", ""]
    return "\n".join(lines)


def _wipe_tower(text: str) -> tuple[str, str] | None:
    m = re.search(r'position_x="([^"]+)"\s+position_y="([^"]+)"', text)
    return (m.group(1), m.group(2)) if m else None


# --- the whole file ------------------------------------------------------------

def translate(zin: zipfile.ZipFile, target: Path) -> list[str]:
    """write the bambu-style project to target; returns notes on what didn't come across"""
    names = set(zin.namelist())
    config = read_config(zin.read(CONFIG).decode("utf-8", "replace"))
    tower = _wipe_tower(zin.read(WIPE_TOWER).decode("utf-8", "replace")) if WIPE_TOWER in names else None
    settings = project_settings(config, tower)
    objects = model_config(zin.read(MODEL_CONFIG).decode("utf-8", "replace")) if MODEL_CONFIG in names else {}
    model, model_settings, _ = _rebuild_model(zin.read(MAIN_MODEL), objects)
    notes = []
    if LAYERS in names or LAYER_RANGES in names:
        notes.append("the project's own layer heights per object weren't carried over")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as out:
        for name in ("[Content_Types].xml", "_rels/.rels"):
            if name in names:
                out.writestr(name, zin.read(name))
        out.writestr(MAIN_MODEL, model)
        out.writestr("Metadata/project_settings.config", json.dumps(settings, indent=4))
        out.writestr("Metadata/model_settings.config", model_settings)
        if CUSTOM_GCODE in names:
            xml = _custom_gcode(zin.read(CUSTOM_GCODE).decode("utf-8", "replace"))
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
