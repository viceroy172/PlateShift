# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import tempfile
from pathlib import Path

from . import REPO_URL, __version__, calibration, changes, colordb, colourmatch, colourprint, inputs, pipeline
from .convert import (SPLIT, ConversionError, ConvertOptions, analyse, design_texts, parse_plates, plate_names,
                      process_choices, default_output, swap_layout, unique_output)
from .price import cost_lines, parse_price, regional_currency
from .printers import BY_KEY, TARGETS
from .profiles import ProfileLibrary, locate, user_preset_dirs
from .slicers import CAN_TEST, find_slicers, test_slicer


def _parse_override(text: str) -> tuple[int, str]:
    slot, sep, name = text.partition("=")
    if not sep or not slot.strip().isdigit() or not name.strip():
        raise argparse.ArgumentTypeError('use TOOLHEAD="Preset name", e.g. 2="Generic PLA Silk @FF C5P"')
    return int(slot), name.strip()


def _parse_colour(text: str) -> tuple[int, str]:
    slot, sep, colour = text.partition("=")
    if not sep or not slot.strip().isdigit() or not colour.strip():
        raise argparse.ArgumentTypeError("use TOOLHEAD=#RRGGBB, e.g. 3=#2E7D32")
    return int(slot), colour.strip()


def _parse_plates(text: str) -> list[int]:
    try:
        return parse_plates(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{exc}; use plate numbers, e.g. 1,3-4") from None


def _parse_price(text: str) -> tuple[str, float]:
    name, sep, amount = text.rpartition("=")
    price = parse_price(amount) if sep else None
    if not name.strip() or price is None:
        raise argparse.ArgumentTypeError('use "PRESET=PRICE PER KG", e.g. "Generic PLA @FF C5P=350"')
    return name.strip(), price


def _parse_text(text: str) -> tuple[str, str]:
    old, sep, new = text.partition("=")
    if not sep or not old.strip() or not new.strip():
        raise argparse.ArgumentTypeError('use "OLD=NEW", e.g. "Victoria=Emma"')
    return old.strip(), new.strip()


def _parse_font(text: str) -> tuple[str, Path]:
    name, sep, file = text.partition("=")
    if not sep or not name.strip() or not Path(file.strip()).is_file():
        raise argparse.ArgumentTypeError('use "FONT=FILE", e.g. "Pacifico=Pacifico-Regular.ttf"')
    return name.strip(), Path(file.strip())


def _chosen_texts(source: Path, wanted: list[tuple[str, str]]) -> dict[str, str]:
    """each text's key and its new words, for --text"""
    if not wanted:
        return {}
    found, _ = design_texts(source)
    out = {}
    for old, new in wanted:
        keys = [t.key for t in found if " ".join(t.text.split()) == " ".join(old.split())]
        if not keys:
            there = ", ".join(dict.fromkeys(f'"{" ".join(t.text.split())}"' for t in found))
            raise ConversionError(f'there is no text "{old}" to change' + (f"; it has {there}" if there else ""))
        out.update(dict.fromkeys(keys, new))
    return out


def _parse_merge(text: str) -> dict[int, int]:
    # "5=2,6=3": colour 5 -> toolhead 2, colour 6 -> toolhead 3
    out = {}
    for part in text.split(","):
        a, sep, b = part.partition("=")
        if not sep or not a.strip().isdigit() or not b.strip().isdigit():
            raise argparse.ArgumentTypeError('use COLOUR=TOOLHEAD pairs, e.g. "5=2,6=3"')
        out[int(a)] = int(b)
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="plateshift",
                                     description="Convert Bambu Studio, MakerWorld, PrusaSlicer, Printables and "
                                                 "Creality Cloud 3MF projects for other printers, offline.")
    parser.add_argument("--version", action="version", version=f"PlateShift {__version__} {REPO_URL}")
    sub = parser.add_subparsers(dest="command", required=True)

    conv = sub.add_parser("convert", help="convert one or more .3mf projects")
    conv.add_argument("files", nargs="+", type=Path, help=".3mf projects, folders of them or zips of them")
    conv.add_argument("-p", "--printer", default="c5p", choices=sorted(BY_KEY),
                      help="target printer (default: c5p)")
    conv.add_argument("-o", "--output", type=Path,
                      help="output file (one input) or folder (several inputs)")
    conv.add_argument("--overwrite", action="store_true",
                      help="replace existing output files (default: keep them and save as '... (2).3mf')")
    conv.add_argument("-f", "--filament", action="append", type=_parse_override, default=[],
                      metavar='TOOLHEAD="PRESET"', help="choose the filament preset for a toolhead")
    conv.add_argument("-c", "--colour", action="append", type=_parse_colour, default=[],
                      metavar="TOOLHEAD=#RRGGBB", help="show a toolhead in your spool's colour")
    conv.add_argument("-m", "--merge", type=_parse_merge, metavar="COLOUR=TOOLHEAD,...",
                      help="put project colours on toolheads yourself; the rest are matched automatically")
    conv.add_argument("--process", metavar='"PROFILE"',
                      help="print profile to use, yours or the slicer's (see the processes command); "
                           "default: the closest to the project's layer height")
    conv.add_argument("--keep-design", action="store_true",
                      help="with --process: still apply the designer's layer height, walls, infill, "
                           "supports and so on over your profile")
    conv.add_argument("--keep-speeds", action="store_true",
                      help="the designer's print speeds instead of the printer's profile's, "
                           "no faster than the printer goes")
    conv.add_argument("--plates", type=_parse_plates, metavar="1,3-4",
                      help="convert only these plates, renumbered from 1 (default: all of them)")
    conv.add_argument("--split", action="store_true",
                      help="save each plate as its own file, '... - plate 2.3mf'")
    conv.add_argument("--text", action="append", type=_parse_text, default=[], metavar='"OLD=NEW"',
                      help="change a name or other text in the design, keeping its font, size and place")
    conv.add_argument("--font-file", action="append", type=_parse_font, default=[], metavar='"FONT=FILE"',
                      help="the .ttf file of a font the text needs, when it isn't installed")
    conv.add_argument("--text-fit", choices=("size", "shrink", "width"), default="size",
                      help="letters the same size as the old (default), smaller when the new text would be "
                           "wider, or always as wide as the old text")
    conv.add_argument("--pause-swap", action="store_true",
                      help="when there are more colours than toolheads, keep them all by pausing to "
                           "swap a spool where colours never print at the same height")
    conv.add_argument("--changes", action="store_true",
                      help="list every setting that was kept, adapted, replaced or left out")
    conv.add_argument("--load-sheet", action="store_true",
                      help='save "<output> - load sheet.txt" beside each file: what to load in each toolhead or slot')
    conv.add_argument("-t", "--test-slice", action="store_true",
                      help="slice the result to check it works (Flash Studio, or OrcaSlicer without it)")
    conv.add_argument("--price", action="append", type=_parse_price, default=[], metavar='"PRESET=PRICE"',
                      help="price per kg of a filament preset, instead of the preset's own; "
                           "--test-slice shows what the print costs")
    conv.add_argument("--currency", help="currency symbol for prices (default: your regional settings)")
    conv.add_argument("--profiles", type=Path, help="folder holding <Vendor>/machine, process, filament")

    ins = sub.add_parser("inspect", help="show a project's colours and how they would be mapped")
    ins.add_argument("file", type=Path)
    ins.add_argument("-p", "--printer", default="c5p", choices=sorted(BY_KEY))
    ins.add_argument("--profiles", type=Path)

    col = sub.add_parser("colourprint", help="turn a picture into a flat colour print made of thin layers "
                                             "of 4 filaments (CMYW or RYBW)")
    col.add_argument("image", type=Path, help="the picture: a PNG (see-through parts are left out), GIF or JPEG")
    col.add_argument("--db", default="cmyw", metavar="cmyw|rybw|FILE.json",
                     help="the 4 filaments: cmyw (cyan, magenta, yellow, white), rybw (red, yellow, blue, "
                          "white) or a ChromaPrint3D colour database of your own (default: cmyw)")
    col.add_argument("--brand", default="BambuLab",
                     help="the filament brand the colours were measured with (default: BambuLab)")
    col.add_argument("--material", default="PLA", help="PLA or PETG (default: PLA)")
    col.add_argument("--width-mm", type=float, default=100, help="how wide to print it (default: 100)")
    col.add_argument("--pixel-mm", type=float,
                     help="pixel size (default: the database's line width, 0.42 mm)")
    col.add_argument("--loaded", metavar="WHITE,RED,...",
                     help="the colours loaded, toolhead 1 first, e.g. white,red,yellow,blue: each colour is "
                          "printed from the toolhead holding it (default: toolheads in the database's order)")
    col.add_argument("--black-db", type=Path, metavar="FILE.json",
                     help="your colours measured on black (calibrate card --backing black): darks get black "
                          "behind them, printed first in the toolhead it shares and swapped at a pause")
    col.add_argument("--dither", action="store_true",
                     help="mix neighbouring colours for smoother shades (best for photos)")
    col.add_argument("-p", "--printer", default="c5p", choices=sorted(BY_KEY),
                     help="target printer (default: c5p)")
    col.add_argument("-o", "--output", type=Path, help="output file (default: beside the picture)")
    col.add_argument("--overwrite", action="store_true", help="replace an existing output file")
    col.add_argument("-t", "--test-slice", action="store_true", help="slice the result to check it works")
    col.add_argument("--profiles", type=Path, help="folder holding <Vendor>/machine, process, filament")
    col.set_defaults(changes=False, currency=None)

    cal = sub.add_parser("calibrate", help="measure colour prints for your own filaments: print a card of "
                                           "every stack, photograph it, read the photo")
    steps = cal.add_subparsers(dest="step", required=True)
    card = steps.add_parser("card", help="make the calibration card for the filaments loaded")
    card.add_argument("--loaded", required=True, metavar="WHITE,RED,...",
                      help="the colours loaded, toolhead 1 first, e.g. white,red,yellow,blue (one must be white); "
                           "a colour the printer reports can be given as #RRGGBB instead of a name")
    card.add_argument("--material", default="PLA", help="PLA or PETG (default: PLA)")
    card.add_argument("--backing", metavar="BLACK",
                      help="print the swatches on this colour instead of white (black: for dark colour prints)")
    card.add_argument("--backing-on", metavar="YELLOW",
                      help="the loaded colour whose toolhead holds the backing first; a pause swaps it back")
    card.add_argument("--layers", type=int, default=5, help=argparse.SUPPRESS)   # small cards, for tests
    card.add_argument("-p", "--printer", default="c5p", choices=sorted(BY_KEY), help="target printer (default: c5p)")
    card.add_argument("-o", "--output", type=Path, help="output file (default: in this folder)")
    card.add_argument("-t", "--test-slice", action="store_true", help="slice the result to check it works")
    card.add_argument("--profiles", type=Path, help="folder holding <Vendor>/machine, process, filament")
    card.set_defaults(changes=False, currency=None)
    read = steps.add_parser("read", help="turn a photo of the printed card into your own colour database")
    read.add_argument("photo", type=Path, help="the photo: JPEG or PNG, taken from above in daylight, no flash")
    read.add_argument("--card", required=True, type=Path, help='the card\'s description, "<card>.3mf.card.json"')
    read.add_argument("--corners", required=True, metavar='"X,Y X,Y X,Y X,Y"',
                      help="where the four corner marks are in the photo, in its pixels, going round the card")
    read.add_argument("--name", default="", help="what to call the colours (default: from the filaments)")
    read.add_argument("-o", "--output", type=Path, help="the database file (default: beside the photo)")

    sub.add_parser("printers", help="list target printers")
    fil = sub.add_parser("filaments", help="list filament presets for a printer")
    fil.add_argument("-p", "--printer", default="c5p", choices=sorted(BY_KEY))
    fil.add_argument("--profiles", type=Path)
    pro = sub.add_parser("processes", help="list print profiles for a printer, yours included")
    pro.add_argument("-p", "--printer", default="c5p", choices=sorted(BY_KEY))
    pro.add_argument("--profiles", type=Path)
    return parser


