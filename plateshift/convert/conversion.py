# SPDX-License-Identifier: AGPL-3.0-or-later
"""Writing the converted project."""

from __future__ import annotations

import dataclasses
import json
import math
import re
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .. import changes, fit, heights, paint, prusa, render, units
from ..printers import Target
from ..profiles import ProfileLibrary
from .archive import _model_entries, _open, _plain_errors, _read_project
from .common import (
    CUSTOM_GCODE,
    CUT_INFO,
    FILAMENT_SEQUENCE,
    GCODE_ENTRY,
    MAIN_MODEL,
    MODEL_SETTINGS,
    MODEL_SETTINGS_RELS,
    PROJECT_SETTINGS,
    SLICE_INFO,
    SPLIT,
    ConversionError,
    ConvertOptions,
    Mix,
    Plan,
    Problem,
    Report,
    _as_float,
    _as_list,
    _first,
    _plain_colour,
    mix_slicer,
    repaired,
)
from .mixes import _unmixed, plan_mixes
from .planning import _group, _lead, with_merge
from .plates import (
    _ATTR,
    _ITEM,
    _ITEM_LINE,
    _PLATE_ENTRY,
    _PLATE_FILE,
    MODEL_RELS,
    _bed_box,
    _drop_gcode_rels,
    _kept_plates,
    _label_model,
    _move_build_items,
    _object_names,
    _pick_plates,
    _plate_centre,
    _plate_columns,
    _plate_of_instances,
    _remap_numbers,
    _renumber_blocks,
    first_layer_into,
)
from .project import (
    _EXTRUDER_META,
    _PLATE_MAPS,
    _layer_heights,
    _plan_for_plates,
    _spans,
    _split_would_keep,
    analyse,
)
from .settings import _rewrite_settings
from .text import change, editable, find
from .tower import (
    _clear_prime_towers,
    _fit_prime_towers,
    _has_prime_tower,
    _move_prime_towers,
    _tower_parks,
    tower_needs,
)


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
        self.together: set[frozenset[str]] | None = None    # objects the design overlaps
        self.report = Report(source, output, "", "")
        self._to_millimetres()
        self.model_settings = (zin.read(MODEL_SETTINGS).decode("utf-8")
                               if MODEL_SETTINGS in self.entries else None)
        self.model_settings_changed = False
        if self.model_settings is not None and (fixed := repaired(self.model_settings)) != self.model_settings:
            self.model_settings = fixed
            self.model_settings_changed = True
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
        ranges = None
        if heights.own_layer_heights(self.model_settings, self.entries):
            texts = {n: self.current(n) for n in (heights.RANGES, heights.PROFILE) if n in self.entries}
            ranges = heights.simple_ranges(self.model_settings, texts)
            if ranges is None:
                self.report.warnings.append("no pauses to swap filament: some objects have their own "
                                            "layer heights")
                return []
        xml = self.current(CUSTOM_GCODE) if CUSTOM_GCODE in self.entries else None
        events = heights.layer_events(xml)
        toolhead_of = {f.index: h for f, h in zip(plan.filaments, plan.merge, strict=True)}
        first, height = _layer_heights(settings)
        spans = _spans(self.models, self.model_settings, plate_of, events, settings)
        found = heights.pauses(spans, toolhead_of, first, height, ranges)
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

        if str(_first(settings.get("printer_model")) or "").startswith("Flashforge Creator 5"):
            layer, change = heights.toolhead_pauses(found, _layer_heights(settings)[1], message, park or {})
            listed = {k for k in settings["different_settings_to_system"][-1].split(";") if k}
            for key, code in (("layer_change_gcode", layer), ("change_filament_gcode", change)):
                theirs = str(_first(settings.get(key)) or "")
                settings[key] = "\n".join(part for part in (theirs, code) if part)
                listed.add(key)
            # orca quietly puts the printer's own g-code back unless it's listed as changed
            settings["different_settings_to_system"][-1] = ";".join(sorted(listed))
            return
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
        self.shift_items(shifts)

    def clear_neighbours(self, changed: set[str], new_box, plate_of, plate_count) -> None:
        """a longer or taller name can run into the object beside it, which slicers refuse"""
        if not changed or self.together is None:
            return
        columns = _plate_columns(plate_count)
        try:
            moves, stuck = fit.clear_moves(self.models, MAIN_MODEL, plate_of,
                                           lambda i: _plate_centre(i, columns, new_box), new_box, changed,
                                           self.together)
        except (ValueError, KeyError, IndexError):
            return
        self.shift_items(moves)
        items = [dict(_ATTR.findall(tag)).get("objectid", "") for tag in _ITEM.findall(self.models[MAIN_MODEL])]
        said = {o: " ".join(t.text.split()) for t in find(self.models, self.model_settings) for o, _ in t.parts}
        for index, (dx, dy) in moves.items():
            self.report.extra.append(f'Moved "{said.get(items[index], "")}" {round(math.hypot(dx, dy))} mm on its '
                                     "plate: with the new text it ran into the object next to it")
        for index, plate in stuck.items():
            self.report.warnings.append(f'"{said.get(items[index], "")}" now runs into another object on plate '
                                        f"{plate + 1} and there's no room to move it; move it in the slicer, or "
                                        "make the text smaller")

    def shift_items(self, shifts: dict[int, tuple[float, float]]) -> None:
        """move build items, by their number"""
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

    def change_text(self, wanted: dict[str, str], files: dict[str, Path], width: str) -> set[str]:
        """other words in the design's text. returns the objects they're in"""
        if not wanted or self.model_settings is None:
            return set()
        before = dict(self.models)
        fresh, self.model_settings, done = change(self.models, self.model_settings, wanted, files, width)
        if done and MAIN_MODEL in before:
            try:
                self.together = fit.crossing(before, MAIN_MODEL, _plate_of_instances(self.model_settings)[0],
                                             {o for c in done for o in c.objects})
            except (ValueError, KeyError, IndexError):
                self.together = None    # can't tell: nothing is moved
        self.models.update(fresh)
        self.touched |= set(fresh)
        self.model_settings_changed = self.model_settings_changed or bool(done)
        for c in done:
            old, new = " ".join(c.old.split()), " ".join(c.new.split())
            self.report.extra.append(f'Text changed: "{old}" is now "{new}" ({c.font})'
                                     + (f", letters {round(100 * c.factor)}% of their old size"
                                        if abs(c.factor - 1) > 0.005 else ""))
            shared = any(len(re.findall(r"<part ", o)) > 1 for i in c.objects for o in re.findall(
                rf'<object id="{re.escape(i)}">.*?</object>', self.model_settings, re.DOTALL))
            if shared and c.widths[1] < c.widths[0] * 0.95:
                # an ornament's name may be held up by its two ends
                self.report.warnings.append(f'"{new}" is narrower than "{old}": check in the slicer that it still '
                                            "touches the rest of the design, or keep the old width")
            if c.widths[1] > c.widths[0] * 1.02:
                wider = round(100 * (c.widths[1] / c.widths[0] - 1))
                self.report.warnings.append(f'"{new}" is {wider}% wider than "{old}": check in the slicer that '
                                            "it still fits the design")
        return {o for c in done for o in c.objects}

    def redraw_pictures(self, objects: set[str], plate_of: dict, settings: dict) -> None:
        """the pictures of plates whose text changed still say the old name: new ones"""
        plates = sorted({p for (oid, _), p in plate_of.items() if oid in objects})
        colours = [_plain_colour(c) for c in _as_list(settings.get("filament_colour"))]
        now = {self.renames.get(n, n): n for n in self.entries if self.replacements.get(n, b"") is not None}
        events = heights.layer_events(self.current(CUSTOM_GCODE) if CUSTOM_GCODE in self.entries else None)
        for plate in plates:
            name = f"Metadata/plate_{plate + 1}.png"
            names = {name: render.SIZE, f"Metadata/plate_{plate + 1}_small.png": 128,
                     f"Metadata/plate_no_light_{plate + 1}.png": render.SIZE}
            if not any(n in now for n in names):
                continue
            tris = render.triangles(self.models, MAIN_MODEL, self.model_settings, plate_of, plate, events.get(plate))
            for n, size in names.items():
                if n in now and (picture := render.draw(tris, colours, size)):
                    self.replacements[now[n]] = picture

    def keep_text(self) -> None:
        """names and other text in the design can still be changed in the slicer"""
        if self.model_settings is None:
            return
        ms, found = editable(self.models, self.model_settings)
        if ms != self.model_settings:
            self.model_settings = ms
            self.model_settings_changed = True

        def quoted(names: list[str]) -> str:
            names = [f'"{" ".join(n.split())}"' for n in dict.fromkeys(names)]
            return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
        if found.texts:
            fonts = ", ".join(sorted({t.font for t in found.texts if t.font}))
            self.report.extra.append(
                f"Text you can still change in the slicer: {quoted([t.text for t in found.texts])}"
                + (f" (needs the font installed: {fonts})" if fonts else ""))
        if found.left:
            self.report.warnings.append(
                f"the text {quoted(found.left)} prints as designed, but can't be changed in the slicer")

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

        def centre(i):
            return _plate_centre(i, columns, new_box)
        try:
            objects = fit.footprints(self.models, MAIN_MODEL, plate_of, centre, new_box)
        except (ValueError, KeyError, IndexError, ET.ParseError):
            return
        shadows: dict[int, fit.Shadow] | None = None

        def shade(plate):
            nonlocal shadows
            if shadows is None:   # slow for a big model, so only once a tower needs it
                try:
                    shadows = fit.shadows(self.models, MAIN_MODEL, plate_of, centre, new_box)
                except (ValueError, KeyError, IndexError, ET.ParseError):
                    shadows = {}
            return shadows.get(plate)
        # the colours are toolheads by now, so these are the tool changes the slicer makes
        try:
            xml = self.current(CUSTOM_GCODE) if CUSTOM_GCODE in self.entries else None
            needs = tower_needs(_unmixed(_spans(self.models, self.model_settings, plate_of,
                                                heights.layer_events(xml), settings), self.mixes))
        except (ValueError, KeyError, IndexError, ET.ParseError):
            needs = None
        for plate in _clear_prime_towers(settings, new_box, objects, filaments, needs, shade):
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
        renamed = job.change_text(o.texts, o.font_files, o.text_fit)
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
        job.clear_neighbours(renamed, new_box, plate_of, plate_count)
        _fit_prime_towers(settings, new_box, plate_count, max(plan.merge))
        job.clear_prime_towers(settings, new_box, plate_of, plate_count, max(plan.merge))
        if found:   # after the towers have settled, the pauses park over them
            job.write_pauses(found, plan, settings, _tower_parks(settings, plate_count, max(plan.merge)))
        job.fit_layer_profiles(settings)
        job.keep_text()
        job.relabel(src, settings)
        job.check_fit(settings, new_box, plate_of, plate_count)
        job.drop_gcode()
        if renamed:
            job.redraw_pictures(renamed, plate_of, settings)
        job.write(settings)
        r = job.report
        r.changes = (changes.kept_over_profile(src, r.process_values, set(r.kept))
                     + changes.compare(src, settings, set(r.carried), r.origins))
        return r
