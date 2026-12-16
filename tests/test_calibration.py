from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from plateshift import calibration, colordb, thumbnails  # noqa: E402
from plateshift.colour import delta_e76, lab_to_srgb  # noqa: E402

LOADED = ["white", "red", "yellow", "blue"]


def small_card() -> calibration.Card:
    """2 colours, 2 layers: 4 stacks in a 2 x 2 grid, quick to draw and read"""
    return calibration.make_card(["white", "blue"], "PLA", layers=2)


def to_linear(c: float) -> float:
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def to_byte(c: float) -> int:
    c = max(0.0, min(1.0, c))
    c = 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055
    return round(c * 255)


def photo(card: calibration.Card, truth: list, corners, size=(640, 520), cast=(0.92, 1.0, 1.12),
          glare: int | None = None, glints: bool = False) -> bytes:
    """a made-up phone photo of the card: seen at an angle (corners: where its marks are in the
    picture), lit more from the right, with a colour cast. truth: each stack's real Lab colour.
    glare: a swatch with a reflection across part of it. glints: every swatch's printed
    texture catching the light in tiny spots, as a real card's does"""
    w, h = size
    to_card = calibration.homography(corners, card.marker_centres())
    width, height = card.size_px
    white = [to_linear(c) for c in lab_to_srgb(calibration.WHITE_LAB)]
    dark = [to_linear(c) for c in lab_to_srgb((20.0, 0.0, -30.0))]
    boxes = [card.tile_box(i) for i in range(len(card.recipes))]
    colours = [[to_linear(c) for c in lab_to_srgb(lab)] for lab in truth]
    rgba = bytearray()
    for y in range(h):
        for x in range(w):
            u, v = calibration.apply(to_card, x + 0.5, y + 0.5)
            if not (0 <= u < width and 0 <= v < height):
                rgba += bytes((90, 90, 90, 255))
                continue
            base = white
            shine = 0.0
            if card.in_marker(u, v):
                base = dark
            else:
                for i, (x0, y0, x1, y1) in enumerate(boxes):
                    if x0 <= u < x1 and y0 <= v < y1:
                        base = colours[i]
                        if i == glare and u < (x0 + x1) / 2:
                            shine = 0.8     # the light's reflection, over half the swatch
                        elif glints and (x * 7 + y * 13) % 47 == 0:
                            shine = 0.6     # a glint off one printed line
                        break
            light = 0.6 + 0.4 * u / width       # brighter on the right
            if shine:
                rgba += bytes([to_byte(base[k] * light * cast[k] + shine) for k in range(3)]) + b"\xff"
                continue
            rgba += bytes([to_byte(base[k] * light * cast[k]) for k in range(3)]) + b"\xff"
    return thumbnails.encode(w, h, bytes(rgba))


TRUTH = [(80.0, 2.0, -20.0), (55.0, 10.0, -45.0), (65.0, -5.0, -35.0), (35.0, 15.0, -55.0)]