def _library(target, profiles: Path | None):
    target, root = locate(target, [profiles] if profiles else None)
    return target, ProfileLibrary(root, target.vendor, user_preset_dirs())


def _err(*parts) -> None:
    print(*parts, file=sys.stderr)


def _printers() -> int:
    for t in TARGETS:
        word = t.slot_word.lower() + ("s" if t.toolheads > 1 else "")
        print(f"{t.key:13} {t.label} ({t.toolheads} {word})")
    return 0


def _filaments(target, lib) -> int:
    for p in lib.compatible("filament", target.machine, include_user=True):
        mine = f"  [yours, {p['_user']}]" if p.get("_user") else ""
        print(f"{p['name']}  ({p.get('filament_type', ['?'])[0]}){mine}")
    return 0


def _processes(target, lib) -> int:
    for p in process_choices(lib, target):
        mine = f"  [yours, {p['_user']}]" if p.get("_user") else ""
        print(f"{p['name']}  ({p.get('layer_height', '?')} mm layers){mine}")
    return 0


def _inspect(path: Path, target, lib) -> int:
    try:
        plan = analyse(path, target, lib)
    except ConversionError as exc:
        _err(exc)
        return 1
    total = sum(f.usage for f in plan.filaments) or 1
    word = target.slot_word.lower()
    print(f"{path.name}: {len(plan.filaments)} colours, {target.label} has {target.toolheads}")
    names = plate_names(path)
    if len(names) > 1:
        print(f"  {len(names)} plates: " + ", ".join(names))
    for item in design_texts(path)[0]:
        on = f", plate {', '.join(map(str, item.plates))}" if len(names) > 1 and item.plates else ""
        print(f'  text "{" ".join(item.text.split())}" ({item.font}{on})')
    for f, t in zip(plan.filaments, plan.merge, strict=True):
        use = (f"{100 * f.usage / total:3.0f}%" if f.usage else "used") if f.used else "unused"
        print(f"  colour {f.index} {f.colour} {use:>6}  {f.name} ({f.type}) -> {word} {t}")
    for t in plan.toolheads():
        note = f"  [{plan.notes[t]}]" if plan.notes.get(t) else ""
        print(f"  {word} {t}: {plan.presets[t]}{note}")
    return 0


