from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import zipfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_project import bambu_settings, write_project  # noqa: E402
from plateshift import paint, render, thumbnails  # noqa: E402
from plateshift.convert import plate_previews  # noqa: E402
from plateshift.thumbnails import decode  # noqa: E402

COLOURS = ["#FF0000", "#00FF00", "#0000FF", "#FFFF00"]


def _main_colour(png: bytes) -> tuple[int, int, int]:
    """the hue most of the picture is drawn in, as which of r, g, b are strongest"""
    width, height, rgba = decode(png)
    seen = Counter()
    for i in range(0, len(rgba), 4):
        if rgba[i + 3]:
            r, g, b = rgba[i:i + 3]
            top = max(r, g, b)
            seen[tuple(int(c > top * 0.6) for c in (r, g, b))] += 1
    return seen.most_common(1)[0][0]


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def read(self, path: Path):
        with zipfile.ZipFile(path) as z:
            models = {"3D/3dmodel.model": z.read("3D/3dmodel.model").decode()}
            settings = z.read("Metadata/model_settings.config").decode()
        from plateshift.convert import _plate_of_instances
        plate_of, _ = _plate_of_instances(settings)
        return models, settings, plate_of

    def test_each_plate_in_its_filament_colour(self):
        # object n prints in filament n: plate 1 red, plate 2 green
        src = write_project(self.tmp / "p.3mf", bambu_settings(), [[(50, 50)], [(50, 50)]])
        models, settings, plate_of = self.read(src)
        first = render.picture(models, "3D/3dmodel.model", settings, plate_of, 0, COLOURS)
        second = render.picture(models, "3D/3dmodel.model", settings, plate_of, 1, COLOURS)
        self.assertTrue(first.startswith(b"\x89PNG"))
        self.assertEqual(_main_colour(first), (1, 0, 0))
        self.assertEqual(_main_colour(second), (0, 1, 0))

    def test_painted_colours_show(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(), [[(50, 50)]], paint={1: paint.encode(3)})
        models, settings, plate_of = self.read(src)
        png = render.picture(models, "3D/3dmodel.model", settings, plate_of, 0, COLOURS)
        self.assertEqual(_main_colour(png), (0, 0, 1))

    def test_colour_changes_at_heights_show(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(), [[(50, 50)]])
        models, settings, plate_of = self.read(src)
        events = [{"type": "2", "top_z": "0.5", "extruder": "4"}]
        png = render.picture(models, "3D/3dmodel.model", settings, plate_of, 0, COLOURS, events)
        self.assertEqual(_main_colour(png), (1, 1, 0))

    def test_an_empty_plate_has_no_picture(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(), [[(50, 50)]])
        models, settings, plate_of = self.read(src)
        self.assertIsNone(render.picture(models, "3D/3dmodel.model", settings, plate_of, 3, COLOURS))

    def test_fills_the_picture_on_a_clear_background(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(), [[(50, 50), (80, 50)]])
        models, settings, plate_of = self.read(src)
        width, height, rgba = decode(render.picture(models, "3D/3dmodel.model", settings, plate_of, 0,
                                                    COLOURS, size=64))
        self.assertEqual((width, height), (64, 64))
        alpha = rgba[3::4]
        self.assertEqual(alpha[0], 0)          # corner left clear
        drawn = sum(1 for a in alpha if a)
        self.assertTrue(64 * 64 * 0.1 < drawn < 64 * 64 * 0.9, drawn)


class PlatePreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_a_project_without_pictures_gets_them_drawn(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(filament_colour=COLOURS), [[(50, 50)], [(50, 50)]])
        pictures = plate_previews(src)
        self.assertEqual(len(pictures), 2)
        self.assertEqual([_main_colour(p) for p in pictures], [(1, 0, 0), (0, 1, 0)])

    def test_saved_pictures_are_kept_and_only_the_missing_drawn(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(filament_colour=COLOURS), [[(50, 50)], [(50, 50)]])
        saved = render.draw([((0, 0, 0), (1, 0, 0), (0, 1, 0), 3)], COLOURS, 16)
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Metadata/plate_1.png", saved)
        pictures = plate_previews(src)
        self.assertEqual(pictures[0], saved)
        self.assertEqual(_main_colour(pictures[1]), (0, 1, 0))

    def test_the_printer_gets_a_drawn_picture_too(self):
        src = write_project(self.tmp / "p.3mf", bambu_settings(filament_colour=COLOURS), [[(50, 50)], [(50, 50)]])
        gcode = self.tmp / "plate_2.gcode"
        gcode.write_text("; HEADER_BLOCK_START\n; HEADER_BLOCK_END\n\nG28\n; thumbnails = 96x96/PNG\n")
        self.assertTrue(thumbnails.add(gcode, src))
        self.assertIn("; thumbnail begin 96x96", gcode.read_text())

    def test_an_unreadable_file_has_none(self):
        bad = self.tmp / "bad.3mf"
        bad.write_bytes(b"not a zip")
        self.assertEqual(plate_previews(bad), [])


if __name__ == "__main__":
    unittest.main()