class CardTests(unittest.TestCase):
    def test_every_stack_once(self):
        recipes = calibration.recipes(4, 5)
        self.assertEqual(len(recipes), 1024)
        self.assertEqual(len(set(recipes)), 1024)
        self.assertEqual(recipes[0], (0, 0, 0, 0, 0))
        self.assertEqual(recipes[1], (0, 0, 0, 0, 1))     # the last digit is the bottom layer

    def test_the_full_card_for_four_filaments(self):
        card = calibration.make_card(LOADED, "PLA")
        self.assertEqual((card.cols, card.rows), (32, 32))
        self.assertEqual([c.colour for c in card.channels], ["White", "Red", "Yellow", "Blue"])
        self.assertEqual(card.base_channel, 0)
        w, h = card.size_mm
        self.assertLess(max(w, h), 160)                   # leaves room for the prime tower on a 250 mm bed
        self.assertEqual(card.dark_channel, 3)            # marks in the darkest: blue

    def test_the_printer_s_own_colours(self):
        # what the printer reports is kept, so the card's file matches what's loaded exactly
        # (a textbook magenta beside the printer's violet one looked like the wrong filament)
        card = calibration.make_card(["white", "#4CAAF8", "#F435F6", "yellow"], "PLA")
        self.assertEqual([c.colour for c in card.channels], ["White", "Cyan", "Magenta", "Yellow"])
        self.assertEqual([c.hex for c in card.channels], ["#FFFFFF", "#4CAAF8", "#F435F6", "#F4EE2A"])
        card = calibration.make_card(["white", "cyan", "magenta", "yellow"], "PLA",
                                     colours=[None, None, "#f435f6", None])
        self.assertEqual(card.channels[2].hex, "#F435F6")
        self.assertEqual(card.channels[1].hex, "#0086D6")       # no colour reported: the usual one
        with self.assertRaises(calibration.CalibrationError):
            calibration.make_card(["white", "#12345"], "PLA")      # not a colour

    def test_needs_white_for_the_base(self):
        with self.assertRaises(calibration.CalibrationError):
            calibration.make_card(["red", "yellow", "blue", "black"], "PLA")

    def test_its_picture(self):
        card = small_card()
        rmap = card.recipe_map()
        width, height = card.size_px
        self.assertEqual((rmap.width, rmap.height), (width, height))
        for i, recipe in enumerate(card.recipes):
            x0, y0, x1, y1 = card.tile_box(i)
            self.assertEqual(rmap.recipes[int((y0 + y1) / 2) * width + int((x0 + x1) / 2)], recipe)
        white = tuple([card.base_channel] * card.layers)
        self.assertEqual(rmap.recipes[1 * width + width // 2], white)              # the border
        mx, my = card.marker_centres()[0]
        self.assertEqual(rmap.recipes[int(my) * width + int(mx)], tuple([card.dark_channel] * card.layers))
        nx, ny = card.notch_centre()
        self.assertEqual(rmap.recipes[int(ny) * width + int(nx)], tuple([card.dark_channel] * card.layers))

    def test_kept_with_its_project(self):
        card = small_card()
        again = calibration.Card.from_json(card.to_json())
        self.assertEqual(again.to_json(), card.to_json())

    def test_built_as_a_printable_project(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = calibration.build_card(small_card(), tmp / "card.3mf")
        with zipfile.ZipFile(out) as z:
            settings = json.loads(z.read("Metadata/project_settings.config"))
        self.assertEqual(settings["filament_colour"][:2], ["#FFFFFF", colordb.DEFAULT_HEX["blue"]])
        self.assertTrue(Path(str(out) + ".card.json").is_file())    # what reading the photo needs
        # to one side of the bed: the prime tower needs the room beside it
        with zipfile.ZipFile(out) as z:
            model = z.read("3D/3dmodel.model").decode()
        import re
        x = float(re.search(r'<item [^>]*transform="1 0 0 0 1 0 0 0 1 ([-\d.]+)', model).group(1))
        width = small_card().size_mm[0]
        self.assertAlmostEqual(x + width / 2, 256 - calibration.BED_EDGE, places=3)


class PerspectiveTests(unittest.TestCase):
    def test_four_points_map_exactly(self):
        src = [(0, 0), (100, 0), (100, 50), (0, 50)]
        dst = [(10, 20), (210, 40), (190, 160), (5, 130)]
        h = calibration.homography(src, dst)
        for (x, y), (u, v) in zip(src, dst, strict=True):
            px, py = calibration.apply(h, x, y)
            self.assertAlmostEqual(px, u, places=6)
            self.assertAlmostEqual(py, v, places=6)


class PhotoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.card = small_card()
        # the card at an angle in the picture: top left, top right, bottom right, bottom left marks
        self.corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        self.picture = self.tmp / "card.png"
        self.picture.write_bytes(photo(self.card, TRUTH, self.corners))

    def test_reads_each_stack_despite_light_and_cast(self):
        labs = calibration.read_photo(self.picture, self.corners, self.card)
        for got, want in zip(labs, TRUTH, strict=True):
            self.assertLess(delta_e76(got, want), 3.0, (got, want))

    def test_corners_clicked_from_another_one(self):
        # started from the top right: the notch by the top left mark puts it right
        turned = self.corners[1:] + self.corners[:1]
        for clicked in (turned, turned[::-1]):        # and the other way round the card
            labs = calibration.read_photo(self.picture, clicked, self.card)
            for got, want in zip(labs, TRUTH, strict=True):
                self.assertLess(delta_e76(got, want), 3.0)

    def test_says_what_was_corrected(self):
        reading = calibration.measure(self.picture, self.corners, self.card)
        self.assertEqual(reading.glare, [])
        self.assertEqual(reading.brighter, "right")
        self.assertGreater(reading.brighter_by, 0.3)       # 0.6 to 1.0 across: about half again
        self.assertEqual(reading.cast, "cool")             # the made-up photo is bluish
        self.assertIn("right", reading.summary())
        for got, want in zip(reading.labs, TRUTH, strict=True):
            self.assertLess(delta_e76(got, want), 3.0)

    def test_finds_a_reflection(self):
        shiny = self.tmp / "shiny.png"
        shiny.write_bytes(photo(self.card, TRUTH, self.corners, glare=2))
        reading = calibration.measure(shiny, self.corners, self.card)
        self.assertEqual(reading.glare, [2])
        self.assertIn("reflection", reading.summary())

    def test_glints_off_the_texture_are_not_reflections(self):
        # a real print's lines catch the light in tiny spots all over: the middle value
        # ignores them, so they're no reason to retake the photo
        textured = self.tmp / "textured.png"
        textured.write_bytes(photo(self.card, TRUTH, self.corners, glints=True))
        reading = calibration.measure(textured, self.corners, self.card)
        self.assertEqual(reading.glare, [])
        for got, want in zip(reading.labs, TRUTH, strict=True):
            self.assertLess(delta_e76(got, want), 3.0)

    def test_a_light_yellow_is_not_a_reflection(self):
        # yellow filament can read as light as the white: that's its colour, not glare
        light = [TRUTH[0], (97.5, -15.0, 70.0), TRUTH[2], TRUTH[3]]
        picture = self.tmp / "yellow.png"
        picture.write_bytes(photo(self.card, light, self.corners))
        self.assertEqual(calibration.measure(picture, self.corners, self.card).glare, [])

    def test_a_photo_of_another_card(self):
        # the old red, yellow and blue card read as the new cyan, magenta and yellow one: its
        # swatches measure the wrong colours, and saving them would give nonsense
        wrong = [TRUTH[0], TRUTH[1], TRUTH[2], (50.0, 60.0, 45.0)]     # the blue stack prints red
        picture = self.tmp / "other card.png"
        picture.write_bytes(photo(self.card, wrong, self.corners))
        reading = calibration.measure(picture, self.corners, self.card)
        self.assertIn("blue", reading.mismatch.lower())
        self.assertIn("red", reading.mismatch.lower())
        self.assertIn("another card", reading.summary())
        self.assertEqual(calibration.measure(self.picture, self.corners, self.card).mismatch, "")

    def test_a_light_coloured_filament_is_not_another_card(self):
        # a real cyan filament can be much lighter than the cyan the card was made for, and so
        # about as far from it as from white: it's still clearly coloured, so it isn't "white"
        card = calibration.make_card(["white", "cyan", "magenta", "yellow"], "PLA", layers=1)
        measured = {0: (91.0, -1.0, 0.0), 1: (82.0, -29.0, -28.0), 2: (68.0, 67.0, -30.0), 3: (95.0, -17.0, 85.0)}
        labs = [measured[recipe[0]] for recipe in card.recipes]
        self.assertEqual(calibration._misfit(card, labs), "")

    def test_becomes_a_colour_database(self):
        labs = calibration.read_photo(self.picture, self.corners, self.card)
        path = calibration.save_colordb(self.card, labs, self.tmp / "mine.json", name="My white and blue")
        db = colordb.load(path)
        self.assertEqual(db.name, "My white and blue")
        self.assertEqual([c.colour for c in db.channels], ["White", "Blue"])
        self.assertEqual(len(db.entries), 4)
        self.assertEqual(db.base_channel, 0)
        self.assertEqual(db.colour_layers, 2)
        self.assertEqual(db.nearest(TRUTH[3]).recipe, self.card.recipes[3])

    def test_not_a_picture(self):
        bad = self.tmp / "bad.jpg"
        bad.write_bytes(b"nope")
        with self.assertRaises(calibration.CalibrationError):
            calibration.read_photo(bad, self.corners, self.card)



class CommandTests(unittest.TestCase):
    def setUp(self):
        import contextlib
        import io

        from test_convert import TARGET, make_profiles

        from plateshift import cli
        from plateshift.profiles import ProfileLibrary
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

    def test_make_the_card_then_read_its_photo(self):
        out = self.tmp / "card.3mf"
        code, text, err = self.run_cli("calibrate", "card", "--loaded", "white,blue", "--layers", "2",
                                       "-o", str(out))
        self.assertEqual(code, 0, err)
        self.assertTrue(out.is_file())
        described = Path(str(out) + ".card.json")
        self.assertTrue(described.is_file())
        self.assertIn("photo", text.lower())                 # what to do next is said
        card = calibration.Card.from_json(json.loads(described.read_text(encoding="utf-8")))
        corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        picture = self.tmp / "photo.png"
        picture.write_bytes(photo(card, TRUTH, corners))
        mine = self.tmp / "mine.json"
        code, text, err = self.run_cli("calibrate", "read", str(picture), "--card", str(described), "--corners",
                                       " ".join(f"{x:g},{y:g}" for x, y in corners), "--name", "Mine",
                                       "-o", str(mine))
        self.assertEqual(code, 0, err)
        db = colordb.load(mine)
        self.assertEqual((db.name, len(db.entries)), ("Mine", 4))
        self.assertIn("--db", text)                           # how to use it is said

    def test_mistakes_are_explained(self):
        code, _, err = self.run_cli("calibrate", "card", "--loaded", "red,yellow,blue,black")
        self.assertEqual(code, 2)
        self.assertIn("white", err)
        card = self.tmp / "c.json"
        card.write_text(json.dumps(small_card().to_json()), encoding="utf-8")
        code, _, err = self.run_cli("calibrate", "read", str(self.tmp / "none.png"), "--card", str(card),
                                    "--corners", "1,2 3,4 5,6")
        self.assertEqual(code, 2)
        self.assertIn("four", err)
        # a photo of another card isn't saved
        corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        other = self.tmp / "other.png"
        other.write_bytes(photo(small_card(), [TRUTH[0], TRUTH[1], TRUTH[2], (50.0, 60.0, 45.0)], corners))
        out = self.tmp / "nope.json"
        code, _, err = self.run_cli("calibrate", "read", str(other), "--card", str(card), "--corners",
                                    " ".join(f"{x:g},{y:g}" for x, y in corners), "-o", str(out))
        self.assertEqual(code, 2)
        self.assertIn("another card", err)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