class _Printed(pipeline.Events):
    """a run, said on the command line: what each copy is, problems on stderr"""

    def __init__(self, args):
        self.args = args
        self._currency = None

    def currency(self) -> str:
        if self._currency is None:
            self._currency = self.args.currency or regional_currency()
        return self._currency

    def failed(self, result) -> None:
        _err(f"{result.source.name}: {result.error}")

    def converted(self, result) -> None:
        print("\n".join(result.report.lines()))
        if any(w.code == SPLIT for w in result.report.warnings):
            print("  (one file per plate: add --split)")
        if self.args.changes:
            print("\n".join(f"  {line}" for line in changes.lines(result.changes)))
        else:
            print(f"  {changes.summary(result.changes)} (list them with --changes)")
        if result.sheet:
            print(f"  Load sheet: {result.sheet}")
        for note in result.notes:
            print(f"  Warning: {note}")

    def sliced(self, result) -> None:
        print(f"  {result.slice.line()}")
        report = result.report
        for line in cost_lines(result.slice.grams_each, report.slots, report.prices, self.currency(),
                               report.slot_word, hint='add --price "PRESET=PRICE"'):
            print(f"  {line}")


def _convert(args, target, lib) -> int:
    args.files, notes = inputs.expand(args.files, [t.suffix for t in TARGETS])
    for note in notes:
        print(note)
    if not args.files:
        _err("Nothing to convert: give .3mf projects, folders of them or zips of them.")
        return 2
    if args.output and args.output.suffix.lower() == ".3mf" and len(args.files) > 1:
        _err("-o names one file, but several were given; use a folder instead.")
        return 2
    tester = test_slicer({s.label: s for s in find_slicers()}, target) if args.test_slice else None
    if args.test_slice and not tester:
        needs = " or ".join(n for n in target.slicers if n in CAN_TEST)
        _err(f"{needs} wasn't found, so --test-slice can't run." if needs else
             f"Only Creality Print has the {target.label}, and it can't test slice; leave out --test-slice.")
        return 2
    if args.keep_design and not args.process:
        _err("--keep-design only matters with --process.")
        return 2
    if args.process and args.process not in {p["name"] for p in process_choices(lib, target)}:
        _err(f"No print profile {args.process!r} for the {target.label}. "
             f"List them with: plateshift processes --printer {target.key}")
        return 2

    one_file = args.output if args.output and args.output.suffix.lower() == ".3mf" else None
    base = pipeline.Job(
        target, lib,
        ConvertOptions(overrides=dict(args.filament), colours=dict(args.colour), process=args.process,
                       keep_design=args.keep_design, keep_speeds=args.keep_speeds, plates=args.plates,
                       prices=dict(args.price), pause_swaps=args.pause_swap,
                       font_files=dict(args.font_file), text_fit=args.text_fit),
        split=args.split, folder=args.output if one_file is None else None,
        overwrite=args.overwrite, load_sheet=args.load_sheet, tester=tester)
    told = _Printed(args)
    failures = 0
    for source in args.files:
        try:
            plan = analyse(source, target, lib)
            texts = _chosen_texts(source, args.text)
            merge = None
            if args.pause_swap and not args.merge:
                if swap_layout(source, target, plan):
                    merge = plan.swap_merge
                elif len([f for f in plan.filaments if f.used]) > target.toolheads:
                    print(f"{source.name}: some colours print at the same height, so they can't all be "
                          "kept by pausing; similar colours are merged instead")
            if args.merge:
                merge = [args.merge.get(f.index, t) for f, t in zip(plan.filaments, plan.merge, strict=True)]
        except ConversionError as exc:
            failures += 1
            _err(f"{source.name}: {exc}")
            continue
        outputs = {}
        if one_file is not None:   # -o file.3mf: that name, kept apart from an earlier one unless --overwrite
            outputs[source] = one_file if args.split or args.overwrite else unique_output(one_file)
        job = dataclasses.replace(base, options=dataclasses.replace(base.options, plan=plan, merge=merge, texts=texts),
                                  outputs=outputs)
        failures += sum(not r.ok for r in pipeline.run_file(source, job, told))
    return 1 if failures else 0


