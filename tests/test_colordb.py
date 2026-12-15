from __future__ import annotations

import json
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import colordb  # noqa: E402
from plateshift.colour import delta_e76  # noqa: E402

BAMBU_CMYW = colordb.DATA / "PLA" / "BambuLab" / "CMYW_008_5L.json"


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.db = colordb.load(BAMBU_CMYW)

    def test_reads_the_file_as_it_is(self):
        raw = json.loads(BAMBU_CMYW.read_text(encoding="utf-8"))
        db = self.db
        self.assertEqual(db.name, raw["name"])
        # palette order comes from the file: it differs from file to file
        self.assertEqual([c.colour for c in db.channels], [c["color"] for c in raw["palette"]])
        self.assertEqual([c.colour for c in db.channels], ["White", "Yellow", "Magenta", "Cyan"])
        self.assertEqual(len(db.entries), 1024)
        self.assertEqual(db.colour_layers, 5)
        self.assertEqual(db.base_layers, 10)
        self.assertEqual(db.base_channel, 0)
        self.assertAlmostEqual(db.layer_height, 0.08)
        self.assertAlmostEqual(db.line_width, 0.42)
        self.assertEqual(db.entries[1].recipe, tuple(raw["entries"][1]["recipe"]))   # top first already

    def test_channels_get_a_colour_to_show(self):
        self.assertEqual(self.db.channels[0].hex, "#FFFFFF")
        for c in self.db.channels:
            self.assertRegex(c.hex, r"^#[0-9A-F]{6}$")
        self.assertNotEqual(len({c.hex for c in self.db.channels}), 1)

    def test_nearest_finds_an_entry_by_its_own_colour(self):
        for entry in self.db.entries[::37]:
            found = self.db.nearest(entry.lab)
            self.assertEqual(delta_e76(found.lab, entry.lab), 0.0)

    def test_nearest_agrees_with_checking_every_entry(self):
        rng = random.Random(7)
        for _ in range(300):
            lab = (rng.uniform(0, 100), rng.uniform(-90, 90), rng.uniform(-90, 90))
            best = min(self.db.entries, key=lambda e: delta_e76(e.lab, lab))
            self.assertAlmostEqual(delta_e76(self.db.nearest(lab).lab, lab), delta_e76(best.lab, lab))

    def test_bottom_to_top_recipes_are_turned_top_first(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        raw = json.loads(BAMBU_CMYW.read_text(encoding="utf-8"))
        raw["layer_order"] = "Bottom2Top"
        raw["entries"] = raw["entries"][:3]
        path = tmp / "flipped.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        db = colordb.load(path)
        self.assertEqual(db.entries[1].recipe, tuple(reversed(raw["entries"][1]["recipe"])))

    def test_a_broken_file_is_explained(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bad = tmp / "bad.json"
        bad.write_text('{"name": "x", "palette": []}', encoding="utf-8")
        with self.assertRaises(colordb.ColorDBError):
            colordb.load(bad)


class FindTests(unittest.TestCase):
    def test_every_bundled_database_loads(self):
        found = colordb.bundled()
        self.assertEqual(len(found), 12)
        for material, brand, kind, path in found:
            db = colordb.load(path)
            self.assertEqual(len(db.channels), 4, path)
            self.assertIn(kind, ("CMYW", "RYBW"))
            self.assertIn(material, ("PLA", "PETG"))
            self.assertTrue(db.entries)

    def test_by_palette_brand_and_material(self):
        self.assertEqual(colordb.find("cmyw", "BambuLab", "PLA"), BAMBU_CMYW)
        self.assertEqual(colordb.find("RYBW", "elegoo", "pla"),
                         colordb.DATA / "PLA" / "Elegoo" / "RYBW_008_5L.json")

    def test_a_missing_brand_names_the_ones_there_are(self):
        with self.assertRaises(colordb.ColorDBError) as e:
            colordb.find("cmyw", "Creality", "PLA")
        self.assertIn("Aliz", str(e.exception))
        self.assertIn("BambuLab", str(e.exception))

    def test_your_own_file(self):
        self.assertEqual(colordb.find(str(BAMBU_CMYW)), BAMBU_CMYW)
        with self.assertRaises(colordb.ColorDBError):
            colordb.find("nowhere/at/all.json")

    def test_the_licence_is_beside_them(self):
        self.assertIn("Apache License", (colordb.DATA / "LICENSE").read_text(encoding="utf-8"))


class PackagingTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_every_package_is_installed(self):
        # pyproject lists packages by name: a new one left off is missing from a pip install
        import re
        listed = re.search(r'^packages = \[(.*)\]$', (self.ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
        names = {n.strip().strip('"') for n in listed.group(1).split(",")}
        found = {".".join(p.parent.relative_to(self.ROOT).parts)
                 for p in (self.ROOT / "plateshift").rglob("__init__.py")}
        self.assertEqual(names, found)

    def test_the_databases_go_into_every_build(self):
        # a build without them can't make a colour print
        text = (self.ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"data/colordbs/*/*/*.json"', text)
        self.assertIn('"data/colordbs/LICENSE"', text)
        for build in ("build_exe.bat", ".github/workflows/linux.yml", ".github/workflows/macos.yml"):
            text = (self.ROOT / build).read_text(encoding="utf-8")
            self.assertRegex(text, r"--add-data \S*plateshift[/\\]data[;:]plateshift[/\\]data", build)


if __name__ == "__main__":
    unittest.main()
