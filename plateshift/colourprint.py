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

from . import workers as workers_
from .colordb import ColorDB
from .colourmatch import RecipeMap
from .convert import ConversionError

BED = 256              # the project is made for a 256 mm bed; conversion moves it to the printer's
BASE_LAYER = 0.2       # the base prints in thicker layers; the colours in the database's own
FIRST_LAYER = 0.2


class ColourPrintError(ConversionError):
    pass


def check_printer(target, db: ColorDB) -> None:
    """the printer has to hold every filament at once (black behind the darks borrows a toolhead)"""
    needed = len(db.channels) - len(db.shares)
    if target.toolheads < needed:
        names = ", ".join(c.colour for i, c in enumerate(db.channels) if i not in db.shares)
        raise ColourPrintError(
            f"A colour print needs {needed} filaments loaded at once ({names}); the {target.label} "
            f"prints {target.toolheads}. Choose a printer with {needed} toolheads or slots.")


def heads_for(db: ColorDB, loaded: list[str]) -> list[int]:
    """the toolhead (from 1) for each of the database's colours, from the colours loaded in
    toolhead order ("white", "red", ...): the print is made for the printer as it is"""
    names = [n.strip().lower() for n in loaded]
    heads = []
    missing = []
    for i, channel in enumerate(db.channels):
        want = channel.colour.strip().lower()
        if i in db.shares:
            heads.append(0)          # filled in below: the toolhead it borrows
        elif want in names:
            heads.append(names.index(want) + 1)
        else:
            missing.append(channel.colour)
    if missing:
        needs = ", ".join(c.colour for i, c in enumerate(db.channels) if i not in db.shares)
        raise ColourPrintError(
            f"{', '.join(missing)} isn't loaded: the {db.name} colours need "
            f"{needs}; loaded: {', '.join(n.strip() for n in loaded)}.")
    for borrower, lender in db.shares.items():
        heads[borrower] = heads[lender]
    return heads


def default_heads(db: ColorDB) -> list[int]:
    """the toolheads in the set's own order, a borrowing channel on its lender's"""
    own = [i for i in range(len(db.channels)) if i not in db.shares]
    heads = [0] * len(db.channels)
    for n, i in enumerate(own, start=1):
        heads[i] = n
    for borrower, lender in db.shares.items():
        heads[borrower] = heads[lender]
    return heads


def source_heads(db: ColorDB, heads: list[int]) -> list[int]:
    """the filament number of each channel in the project before conversion: a channel sharing
    a toolhead is a filament of its own there (after the others), so it can be swapped in"""
    numbers = list(heads)
    extra = max((h for i, h in enumerate(heads) if i not in db.shares), default=0)
    for borrower in sorted(db.shares):
        extra += 1
        numbers[borrower] = extra
    return numbers


def merge_for(db: ColorDB, heads: list[int]) -> list[int] | None:
    """the toolhead for each of the project's filaments, for the conversion; None when no
    channel shares a toolhead (the project's own numbering is the toolheads then)"""
    if not db.shares:
        return None
    numbers = source_heads(db, heads)
    merge = list(range(1, max(numbers) + 1))
    for number, head in zip(numbers, heads, strict=True):
        merge[number - 1] = head
    return merge


# --- the mesh -----------------------------------------------------------------