def _colourprint(args, target, lib) -> int:
    try:
        db = colordb.load(colordb.find(args.db, args.brand, args.material))
        if args.black_db:
            db = colordb.combine(db, colordb.load(args.black_db))
        colourprint.check_printer(target, db)
        heads = colourprint.heads_for(db, args.loaded.split(",")) if args.loaded else colourprint.default_heads(db)
        pixel = args.pixel_mm or db.line_width
        picture = colourmatch.load_for_print(args.image, args.width_mm, pixel)
    except (colordb.ColorDBError, colourprint.ColourPrintError, colourmatch.ImageError, ValueError) as exc:
        _err(exc)
        return 2
    tester = test_slicer({s.label: s for s in find_slicers()}, target) if args.test_slice else None
    if args.test_slice and not tester:
        _err(f"No slicer that can test slice for the {target.label} was found; leave out --test-slice.")
        return 2
    print(f"{args.image.name}: {picture.width} x {picture.height} pixels of {pixel:g} mm, "
          f"{db.name} ({'dithered' if args.dither else 'nearest colour'})")
    recipes = colourmatch.match(picture, db, dither=args.dither)
    word = target.slot_word.lower()
    for i, (head, channel) in sorted(enumerate(zip(heads, db.channels)), key=lambda pair: (pair[1][0], pair[0])):
        if i in db.shares:
            continue
        borrowers = [db.channels[b] for b, lender in db.shares.items() if lender == i]
        first = "".join(f"{b.colour} {b.material}".rstrip() + " first, then " for b in borrowers)
        print(f"  {word} {head}: {first}{channel.colour} {channel.material}".rstrip())
    named = args.image.with_name(f"{args.image.stem} - colour print.3mf")
    output = args.output or default_output(named, target)
    output = output if args.overwrite else unique_output(output)
    merge = colourprint.merge_for(db, heads)
    options = ConvertOptions(merge=merge, pause_swaps=True) if merge else ConvertOptions()
    with tempfile.TemporaryDirectory(prefix="plateshift-colour-") as tmp:
        source = colourprint.build(recipes, db, Path(tmp) / named.name, pixel, name=args.image.stem, heads=heads)
        job = pipeline.Job(target, lib, options, outputs={source: output}, overwrite=True,
                           tester=tester)
        results = pipeline.run_file(source, job, _Printed(args))
    return 0 if all(r.ok for r in results) else 1


