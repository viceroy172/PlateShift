"""Colour prints with black behind the darks: black in yellow's toolhead for the bottom
layers, swapped for yellow at a pause before the colour layers."""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_calibration import photo  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import calibration, colordb, colourmatch, colourprint  # noqa: E402
from plateshift.colordb import Channel, ColorDB, Entry  # noqa: E402
from plateshift.convert import ConvertOptions, convert  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

WCMY = [Channel("White", "PLA", "#FFFFFF"), Channel("Cyan", "PLA", "#0086D6"),
        Channel("Magenta", "PLA", "#EC008C"), Channel("Yellow", "PLA", "#F4EE2A")]
BLACK = Channel("Black", "PLA", "#000000")


def white_set() -> ColorDB:
    entries = [Entry((92.0, 0.0, 0.0), (0,) * 5), Entry((70.0, -20.0, -40.0), (1,) * 5),
               Entry((60.0, 70.0, -25.0), (2,) * 5), Entry((95.0, -20.0, 85.0), (3,) * 5),
               Entry((63.0, 5.0, -20.0), (1, 2, 1, 2, 1))]
    return ColorDB("Mine", list(WCMY), entries, 5, 10, 0, 0.08, 0.42)


def black_set() -> ColorDB:
    entries = [Entry((55.0, 0.0, 0.0), (0,) * 5, base=4), Entry((30.0, -10.0, -25.0), (1,) * 5, base=4),
               Entry((12.0, 2.0, -3.0), (1, 2, 1, 2, 1), base=4)]
    return ColorDB("Mine, black behind", [*WCMY, BLACK], entries, 5, 10, 0, 0.08, 0.42, shares={4: 3})


def read(path: Path, name: str) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode("utf-8")


class SetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_a_black_backed_set_is_saved_and_read_back(self):
        path = colordb.save(black_set(), self.tmp / "black.json")
        back = colordb.load(path)
        self.assertEqual(back.shares, {4: 3})
        self.assertEqual([c.colour for c in back.channels], ["White", "Cyan", "Magenta", "Yellow", "Black"])
        self.assertEqual({e.base for e in back.entries}, {4})
        plain = colordb.load(colordb.save(white_set(), self.tmp / "white.json"))
        self.assertEqual(plain.shares, {})
        self.assertEqual({e.base for e in plain.entries}, {None})

    def test_the_two_sets_together(self):
        both = colordb.combine(white_set(), black_set())
        self.assertEqual(len(both.channels), 5)
        self.assertEqual(both.shares, {4: 3})
        self.assertEqual(len(both.entries), 8)
        self.assertEqual(sum(e.base == 4 for e in both.entries), 3)

    def test_sets_for_other_filaments_dont_go_together(self):
        rybw = ColorDB("Other", [WCMY[0], Channel("Red", "PLA", "#FF0000"), WCMY[3], Channel("Blue", "PLA", "#0000FF")],
                       [Entry((90.0, 0.0, 0.0), (0,) * 5)], 5, 10, 0, 0.08, 0.42)
        with self.assertRaises(colordb.ColorDBError):
            colordb.combine(rybw, black_set())


class MatchTests(unittest.TestCase):
    def test_darks_get_black_behind_them(self):
        both = colordb.combine(white_set(), black_set())
        pic = colourmatch.Picture(3, 1, [(20, 20, 30), (255, 255, 255), None])
        rmap = colourmatch.match(pic, both)
        self.assertEqual(rmap.bases, [4, None, None])
        self.assertEqual(rmap.recipes[0], (1, 2, 1, 2, 1))
        dithered = colourmatch.match(pic, both, dither=True)
        self.assertEqual(dithered.bases[0], 4)

    def test_a_set_without_black_leaves_bases_out(self):
        pic = colourmatch.Picture(1, 1, [(20, 20, 30)])
        self.assertIsNone(colourmatch.match(pic, white_set()).bases)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = colordb.combine(white_set(), black_set())
        self.rmap = colourmatch.RecipeMap(2, 1, [(1, 2, 1, 2, 1), (3,) * 5], [(12, 2, -3), (95, -20, 85)],
                                          bases=[4, None])

    def test_black_shares_yellows_toolhead(self):
        heads = colourprint.heads_for(self.db, ["white", "cyan", "magenta", "yellow"])
        self.assertEqual(heads, [1, 2, 3, 4, 4])
        colourprint.check_printer(TARGET, self.db)          # 4 toolheads are enough
        # each its own filament in the project, and toolhead 4 holding both
        self.assertEqual(colourprint.merge_for(self.db, heads), [1, 2, 3, 4, 4])
        self.assertIsNone(colourprint.merge_for(white_set(), [1, 2, 3, 4]))

    def test_the_backing_is_black_under_the_darks_and_white_elsewhere(self):
        heads = colourprint.heads_for(self.db, ["white", "cyan", "magenta", "yellow"])
        out = colourprint.build(self.rmap, self.db, self.tmp / "p.3mf", pixel=1.0, heads=heads)
        settings = json.loads(read(out, "Metadata/project_settings.config"))
        self.assertEqual(len(settings["filament_colour"]), 5)
        self.assertEqual(settings["filament_colour"][4], "#000000")
        model = read(out, "Metadata/model_settings.config")
        parts = dict(re.findall(r'<metadata key="name" value="([^"]+)"/>\s*<metadata key="extruder" value="(\d)"',
                                model))
        self.assertEqual(parts["Base - PLA"], "1")
        self.assertEqual(parts["Base, black - PLA"], "5")

    def test_converted_with_a_pause_to_put_yellow_in(self):
        lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        heads = colourprint.heads_for(self.db, ["white", "cyan", "magenta", "yellow"])
        src = colourprint.build(self.rmap, self.db, self.tmp / "p.3mf", pixel=1.0, heads=heads)
        report = convert(src, self.tmp / "out.3mf", TARGET, lib,
                         ConvertOptions(merge=colourprint.merge_for(self.db, heads), pause_swaps=True))
        self.assertEqual(len(report.pauses), 1)
        pause = report.pauses[0]
        self.assertEqual((pause.toolhead, pause.old, pause.new), (4, 5, 4))
        self.assertAlmostEqual(pause.z, 10 * 0.08 + 0.08, places=3)   # the first colour layer
        events = read(self.tmp / "out.3mf", "Metadata/custom_gcode_per_layer.xml")
        self.assertIn('top_z="0.88"', events)
        self.assertIn("Swap toolhead 4", events)


class CardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def card(self, layers=5):
        return calibration.make_card(["white", "cyan", "magenta", "yellow"], "PLA", layers=layers,
                                     backing="black", backing_on="yellow")

    def test_a_card_with_black_behind_every_swatch(self):
        card = self.card()
        self.assertEqual(card.backing.colour, "Black")
        self.assertEqual(card.backing_on, 3)
        self.assertEqual(len(card.recipes), 4 ** 5)
        rmap = card.recipe_map()
        w, _ = card.size_px
        x0, y0, _, _ = (int(n) for n in card.tile_box(0))
        self.assertEqual(rmap.bases[y0 * w + x0], 4)      # a swatch
        self.assertIsNone(rmap.bases[0])                  # the white border
        back = calibration.Card.from_json(json.loads(json.dumps(card.to_json())))
        self.assertEqual((back.backing, back.backing_on), (card.backing, card.backing_on))

    def test_backing_must_take_a_loaded_toolhead(self):
        with self.assertRaises(calibration.CalibrationError):
            calibration.make_card(["white", "cyan", "magenta", "yellow"], backing="black", backing_on="red")

    def test_the_card_prints_with_the_pause(self):
        lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        out = self.tmp / "card.3mf"
        results = calibration.make_card_file(self.card(layers=2), TARGET, lib, out)
        self.assertTrue(all(r.converted for r in results))
        report = results[0].report
        self.assertEqual([(p.toolhead, p.new) for p in report.pauses], [(4, 4)])

    def test_the_reading_is_a_black_backed_set(self):
        card = calibration.make_card(["white", "blue"], "PLA", layers=2, backing="black", backing_on="blue")
        corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        dark = [(40.0, 0.0, 0.0), (20.0, 5.0, -30.0), (25.0, 3.0, -20.0), (15.0, 8.0, -35.0)]
        picture = self.tmp / "card.png"
        picture.write_bytes(photo(card, dark, corners))
        reading = calibration.measure(picture, corners, card)
        self.assertEqual(reading.mismatch, "")        # a white stack over black reads grey: that's right
        db = colordb.load(calibration.save_colordb(card, reading.labs, self.tmp / "mine.json"))
        self.assertEqual([c.colour for c in db.channels], ["White", "Blue", "Black"])
        self.assertEqual(db.shares, {2: 1})
        self.assertEqual({e.base for e in db.entries}, {2})


if __name__ == "__main__":
    unittest.main()


class CommandTests(unittest.TestCase):
    def setUp(self):
        import contextlib
        import io

        from plateshift import cli
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        saved = cli._library
        cli._library = lambda target, profiles: (TARGET, lib)
        self.addCleanup(setattr, cli, "_library", saved)

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(list(args))
            return code, out.getvalue(), err.getvalue()
        self.run_cli = run

    def test_a_card_with_black_behind_it(self):
        out = self.tmp / "card.3mf"
        code, text, err = self.run_cli("calibrate", "card", "--loaded", "white,cyan,magenta,yellow", "--layers", "2",
                                       "--backing", "black", "--backing-on", "yellow", "-o", str(out))
        self.assertEqual(code, 0, err)
        self.assertIn("black", text.lower())
        self.assertIn("Pause at", text)
        self.assertIn("in toolhead 4", text)
        described = json.loads(Path(str(out) + ".card.json").read_text(encoding="utf-8"))
        self.assertEqual(described["backing"]["color"], "Black")

    def test_a_colour_print_with_black_behind_the_darks(self):
        from test_colourmatch import png
        white = colordb.save(white_set(), self.tmp / "white.json")
        black = colordb.save(black_set(), self.tmp / "black.json")
        # dark (black behind it), white, and yellow, which has to be swapped in
        image = png(self.tmp / "pic.png", [[(10, 10, 20, 255), (255, 255, 255, 255), (250, 240, 40, 255)]] * 2)
        out = self.tmp / "done.3mf"
        code, text, err = self.run_cli("colourprint", str(image), "--db", str(white), "--black-db", str(black),
                                       "--loaded", "white,cyan,magenta,yellow", "--width-mm", "1", "-o", str(out))
        self.assertEqual(code, 0, err)
        self.assertIn("Pause at", text)
        self.assertIn("in toolhead 4", text)
        self.assertIn("black", text.lower())
        code, text, err = self.run_cli("colourprint", str(image), "--db", str(black), "--black-db", str(white),
                                       "-o", str(self.tmp / "no.3mf"))
        self.assertEqual(code, 2)
        self.assertIn("same filaments", err)
