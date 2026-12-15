# SPDX-License-Identifier: AGPL-3.0-or-later
"""A picture as a flat colour print: a white base, then thin layers of 4 filaments
stacked so that, lit from above, each pixel shows the colour asked for.

Writes a Bambu Studio style project (one object, one part per filament) that the
usual conversion then takes to the chosen printer. Printed face up: the base on
the bed, the picture seen from above, the top of the picture at the back. The
layout is ChromaPrint3D's (Apache-2.0, (c) neroued)."""
from __future__ import annotations

import json
import zipfile
from html import escape
from pathlib import Path

from .colordb import ColorDB
from .colourmatch import RecipeMap
from .convert import ConversionError

BED = 256              # the project is made for a 256 mm bed; conversion moves it to the printer's
BASE_LAYER = 0.2       # the base prints in thicker layers; the colours in the database's own
FIRST_LAYER = 0.2


class ColourPrintError(ConversionError):
    pass


def check_printer(target, db: ColorDB) -> None:
    """the printer has to hold every filament at once"""
    needed = len(db.channels)
    if target.toolheads < needed:
        names = ", ".join(c.colour for c in db.channels)
        raise ColourPrintError(
            f"A colour print needs {needed} filaments loaded at once ({names}); the {target.label} "
            f"prints {target.toolheads}. Choose a printer with {needed} toolheads or slots.")


def heads_for(db: ColorDB, loaded: list[str]) -> list[int]:
    """the toolhead (from 1) for each of the database's colours, from the colours loaded in
    toolhead order ("white", "red", ...): the print is made for the printer as it is"""
    names = [n.strip().lower() for n in loaded]
    heads = []
    missing = []
    for channel in db.channels:
        want = channel.colour.strip().lower()
        if want in names:
            heads.append(names.index(want) + 1)
        else:
            missing.append(channel.colour)
    if missing:
        raise ColourPrintError(
            f"{', '.join(missing)} isn't loaded: the {db.name} colours need "
            f"{', '.join(c.colour for c in db.channels)}; loaded: {', '.join(n.strip() for n in loaded)}.")
    return heads


# --- the mesh -----------------------------------------------------------------

def surface(cells: set[tuple[int, int, int]]) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, int]]]:
    """the outside of a set of unit cubes, as (vertices, triangles) in cube units, faces
    facing out. faces on the same plane are merged into rectangles, so a flat area of one
    colour is two triangles, not two per pixel.
    Adapted from ChromaPrint3D (Apache-2.0), core/src/geo/geo.cpp (Mesh::Build)"""
    if not cells:
        return [], []
    dims = [max(c[i] for c in cells) + 1 for i in range(3)]
    vertices: list[tuple[int, int, int]] = []
    index: dict[tuple[int, int, int], int] = {}
    triangles: list[tuple[int, int, int]] = []

    def vertex(p) -> int:
        p = tuple(p)
        if p not in index:
            index[p] = len(vertices)
            vertices.append(p)
        return index[p]

    for d in range(3):
        u, v = (d + 1) % 3, (d + 2) % 3
        size_u, size_v = dims[u], dims[v]
        for layer in range(dims[d] + 1):
            # +1: a face here looks towards +d (the cube below is filled, the one above isn't)
            mask = [0] * (size_u * size_v)
            point = [0, 0, 0]
            for j in range(size_v):
                point[v] = j
                for i in range(size_u):
                    point[u] = i
                    point[d] = layer - 1
                    below = layer > 0 and tuple(point) in cells
                    point[d] = layer
                    above = layer < dims[d] and tuple(point) in cells
                    if below != above:
                        mask[j * size_u + i] = 1 if below else -1
            for j in range(size_v):
                i = 0
                while i < size_u:
                    sign = mask[j * size_u + i]
                    if not sign:
                        i += 1
                        continue
                    w = 1
                    while i + w < size_u and mask[j * size_u + i + w] == sign:
                        w += 1
                    h = 1
                    while j + h < size_v and all(mask[(j + h) * size_u + i + k] == sign for k in range(w)):
                        h += 1
                    for jj in range(j, j + h):
                        for k in range(i, i + w):
                            mask[jj * size_u + k] = 0
                    corner = [0, 0, 0]
                    corner[d], corner[u], corner[v] = layer, i, j
                    du = [0, 0, 0]
                    du[u] = w
                    dv = [0, 0, 0]
                    dv[v] = h
                    a = vertex(corner)
                    b = vertex([corner[n] + du[n] for n in range(3)])
                    c = vertex([corner[n] + du[n] + dv[n] for n in range(3)])
                    e = vertex([corner[n] + dv[n] for n in range(3)])
                    # u x v points along +d
                    if sign > 0:
                        triangles += [(a, b, c), (a, c, e)]
                    else:
                        triangles += [(a, c, b), (a, e, c)]
                    i += w
    return vertices, triangles


