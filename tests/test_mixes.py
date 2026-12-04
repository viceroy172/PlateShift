from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_convert as tc  # noqa: E402
from make_project import bambu_settings, write_project  # noqa: E402
from plateshift import paint  # noqa: E402
from plateshift.convert import _percentages, analyse, convert, source_mixes  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

ORCA = replace(tc.TARGET, slicers=("OrcaSlicer",))
ONE = replace(tc.TARGET, toolheads=1)


def mixed_settings(**overrides) -> dict:
    """four filaments, then 5 = mostly 3 with some 4, 6 = 3, 4 and 1"""
    n = 6
    settings = bambu_settings(
        filament_settings_id=["Bambu PLA Basic @BBL X1C"] * n,
        filament_type=["PLA"] * n,
        filament_colour=["#000000", "#FFFFFF", "#00FFFF", "#FF00FF", "#33CCFF", "#808080"],
        filament_ids=["GFA00"] * n,
        nozzle_temperature=["220"] * n,
        filament_is_mixed=["0", "0", "0", "0", "1", "1"],
        filament_mixed_components=["", "", "", "", "3,4", "3,4,1"],
        filament_mixed_sublayer_ratios=["", "", "", "", "0.8500,0.1500", "0.5000,0.3000,0.2000"],
        filament_mixed_gradient=["0"] * n,
        enable_mixed_color_sublayer="1")
    settings.update(overrides)
    return settings


class SourceMixTests(unittest.TestCase):
    def test_mixes_are_read_with_their_shares(self):
        mixes = source_mixes(mixed_settings())
        self.assertEqual(list(mixes), [5, 6])
        self.assertEqual([n for n, _ in mixes[6]], [3, 4, 1])
        self.assertAlmostEqual(mixes[5][0][1], 0.85)

    def test_a_mix_of_a_mix_or_a_missing_filament_is_left_out(self):
        mixes = source_mixes(mixed_settings(filament_mixed_components=["", "", "", "", "3,6", "9,4"]))
        self.assertEqual(mixes[5], ((3, 1.0),))
        self.assertEqual(mixes[6], ((4, 1.0),))

    def test_percentages_add_up_and_none_is_left_out(self):
        self.assertEqual(_percentages([1, 1, 1]), [34, 33, 33])
        self.assertEqual(_percentages([0.001, 0.999]), [1, 99])


class MixConvertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = ProfileLibrary(tc.make_profiles(self.tmp / "profiles"), "Testvendor")
        # objects 1-4 print in filaments 1-4; 1 is painted mix 5, 2 mix 6
        self.src = write_project(self.tmp / "in.3mf", mixed_settings(),
                                 [[(40, 40), (80, 40), (120, 40), (160, 40)]],
                                 paint={1: paint.encode(5), 2: paint.encode(6)})

    def convert(self, target=tc.TARGET, **kw):
        out = self.tmp / "out.3mf"
        report = convert(self.src, out, target, self.lib, **kw)
        with zipfile.ZipFile(out) as z:
            settings = json.loads(z.read("Metadata/project_settings.config"))
            states = paint.used_states(z.read("3D/3dmodel.model").decode())
        return report, settings, states

    def test_mixes_take_no_toolhead(self):
        plan = analyse(self.src, tc.TARGET, self.lib)
        self.assertEqual(plan.merge, [1, 2, 3, 4, 3, 3])

    def test_flash_studio_gets_its_mix_rows(self):
        report, s, states = self.convert()
        self.assertEqual(len(s["filament_colour"]), 4)
        rows = s["mixed_filament_definitions"].split(";")
        self.assertTrue(rows[0].startswith("3,4,1,1,15,0,g,w,m2,d0,"), rows[0])
        self.assertTrue(rows[1].startswith("3,4,1,1,38,0,g341,w50/30/20,m0,d0,"), rows[1])
        # every pair of toolheads listed as deleted, or the slicer adds them as mixes
        self.assertEqual(len(rows), 2 + 6)
        self.assertTrue(all(",0,0,50,0,g,w,m2,d1," in r for r in rows[2:]))
        self.assertEqual(set(states), {5, 6})
        self.assertNotIn("filament_is_mixed", s)
        self.assertEqual([m.number for m in report.mixes], [5, 6])

    def test_orcaslicer_gets_a_slot_per_mix(self):
        report, s, states = self.convert(ORCA)
        self.assertEqual(len(s["filament_colour"]), 6)
        self.assertEqual(s["filament_colour"][4:], ["#33CCFF", "#808080"])
        self.assertEqual(s["filament_is_mixed"], ["0"] * 4 + ["1", "1"])
        self.assertEqual(s["filament_mixed_components"][4:], ["3,4", "3,4,1"])
        self.assertEqual(s["filament_mixed_sublayer_ratios"][4:], ["0.8500,0.1500", "0.5000,0.3000,0.2000"])
        self.assertEqual(s["filament_settings_id"][4], s["filament_settings_id"][2])
        self.assertEqual(len(s["nozzle_temperature"]), 6)
        self.assertEqual(s["enable_mixed_color_sublayer"], "1")
        self.assertNotIn("mixed_filament_definitions", s)
        self.assertEqual(set(states), {5, 6})

    def test_a_mix_on_one_toolhead_is_that_toolhead(self):
        # 3 and 4 share toolhead 3: mix 5 is just toolhead 3, mix 6 is 3 with some 1
        report, s, states = self.convert(merge=[1, 2, 3, 3, 1, 1])
        rows = s["mixed_filament_definitions"].split(";")
        self.assertTrue(rows[0].startswith("3,1,1,1,20,"), rows[0])
        self.assertEqual(set(states), {3, 4})
        self.assertEqual([(m.number, m.parts) for m in report.mixes], [(4, ((3, 80), (1, 20)))])

    def test_the_same_mix_twice_is_one(self):
        self.src = write_project(self.tmp / "in.3mf",
                                 mixed_settings(filament_mixed_components=["", "", "", "", "3,4", "3,4"],
                                                filament_mixed_sublayer_ratios=["", "", "", "", "0.5,0.5", "1,1"]),
                                 [[(40, 40), (80, 40), (120, 40), (160, 40)]],
                                 paint={1: paint.encode(5), 2: paint.encode(6)})
        report, s, states = self.convert()
        self.assertEqual(set(states), {5})
        self.assertEqual(report.mixes[0].sources, [5, 6])

    def test_one_filament_printer_prints_mixes_in_their_main_colour(self):
        report, s, states = self.convert(ONE)
        self.assertEqual(report.mixes, [])
        self.assertEqual(set(states), {1})


if __name__ == "__main__":
    unittest.main()
