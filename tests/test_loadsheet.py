from __future__ import annotations

import datetime
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import loadsheet  # noqa: E402
from plateshift.convert import Report, SlotMapping, convert  # noqa: E402
from plateshift.heights import Pause  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402


class LoadSheetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")

    def report(self):
        src = write_project(self.tmp / "Dragon.3mf", bambu_settings(), [[(128, 128)]])
        return convert(src, self.tmp / "Dragon - T.3mf", TARGET, self.lib)

    def test_every_toolhead_with_its_filament(self):
        text = loadsheet.text(self.report(), today=datetime.date(2026, 12, 12))
        self.assertIn("Project:  Dragon - T.3mf", text)
        self.assertIn("From:     Dragon.3mf", text)
        lines = text.splitlines()
        first = next(line for line in lines if line.strip().startswith("Toolhead 1"))
        self.assertIn("#000000", first)
        self.assertIn("Testvendor PLA Basic @T", first)
        self.assertIn("<- Bambu PLA Basic @BBL X1C (PLA)", first)
        self.assertEqual(sum(line.strip().startswith("Toolhead ") for line in lines), 4)
        self.assertIn("on 2026-12-12", text)
        self.assertNotIn("Filament used", text)

    def test_weights_after_a_test_slice(self):
        text = loadsheet.text(self.report(), grams_each=[12.34, 0, 5.0, 0])
        self.assertIn("  Toolhead 1: 12.3 g", text)
        self.assertNotIn("Toolhead 2: 0", text)
        self.assertIn("  Total: 17.3 g", text)

    def test_spool_changes_and_merges(self):
        report = Report(Path("a.3mf"), Path("a - T.3mf"), "Test C5P", "p",
                        slots=[SlotMapping(1, "#000000", "Black", "PLA", "PLA @T", sources=[1]),
                               SlotMapping(2, "#FF0000", "Red", "PLA", "PLA @T", sources=[2, 3])],
                        pauses=[Pause(0, 12.4, 2, 2, 3)], names={3: "PLA Yellow"})
        text = loadsheet.text(report)
        self.assertIn("colours 2 + 3 (swapped during the print)", text)
        self.assertIn("Spool changes", text)
        self.assertIn("Pause at 12.4 mm: put colour 3 (PLA Yellow) in toolhead 2", text)

    def test_nothing_to_load_means_no_sheet(self):
        report = Report(Path("a.3mf"), self.tmp / "a - T.3mf", "One nozzle", "p",
                        slots=[SlotMapping(1, "#000000", "Black", "PLA", "PLA @T", sources=[1])])
        self.assertFalse(loadsheet.wanted(report))
        self.assertIsNone(loadsheet.write(report))
        self.assertFalse(loadsheet.path_for(report.output).exists())

    def test_written_beside_the_output(self):
        path = loadsheet.write(self.report())
        self.assertEqual(path, self.tmp / "Dragon - T - load sheet.txt")
        self.assertTrue(path.read_text(encoding="utf-8").startswith("LOAD SHEET"))


if __name__ == "__main__":
    unittest.main()