def _calibrate_card(args, target, lib) -> int:
    try:
        card = calibration.make_card(args.loaded.split(","), args.material, layers=args.layers,
                                     backing=args.backing, backing_on=args.backing_on)
    except calibration.CalibrationError as exc:
        _err(exc)
        return 2
    if len(card.channels) > target.toolheads:
        _err(f"The {target.label} holds {target.toolheads} filament(s); the card needs {len(card.channels)} at once.")
        return 2
    tester = test_slicer({s.label: s for s in find_slicers()}, target) if args.test_slice else None
    names = ", ".join(c.colour for c in card.channels)
    named = Path(f"PlateShift calibration card ({names.lower()}).3mf")
    output = args.output or default_output(Path.cwd() / named.name, target)
    w, h = card.size_mm
    print(f"Calibration card: {len(card.recipes)} swatches, {w:.0f} x {h:.0f} mm")
    word = target.slot_word.lower()
    for n, channel in enumerate(card.channels, start=1):
        first = f"{card.backing.colour} first (behind the swatches), then " if card.backing and card.backing_on == n - 1 else ""
        print(f"  {word} {n}: {first}{channel.colour}")
    results = calibration.make_card_file(card, target, lib, output, tester=tester, events=_Printed(args))
    if not all(r.ok for r in results):
        return 1
    described = Path(str(output) + ".card.json")
    print(f"\nPrint it, then photograph it from straight above in daylight, without flash, the whole card in view.\n"
          f"Then: plateshift calibrate read PHOTO --card \"{described}\" --corners \"X,Y X,Y X,Y X,Y\"\n"
          f"  (where the four dark corner marks are in the photo, in its pixels, going round the card)")
    return 0


