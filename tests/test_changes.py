from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import changes  # noqa: E402
from plateshift.changes import ADAPTED, DROPPED, KEPT, REPLACED  # noqa: E402
from plateshift.convert import convert  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402


class CompareTests(unittest.TestCase):
    def test_kinds(self):
        src = {"wall_loops": "3", "outer_wall_speed": "200", "ams_only": "1", "same": "2",
               "ensure_vertical_shell_thickness": "enabled", "print_settings_id": "x"}
        out = {"wall_loops": "3", "outer_wall_speed": "120", "same": "2.0",
               "ensure_vertical_shell_thickness": "ensure_all", "print_settings_id": "y", "new_one": "1"}
        found = {c.key: c for c in changes.compare(
            src, out, {"wall_loops", "ensure_vertical_shell_thickness"}, {"outer_wall_speed": changes.PROCESS})}
        self.assertEqual(found["outer_wall_speed"].kind, REPLACED)
        self.assertEqual(found["outer_wall_speed"].origin, "print profile")
        self.assertEqual(found["ams_only"].kind, DROPPED)
        self.assertEqual(found["ensure_vertical_shell_thickness"].kind, ADAPTED)
        # unchanged, equal as numbers, preset names and new settings aren't listed
        for key in ("wall_loops", "same", "print_settings_id", "new_one"):
            self.assertNotIn(key, found)

    def test_kept_over_the_profile(self):
        found = changes.kept_over_profile({"wall_loops": "3", "brim_type": "no_brim"},
                                          {"wall_loops": "2", "brim_type": "no_brim"},
                                          {"wall_loops", "brim_type"})
        self.assertEqual([(c.kind, c.key, c.design, c.now) for c in found], [(KEPT, "wall_loops", "3", "2")])

    def test_values_are_short(self):
        self.assertEqual(changes.show(["220", "220", "220"]), "220")
        self.assertEqual(changes.show(["220", "230"]), "220, 230")
        self.assertEqual(changes.show("G28\nG1 X0"), "(G-code, 2 lines)")
        self.assertEqual(changes.show("x" * 100), "x" * 77 + "...")

    def test_lines_and_summary(self):
        found = [changes.Change(KEPT, "wall_loops", "3", "2"),
                 changes.Change(REPLACED, "outer_wall_speed", "200", "120", "print profile"),
                 changes.Change(DROPPED, "ams_only", "1", "")]
        text = changes.lines(found)
        self.assertIn("  Walls: 3  (profile: 2)", text)
        self.assertIn("  Outer wall speed: 200 -> 120  [print profile]", text)
        self.assertIn("  Ams only: 1", text)
        self.assertEqual(changes.summary(found),
                         "Settings: 1 kept from the design, 1 from the new printer's profiles, 1 left out")


class ConvertChangesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")

    def test_a_conversion_lists_its_changes(self):
        src = write_project(self.tmp / "in.3mf", bambu_settings(), [[(128, 128)]])
        report = convert(src, self.tmp / "out.3mf", TARGET, self.lib)
        kinds = {c.key: c.kind for c in report.changes}
        self.assertEqual(kinds.get("machine_start_gcode"), REPLACED)
        start = next(c for c in report.changes if c.key == "machine_start_gcode")
        self.assertEqual(start.origin, "printer")
        self.assertTrue(any(k == KEPT for k in kinds.values()), kinds)
        # every change is shown once
        self.assertEqual(len(kinds), len(report.changes))


if __name__ == "__main__":
    unittest.main()
