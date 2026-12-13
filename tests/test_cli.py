from __future__ import annotations

import argparse
import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, LayoutTests, make_profiles  # noqa: E402

from plateshift import __main__ as entry  # noqa: E402
from plateshift import cli  # noqa: E402
from plateshift.cli import build_parser  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402


class LauncherTests(unittest.TestCase):
    def test_every_command_goes_to_the_command_line(self):
        # a missing one opens the window instead and waits forever
        sub = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
        self.assertEqual(set(sub.choices), entry.COMMANDS - {"-h", "--help", "--version"})

    def test_version_names_the_release_and_repo(self):
        from plateshift import REPO_URL, __version__
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as done:
            cli.main(["--version"])
        self.assertEqual(done.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"PlateShift {__version__} {REPO_URL}")


class ConvertCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        user = self.tmp / "user"
        (user / "process").mkdir(parents=True)
        (user / "process" / "0.20mm Mine @T.json").write_text(
            '{"name": "0.20mm Mine @T", "inherits": "0.20mm Standard @T", "wall_loops": "4"}', encoding="utf-8")
        lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor", [("OrcaSlicer", user)])
        self.saved = cli._library
        cli._library = lambda target, profiles: (TARGET, lib)
        self.addCleanup(setattr, cli, "_library", self.saved)

    def run_cli(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_processes_lists_yours_first(self):
        code, out, _ = self.run_cli("processes")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "0.20mm Mine @T  (0.20 mm layers)  [yours, OrcaSlicer]")
        self.assertIn("0.12mm Standard @T  (0.12 mm layers)", lines)

    def test_convert_with_your_print_profile(self):
        src = write_project(self.tmp / "in.3mf", bambu_settings(), [[(128, 128)]])
        code, out, err = self.run_cli("convert", str(src), "--process", "0.20mm Mine @T")
        self.assertEqual(code, 0, err)
        self.assertIn("Process: 0.20mm Mine @T (yours, from OrcaSlicer)", out)

    def test_print_profile_mistakes_are_explained(self):
        src = write_project(self.tmp / "in.3mf", bambu_settings(), [[(128, 128)]])
        code, _, err = self.run_cli("convert", str(src), "--process", "Nope")
        self.assertEqual(code, 2)
        self.assertIn("plateshift processes --printer", err)
        code, _, err = self.run_cli("convert", str(src), "--keep-design")
        self.assertEqual(code, 2)
        self.assertIn("only matters with --process", err)

    def test_one_bad_file_doesnt_stop_a_batch(self):
        bad = self.tmp / "bad.3mf"
        bad.write_bytes(b"not a zip")
        good = write_project(self.tmp / "good.3mf", bambu_settings(), [[(128, 128)]])
        code, out, err = self.run_cli("convert", str(bad), str(good))
        self.assertEqual(code, 1)
        self.assertIn("bad.3mf", err)
        self.assertTrue((self.tmp / "good - T.3mf").exists())

    def test_existing_output_is_kept_unless_overwrite(self):
        good = write_project(self.tmp / "good.3mf", bambu_settings(), [[(128, 128)]])
        self.run_cli("convert", str(good))
        (self.tmp / "good - T.3mf").write_text("edited")
        self.run_cli("convert", str(good))
        self.assertEqual((self.tmp / "good - T.3mf").read_text(), "edited")
        self.assertTrue((self.tmp / "good - T (2).3mf").exists())
        self.run_cli("convert", str(good), "--overwrite")
        self.assertNotEqual((self.tmp / "good - T.3mf").read_bytes(), b"edited")

    def test_one_output_file_for_several_inputs_is_refused(self):
        a = write_project(self.tmp / "a.3mf", bambu_settings(), [[(128, 128)]])
        b = write_project(self.tmp / "b.3mf", bambu_settings(), [[(128, 128)]])
        code, _, err = self.run_cli("convert", str(a), str(b), "-o", str(self.tmp / "out.3mf"))
        self.assertEqual(code, 2)
        self.assertIn("use a folder", err)
        self.assertFalse((self.tmp / "out.3mf").exists())

    def test_inspect_lists_colours_and_presets(self):
        good = write_project(self.tmp / "good.3mf", bambu_settings(), [[(128, 128)]])
        code, out, _ = self.run_cli("inspect", str(good))
        self.assertEqual(code, 0)
        self.assertIn("4 colours", out)
        self.assertIn("toolhead 3: Generic PETG @T", out)
        self.assertNotIn("plates:", out)

    def three_plates(self) -> Path:
        step = 256 * 1.2
        return write_project(self.tmp / "three.3mf", bambu_settings(),
                             [[(128, 128)], [(128 + step, 128)], [(128, 128 - step)]])

    def test_inspect_lists_plates(self):
        code, out, _ = self.run_cli("inspect", str(self.three_plates()))
        self.assertEqual(code, 0)
        self.assertIn("3 plates: Plate 1, Plate 2, Plate 3", out)

    def test_load_sheet_beside_the_file(self):
        src = write_project(self.tmp / "Cat.3mf", bambu_settings(), [[(128, 128)]])
        code, out, err = self.run_cli("convert", str(src), "-o", str(self.tmp / "Cat out.3mf"), "--load-sheet")
        self.assertEqual(code, 0, err)
        sheet = self.tmp / "Cat out - load sheet.txt"
        self.assertTrue(sheet.exists())
        self.assertIn(f"Load sheet: {sheet}", out)
        self.run_cli("convert", str(src), "-o", str(self.tmp / "plain.3mf"))
        self.assertFalse((self.tmp / "plain - load sheet.txt").exists())

    def test_changes_are_listed_on_request(self):
        src = write_project(self.tmp / "Dog.3mf", bambu_settings(), [[(128, 128)]])
        code, out, _ = self.run_cli("convert", str(src), "-o", str(self.tmp / "a.3mf"))
        self.assertEqual(code, 0)
        self.assertIn("(list them with --changes)", out)
        code, out, _ = self.run_cli("convert", str(src), "-o", str(self.tmp / "b.3mf"), "--changes")
        self.assertIn("  From the new printer's profiles: ", out)
        self.assertIn("  Start G-code: ", out)

    def test_chosen_plates_in_one_file(self):
        code, out, _ = self.run_cli("convert", str(self.three_plates()), "--plates", "1,3",
                                    "-o", str(self.tmp / "out.3mf"))
        self.assertEqual(code, 0)
        self.assertIn("Kept plates 1, 3 of 3 (now plates 1-2)", out)
        self.assertTrue((self.tmp / "out.3mf").exists())

    def test_split_gives_a_file_per_plate(self):
        src = self.three_plates()
        code, out, _ = self.run_cli("convert", str(src), "--split", "-o", str(self.tmp))
        self.assertEqual(code, 0)
        names = sorted(p.name for p in self.tmp.glob("three - *.3mf"))
        self.assertEqual(names, [f"three - T - plate {n}.3mf" for n in (1, 2, 3)])
        code, out, _ = self.run_cli("convert", str(src), "--split", "--plates", "2", "-o", str(self.tmp))
        self.assertEqual(code, 0)
        self.assertTrue((self.tmp / "three - T - plate 2 (2).3mf").exists())  # never replaced

    def test_merging_that_split_would_avoid_names_split(self):
        layout = LayoutTests()
        layout.tmp = self.tmp
        src = layout._plate_per_colour()   # six colours, a plate each, four toolheads
        code, out, _ = self.run_cli("convert", str(src), "-o", str(self.tmp / "out.3mf"))
        self.assertEqual(code, 0)
        self.assertIn("one file per plate to keep every colour", out)
        self.assertIn("--split", out)
        code, out, _ = self.run_cli("convert", str(src), "--split", "-o", str(self.tmp))
        self.assertEqual(code, 0)
        self.assertNotIn("one file per plate to keep", out)

    def test_keep_speeds(self):
        import json
        import zipfile
        src = write_project(self.tmp / "in.3mf", bambu_settings(outer_wall_speed="180"), [[(128, 128)]])
        for flags, speed in (([], "300"), (["--keep-speeds"], "180")):
            out = self.tmp / f"out{len(flags)}.3mf"
            code, _, err = self.run_cli("convert", str(src), *flags, "-o", str(out))
            self.assertEqual(code, 0, err)
            with zipfile.ZipFile(out) as z:
                s = json.loads(z.read("Metadata/project_settings.config"))
            self.assertEqual(s["outer_wall_speed"], speed)

    def test_prices_go_into_the_project(self):
        import json
        import zipfile
        src = self.three_plates()
        out = self.tmp / "priced.3mf"
        code, _, err = self.run_cli("convert", str(src), "--price", "Generic PLA @T=300", "-o", str(out))
        self.assertEqual(code, 0, err)
        with zipfile.ZipFile(out) as z:
            s = json.loads(z.read("Metadata/project_settings.config"))
        priced = [c for n, c in zip(s["filament_settings_id"], s["filament_cost"]) if n == "Generic PLA @T"]
        self.assertTrue(priced and all(c == "300" for c in priced))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["convert", str(src), "--price", "Generic PLA @T"])
        self.assertEqual(cli._parse_price("Odd=Name @T=R 1,5"), ("Odd=Name @T", 1.5))

    def test_plate_mistakes_are_explained(self):
        src = self.three_plates()
        code, _, err = self.run_cli("convert", str(src), "--plates", "4", "-o", str(self.tmp / "o.3mf"))
        self.assertEqual(code, 1)
        self.assertIn("3 plates; there is no plate 4", err)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["convert", str(src), "--plates", "two"])


if __name__ == "__main__":
    unittest.main()