def _calibrate_read(args) -> int:
    try:
        corners = [tuple(float(n) for n in point.split(",")) for point in args.corners.replace(";", " ").split()]
        if len(corners) != 4 or any(len(c) != 2 for c in corners):
            raise ValueError
    except ValueError:
        _err('Give the four corner marks, e.g. --corners "120,90 3100,80 3150,2950 90,2980".')
        return 2
    try:
        card = calibration.Card.from_json(json.loads(args.card.read_text(encoding="utf-8")))
        reading = calibration.measure(args.photo, corners, card)
    except (calibration.CalibrationError, OSError, ValueError) as exc:
        _err(exc)
        return 2
    if reading.mismatch:
        _err(reading.mismatch)
        return 2
    labs = reading.labs
    output = args.output or args.photo.with_name(f"{args.photo.stem} colours.json")
    calibration.save_colordb(card, labs, output, args.name)
    loaded = ",".join(c.colour.lower() for c in card.channels)
    print(f"Measured {len(labs)} swatches: {output}")
    print(f'Use it with: plateshift colourprint PICTURE --db "{output}" --loaded {loaded}')
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "printers":
        return _printers()
    if args.command == "calibrate" and args.step == "read":
        return _calibrate_read(args)
    target = BY_KEY[args.printer]
    try:
        target, lib = _library(target, args.profiles)
    except FileNotFoundError as exc:
        _err(exc)
        return 2
    if args.command == "filaments":
        return _filaments(target, lib)
    if args.command == "processes":
        return _processes(target, lib)
    if args.command == "inspect":
        return _inspect(args.file, target, lib)
    if args.command == "colourprint":
        return _colourprint(args, target, lib)
    if args.command == "calibrate":
        return _calibrate_card(args, target, lib)
    return _convert(args, target, lib)
