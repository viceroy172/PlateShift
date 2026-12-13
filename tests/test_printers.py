from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift.printers import BY_KEY, HEAT_LIMITS, TARGETS, heat_limits  # noqa: E402


class PrinterListTests(unittest.TestCase):
    def test_keys_and_file_suffixes_are_unique(self):
        self.assertEqual(len(BY_KEY), len(TARGETS))
        self.assertEqual(len({t.suffix for t in TARGETS}), len(TARGETS))
        self.assertEqual(len({t.label for t in TARGETS}), len(TARGETS))

    def test_every_printer_is_described_sensibly(self):
        for t in TARGETS:
            with self.subTest(t.key):
                self.assertIn(t.toolheads, (1, 2, 4))   # 2: the Guider 3 Ultra's two nozzles
                self.assertTrue(t.machine and t.default_process and t.vendor)
                for machine, process in t.preset_names():
                    self.assertIn("0.4", machine)
                    self.assertTrue(process.startswith("0.20"))   # snapmaker leaves out the mm
                self.assertTrue(set(t.slicers) <= {"Flash Studio", "OrcaSlicer", "Creality Print"})
                if t.toolheads == 1:
                    self.assertIn("single colour", t.label)

    def test_heat_limits_are_for_known_printers_and_sensible(self):
        for key, (nozzle, bed) in HEAT_LIMITS.items():
            with self.subTest(key):
                self.assertIn(key, BY_KEY)
                self.assertTrue(250 <= nozzle <= 450, nozzle)
                self.assertTrue(bed == 0 or 60 <= bed <= 150, bed)
        self.assertEqual(heat_limits(BY_KEY["ad5m"]), (280, 110))
        self.assertEqual(heat_limits(BY_KEY["k1maxcfs"]), heat_limits(BY_KEY["k1max"]))
        # a printer whose maker's figures aren't known has no limit
        self.assertEqual(heat_limits(BY_KEY["a5"]), (0, 0))

    def test_elegoo_centauri_carbon_alone_and_with_canvas(self):
        alone, canvas = BY_KEY["cc"], BY_KEY["cccanvas"]
        self.assertEqual((alone.vendor, alone.machine), ("Elegoo", "Elegoo Centauri Carbon 0.4 nozzle"))
        self.assertEqual(canvas.machine, alone.machine)
        self.assertEqual((alone.toolheads, canvas.toolheads, canvas.slot_word), (1, 4, "Slot"))
        self.assertIn("single colour", alone.label)
        self.assertIn("CANVAS", canvas.label)
        self.assertEqual(alone.slicers, ("OrcaSlicer",))
        self.assertEqual(heat_limits(alone), (320, 110))
        self.assertEqual(heat_limits(canvas), (320, 110))

    def test_one_nozzle_colour_printers_say_slot(self):
        for key in ("ad5x", "k1cfs", "k1maxcfs", "k1max2025cfs", "k2plus", "sparkxi7", "sparkxi8"):
            self.assertEqual(BY_KEY[key].slot_word, "Slot", key)
        self.assertEqual(BY_KEY["c5p"].slot_word, "Toolhead")
        self.assertEqual(BY_KEY["k1"].slot_word, "Filament")


if __name__ == "__main__":
    unittest.main()
