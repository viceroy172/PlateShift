# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plates: which ones are kept, where objects go on them, their names and pictures."""

from __future__ import annotations

import json
import math
import re
import zipfile
from pathlib import Path

from .. import fit, heights, preview, render
from ..printers import Target
from . import text
from .archive import _open, _plain_errors, _read_models
from .common import (
    CUSTOM_GCODE,
    MAIN_MODEL,
    MODEL_SETTINGS,
    PER_PLATE,
    PLATE_GAP,
    PROJECT_SETTINGS,
    ConversionError,
    _as_float,
    _as_list,
    _plain_colour,
    repaired,
    settings_root,
)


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



def _plate_of_instances(model_settings: str | None) -> tuple[dict[tuple[str, str], int], int]:
    if not model_settings:
        return {}, 1
    root = settings_root(model_settings)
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
    for obj in settings_root(model_settings).findall("object"):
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
    plates = settings_root(model_settings).findall("plate")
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


def design_texts(source: Path) -> tuple[list[text.Editable], dict[str, str]]:
    """the text in a project that may be changed while converting, with the plates it's on,
    and the project's models (to check a font against)"""
    source = Path(source)
    with _plain_errors(source.name), _open(source) as zin:
        settings = repaired(zin.read(MODEL_SETTINGS).decode("utf-8")) if MODEL_SETTINGS in zin.namelist() else None
        if not settings or ("<text_info" not in settings and "<slic3rpe:text" not in settings):
            return [], {}
        models = _read_models(zin)
        found = text.find(models, settings)
        plate_of, _ = _plate_of_instances(settings)
        for item in found:
            owners = {o for o, _ in item.parts}
            item.plates = sorted({p + 1 for (o, _), p in plate_of.items() if o in owners})
        used = {item.key.rsplit("#", 1)[0] for item in found}
        return (_in_reading_order(found, {n: xml for n, xml in models.items() if n in used or n == MAIN_MODEL},
                                  plate_of),
                {n: xml for n, xml in models.items() if n in used})


ROW = 5.0    # mm: texts closer than this up and down are side by side


def _in_reading_order(found: list[text.Editable], models: dict[str, str], plate_of: dict) -> list[text.Editable]:
    """plate by plate, and on each from the back of the bed to the front, left to right: as
    the plate's picture shows them. one that's on no plate comes last"""
    spots: dict[str, tuple[int, float, float]] = {}    # plate, -y, x of each text's first copy
    try:
        objects = fit._parse_all(models)
        for oid, plate, matrix, _ in fit._items(models, MAIN_MODEL, plate_of, objects):
            for (where, number), at in fit._placed(objects, (MAIN_MODEL, oid), matrix):
                low, high = objects[(where, number)][1]
                x, y, _ = fit._apply(at, [(a + b) / 2 for a, b in zip(low, high, strict=True)])
                key = f"{where}#{number}"
                spots[key] = min(spots.get(key, (plate, -y, x)), (plate, -y, x))
    except (ValueError, KeyError):
        pass    # by plate alone
    nowhere = (len(plate_of) + 1, 0.0, 0.0)
    placed = sorted(found, key=lambda t: spots.get(t.key, (t.plates[0] - 1, 0.0, 0.0) if t.plates else nowhere))
    order, row, last = {}, 0, None
    for item in placed:
        plate, y, x = spots.get(item.key, nowhere)
        if last is None or plate != last[0] or y - last[1] > ROW:
            row, last = row + 1, (plate, y)
        order[item.key] = (row, x)
    return sorted(placed, key=lambda t: order[t.key])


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