def _cells(rmap: RecipeMap, db: ColorDB) -> dict[str | int, set]:
    """part name -> its cubes (x, y, layer); y counts up from the picture's bottom row"""
    base = db.base_layers
    top = base + db.colour_layers - 1
    parts: dict[str | int, set] = {"base": set()}
    for n, recipe in enumerate(rmap.recipes):
        if recipe is None:
            continue
        x, y = n % rmap.width, rmap.height - 1 - n // rmap.width
        for z in range(base):
            parts["base"].add((x, y, z))
        for i, channel in enumerate(recipe):     # recipe[0] is the top layer
            parts.setdefault(channel, set()).add((x, y, top - i))
    return parts


# --- the project --------------------------------------------------------------

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="png" ContentType="image/png"/>
</Types>
"""
RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""
OBJECTS = "3D/Objects/colour_print.model"
CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PRODUCTION = "http://schemas.microsoft.com/3dmanufacturing/production/1.0"


def _num(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def _mesh_xml(object_id: int, cells: set, pixel: float, layer: float, base_layers: int,
              shift: tuple[float, float]) -> str:
    verts, tris = surface(cells)

    def z_of(k: int) -> float:
        return k * layer

    out = [f' <object id="{object_id}" type="model">\n  <mesh>\n   <vertices>\n']
    out += [f'    <vertex x="{_num(x * pixel - shift[0])}" y="{_num(y * pixel - shift[1])}" z="{_num(z_of(z))}"/>\n'
            for x, y, z in verts]
    out.append("   </vertices>\n   <triangles>\n")
    out += [f'    <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a, b, c in tris]
    out.append("   </triangles>\n  </mesh>\n </object>\n")
    return "".join(out)


def _settings(db: ColorDB, pixel: float, heads: list[int]) -> dict:
    material = "PETG" if db.material.startswith("PETG") else "PLA"
    n = max(heads)
    colours = ["#808080"] * n
    for channel, head in zip(db.channels, heads):
        colours[head - 1] = channel.hex
    width = _num(pixel)
    return {
        "printer_model": "Bambu Lab X1 Carbon",
        "printer_settings_id": "Bambu Lab X1 Carbon 0.4 nozzle",
        "print_settings_id": "0.08mm Extra Fine @BBL X1C",
        "nozzle_diameter": ["0.4"],
        "printable_area": ["0x0", f"{BED}x0", f"{BED}x{BED}", f"0x{BED}"],
        "printable_height": "250",
        "filament_settings_id": [f"Generic {material} @BBL X1C"] * n,
        "filament_type": [material] * n,
        "filament_colour": colours,
        "nozzle_temperature": ["245" if material == "PETG" else "220"] * n,
        "layer_height": _num(db.layer_height),
        "initial_layer_print_height": _num(FIRST_LAYER),
        "line_width": width, "outer_wall_line_width": width, "inner_wall_line_width": width,
        "top_surface_line_width": width, "internal_solid_infill_line_width": width,
        "sparse_infill_line_width": width,
        # every layer solid: a colour layer with infill gaps shows them
        "top_shell_layers": "9", "bottom_shell_layers": "7", "top_shell_thickness": "0.8",
        "sparse_infill_density": "15%", "wall_loops": "2", "only_one_wall_top": "1",
        "top_surface_pattern": "monotonicline", "bottom_surface_pattern": "monotonic",
        "seam_position": "aligned", "ironing_type": "no ironing", "enable_support": "0",
        "brim_type": "no_brim", "enable_prime_tower": "1", "interface_shells": "0",
        "adaptive_layer_height": "0",
        "version": "02.02.00.85",
        "from": "project",
    }


def build(rmap: RecipeMap, db: ColorDB, path: Path, pixel: float | None = None,
          name: str = "Colour print", heads: list[int] | None = None,
          centre: tuple[float, float] | None = None) -> Path:
    """write the project: one object, a part per filament used and one for the base.
    heads: the toolhead (from 1) for each of the database's colours; in its order if not given"""
    heads = heads or [i + 1 for i in range(len(db.channels))]
    cx, cy = centre or (BED / 2, BED / 2)   # where it sits on the bed
    pixel = pixel or db.line_width
    layer = db.layer_height
    name = escape(name)
    parts = _cells(rmap, db)
    shift = (rmap.width * pixel / 2, rmap.height * pixel / 2)
    order = ["base"] + [c for c in range(len(db.channels)) if c in parts]
    meshes, settings_parts, components = [], [], []
    for number, key in enumerate(order, start=1):
        if not parts[key]:
            continue
        channel = db.base_channel if isinstance(key, str) else key
        info = db.channels[channel]
        label = escape(("Base" if key == "base" else info.colour) + (f" - {info.material}" if info.material else ""))
        meshes.append(_mesh_xml(number, parts[key], pixel, layer, db.base_layers, shift))
        components.append(f'    <component p:path="/{OBJECTS}" objectid="{number}" '
                          'transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n')
        settings_parts.append(
            f'    <part id="{number}" subtype="normal_part">\n'
            f'      <metadata key="name" value="{label}"/>\n'
            f'      <metadata key="extruder" value="{heads[channel]}"/>\n'
            f'    </part>\n')
    main_id = len(order) + 1
    objects = (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="{CORE}">\n'
               f' <resources>\n{"".join(meshes)} </resources>\n <build/>\n</model>\n')
    model = (f'<?xml version="1.0" encoding="UTF-8"?>\n'
             f'<model unit="millimeter" xml:lang="en-US" xmlns="{CORE}" xmlns:p="{PRODUCTION}" '
             f'requiredextensions="p">\n'
             ' <metadata name="Application">BambuStudio-02.02.00.85</metadata>\n'
             f' <metadata name="Title">{name}</metadata>\n'
             f' <resources>\n  <object id="{main_id}" type="model">\n   <components>\n'
             f'{"".join(components)}   </components>\n  </object>\n </resources>\n'
             f' <build>\n  <item objectid="{main_id}" transform="1 0 0 0 1 0 0 0 1 {cx:g} {cy:g} 0" '
             'printable="1"/>\n </build>\n</model>\n')
    model_rels = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                  '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
                  f' <Relationship Target="/{OBJECTS}" Id="rel-1" '
                  'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>\n')
    model_settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'
        f'  <object id="{main_id}">\n    <metadata key="name" value="{name}"/>\n'
        f'    <metadata key="extruder" value="{heads[db.base_channel]}"/>\n'
        f'{"".join(settings_parts)}  </object>\n'
        '  <plate>\n    <metadata key="plater_id" value="1"/>\n'
        f'    <model_instance>\n      <metadata key="object_id" value="{main_id}"/>\n'
        '      <metadata key="instance_id" value="0"/>\n    </model_instance>\n  </plate>\n</config>\n')
    base_top = db.base_layers * layer
    ranges = ""
    if db.base_layers and BASE_LAYER > layer and abs(base_top / BASE_LAYER - round(base_top / BASE_LAYER)) < 1e-6:
        # the base in 0.2 mm layers ends exactly where the colour layers start
        ranges = ('<?xml version="1.0" encoding="UTF-8"?>\n<objects>\n <object id="1">\n'
                  f'  <range min_z="0" max_z="{_num(base_top)}">\n'
                  '   <option opt_key="extruder">0</option>\n'
                  f'   <option opt_key="layer_height">{_num(BASE_LAYER)}</option>\n'
                  '  </range>\n </object>\n</objects>\n')
    path = Path(path)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("3D/3dmodel.model", model)
        z.writestr("3D/_rels/3dmodel.model.rels", model_rels)
        z.writestr(OBJECTS, objects)
        z.writestr("Metadata/model_settings.config", model_settings)
        z.writestr("Metadata/project_settings.config", json.dumps(_settings(db, pixel, heads), indent=4))
        if ranges:
            z.writestr("Metadata/layer_config_ranges.xml", ranges)
    return path