def surface(cells: set[tuple[int, int, int]]) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, int]]]:
    """the outside of a set of unit cubes, as (vertices, triangles) in cube units, faces
    facing out. faces on the same plane are merged into rectangles, so a flat area of one
    colour is two triangles, not two per pixel.
    Adapted from ChromaPrint3D (Apache-2.0), core/src/geo/geo.cpp (Mesh::Build)"""
    if not cells:
        return [], []
    vertices: list[tuple[int, int, int]] = []
    index: dict[tuple[int, int, int], int] = {}
    triangles: list[tuple[int, int, int]] = []

    def vertex(p) -> int:
        p = tuple(p)
        if p not in index:
            index[p] = len(vertices)
            vertices.append(p)
        return index[p]

    # the faces between a cube and an empty place: only the cubes are looked at, not every
    # place in the box around them. planes[d][layer] = {(j, i): +1 facing +d, or -1}
    planes: list[dict[int, dict[tuple[int, int], int]]] = [{}, {}, {}]
    for cell in cells:
        x, y, z = cell
        for d, (up, down) in enumerate((((x + 1, y, z), (x - 1, y, z)), ((x, y + 1, z), (x, y - 1, z)),
                                        ((x, y, z + 1), (x, y, z - 1)))):
            u, v = (d + 1) % 3, (d + 2) % 3
            spot = (cell[v], cell[u])
            if up not in cells:
                planes[d].setdefault(cell[d] + 1, {})[spot] = 1
            if down not in cells:
                planes[d].setdefault(cell[d], {})[spot] = -1
    for d in range(3):
        u, v = (d + 1) % 3, (d + 2) % 3
        for layer in sorted(planes[d]):
            mask = planes[d][layer]
            # rectangles, row by row (j), left to right (i): as if scanning the whole plane
            for j, i in sorted(mask):
                sign = mask.get((j, i))
                if not sign:
                    continue
                w = 1
                while mask.get((j, i + w)) == sign:
                    w += 1
                h = 1
                while all(mask.get((j + h, i + k)) == sign for k in range(w)):
                    h += 1
                for jj in range(j, j + h):
                    for k in range(i, i + w):
                        del mask[(jj, k)]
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
    return vertices, triangles


PARALLEL_FROM = 20_000   # pixels: a picture this big is built on several cores


def _part_cells(key, recipes, width: int, height: int, base: int, colour_layers: int,
                bases=None, base_channel: int = 0) -> set:
    """one part's cubes (x, y, layer): a base's (key ("base", channel)), or one filament's; y
    counts up from the picture's bottom row"""
    top = base + colour_layers - 1
    cells: set = set()
    for n, recipe in enumerate(recipes):
        if recipe is None:
            continue
        x, y = n % width, height - 1 - n // width
        if isinstance(key, tuple):
            under = bases[n] if bases is not None and bases[n] is not None else base_channel
            if under == key[1]:
                cells.update((x, y, z) for z in range(base))
        else:
            cells.update((x, y, top - i) for i, channel in enumerate(recipe) if channel == key)
    return cells


def _part_mesh(job) -> str:
    """one part's mesh, as 3MF: in a process of its own when built on several cores"""
    key, number, recipes, width, height, base, colour_layers, pixel, layer, shift, bases, base_channel = job
    cells = _part_cells(key, recipes, width, height, base, colour_layers, bases, base_channel)
    return _mesh_xml(number, cells, pixel, layer, base, shift) if cells else ""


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
          centre: tuple[float, float] | None = None, workers: int | None = None) -> Path:
    """write the project: one object, a part per filament used and one for the base.
    heads: the toolhead (from 1) for each of the database's colours; in its order if not given.
    workers: processes to build the parts in (a big picture: all the cores; a small one: 1)"""
    heads = source_heads(db, heads or default_heads(db))
    cx, cy = centre or (BED / 2, BED / 2)   # where it sits on the bed
    pixel = pixel or db.line_width
    layer = db.layer_height
    name = escape(name)
    shift = (rmap.width * pixel / 2, rmap.height * pixel / 2)
    used = {channel for recipe in rmap.recipes if recipe is not None for channel in recipe}
    backings = sorted({db.base_channel} | {b for b in (rmap.bases or []) if b is not None},
                      key=lambda c: (c != db.base_channel, c))
    order: list = [("base", c) for c in backings] + [c for c in range(len(db.channels)) if c in used]
    if workers is None:
        workers = None if len(rmap.recipes) >= PARALLEL_FROM else 1
    built = workers_.map_all(_part_mesh, [(key, number, rmap.recipes, rmap.width, rmap.height, db.base_layers,
                                           db.colour_layers, pixel, layer, shift, rmap.bases, db.base_channel)
                                          for number, key in enumerate(order, start=1)], workers)
    meshes, settings_parts, components = [], [], []
    for number, (key, mesh) in enumerate(zip(order, built, strict=True), start=1):
        if not mesh:
            continue
        channel = key[1] if isinstance(key, tuple) else key
        info = db.channels[channel]
        if not isinstance(key, tuple):
            what = info.colour
        elif channel == db.base_channel:
            what = "Base"
        else:
            what = f"Base, {info.colour.lower()}"
        label = escape(what + (f" - {info.material}" if info.material else ""))
        meshes.append(mesh)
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
