# SPDX-License-Identifier: AGPL-3.0-or-later
"""Converting files the same way from the window and the command line: where the copies
go, the load sheet, the test slice with its g-code and cost, one bad file in a batch,
and stopping part way. Each front end only says what happened in its own words."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_convert  # noqa: E402  (as a module: its tests aren't run again from here)
from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import pipeline, testslice  # noqa: E402
from plateshift.convert import ConvertOptions, convert  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402
from plateshift.testslice import SliceResult  # noqa: E402


def settings_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("Metadata/project_settings.config"))


class Heard(pipeline.Events):
    """what a front end is told, in order"""

    def __init__(self):
        self.said = []

    def converting(self, source, number, total):
        self.said.append(("converting", source.name, number, total))

    def converted(self, result):
        self.said.append(("converted", result.name))

    def slicing(self, result, slicer):
        self.said.append(("slicing", result.name))

    def sliced(self, result):
        self.said.append(("sliced", result.name, result.slice.ok))

    def failed(self, result):
        self.said.append(("failed", result.source.name, result.error))

    def step(self):
        self.said.append(("step",))


class OptionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        self.src = write_project(self.tmp / "in.3mf", bambu_settings(), [[(128, 128)]])

    def test_options_or_keywords_make_the_same_file(self):
        a = convert(self.src, self.tmp / "a.3mf", TARGET, self.lib,
                    ConvertOptions(merge=[1, 1, 2, 3], keep_speeds=True))
        b = convert(self.src, self.tmp / "b.3mf", TARGET, self.lib, merge=[1, 1, 2, 3], keep_speeds=True)
        self.assertEqual(settings_of(a.output), settings_of(b.output))
        self.assertEqual(a.slots, b.slots)
        self.assertEqual(len(a.slots), 3)   # four colours on three toolheads

    def test_a_mistyped_option_is_an_error(self):
        with self.assertRaises(TypeError):
            convert(self.src, self.tmp / "a.3mf", TARGET, self.lib, mrege=[1, 1, 2, 3])

    def test_warnings_say_what_would_help(self):
        layout = test_convert.LayoutTests()
        layout.tmp = self.tmp
        src = layout._plate_per_colour()   # six colours, a plate each, four toolheads
        report = convert(src, self.tmp / "out.3mf", TARGET, self.lib)
        split = [w for w in report.warnings if w.code == pipeline.SPLIT]
        self.assertEqual(len(split), 1)
        self.assertIn("one file per plate to keep every colour", split[0])   # still words to show
        self.assertTrue(all(isinstance(w, str) for w in report.warnings))
        # the others have a code too, saying nothing in particular
        self.assertTrue([w for w in report.warnings if w.code == ""] or len(report.warnings) == 1)
        report.warnings.append("added as plain text")
        self.assertEqual(report.warnings[-1].code, "")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        self.heard = Heard()

    def job(self, **kw) -> pipeline.Job:
        return pipeline.Job(TARGET, self.lib, **kw)

    def cube(self, name="in.3mf", plates=1) -> Path:
        step = 256 * 1.2
        return write_project(self.tmp / name, bambu_settings(), [[(128 + step * p, 128)] for p in range(plates)])

    def fake_slicer(self, ok=True, then=None):
        """stands in for testslice.run; keeps a plate_1.gcode where asked, like the real one"""
        calls = []

        def run(slicer, project, timeout=900, keep=None, stop=None):
            calls.append(Path(project))
            if then:
                then()
            if not ok:
                return SliceResult(False, error="gcode path conflicts found")
            kept = []
            if keep is not None:
                Path(keep).mkdir(parents=True, exist_ok=True)
                kept.append(Path(keep) / "plate_1.gcode")
                kept[0].write_text("G28\n")
            return SliceResult(True, 1, 600, 50.0, gcode=kept, grams_each=[30.0, 20.0])
        patch = mock.patch.object(pipeline.testslice, "run", run)
        patch.start()
        self.addCleanup(patch.stop)
        return calls

    def test_one_file(self):
        src = self.cube()
        [r] = pipeline.run([src], self.job(), self.heard)
        self.assertTrue(r.ok and r.converted)
        self.assertEqual((r.source, r.output, r.name, r.target), (src, self.tmp / "in - T.3mf", "in - T.3mf", TARGET))
        self.assertTrue(r.output.exists())
        self.assertIsNone(r.slice)
        self.assertEqual(self.heard.said, [("converting", "in.3mf", 1, 1), ("converted", "in - T.3mf"), ("step",)])
        self.assertEqual(r.changes, r.report.changes)

    def test_copies_are_never_replaced_unless_asked(self):
        src = self.cube()
        first = pipeline.run([src], self.job(), self.heard)[0].output
        second = pipeline.run([src], self.job(), self.heard)[0].output
        self.assertEqual(second.name, "in - T (2).3mf")
        again = pipeline.run([src], self.job(overwrite=True), self.heard)[0].output
        self.assertEqual(again, first)
        # or to a place of your choosing
        chosen = self.tmp / "mine.3mf"
        self.assertEqual(pipeline.run([src], self.job(outputs={src: chosen}), self.heard)[0].output, chosen)
        folder = self.tmp / "out"
        self.assertEqual(pipeline.run([src], self.job(folder=folder), self.heard)[0].output, folder / "in - T.3mf")

    def test_a_file_per_plate(self):
        src = self.cube("three.3mf", plates=3)
        results = pipeline.run([src], self.job(split=True), self.heard)
        self.assertEqual([r.name for r in results], [f"three - T - plate {n}.3mf" for n in (1, 2, 3)])
        self.assertTrue(all(r.ok for r in results))
        [only] = pipeline.run([src], self.job(split=True, options=ConvertOptions(plates=[2])), self.heard)
        self.assertEqual(only.name, "three - T - plate 2 (2).3mf")

    def test_one_bad_file_doesnt_stop_the_rest(self):
        bad = self.tmp / "bad.3mf"
        bad.write_bytes(b"not a zip")
        good = self.cube("good.3mf")
        results = pipeline.run([bad, good], self.job(), self.heard)
        self.assertEqual([r.converted for r in results], [False, True])
        self.assertIn("not a readable 3MF file", results[0].error)
        self.assertEqual(results[0].name, "bad.3mf")
        self.assertIn(("failed", "bad.3mf", results[0].error), self.heard.said)
        # something unexpected is said plainly too, and asks to be reported
        with mock.patch.object(pipeline, "convert", side_effect=RuntimeError("boom")):
            [odd] = pipeline.run([good], self.job(), self.heard)
        self.assertEqual(odd.error, "unexpected problem (RuntimeError: boom). Please report this with the file.")

    def test_load_sheet_when_asked(self):
        src = self.cube()
        [r] = pipeline.run([src], self.job(load_sheet=True), self.heard)
        self.assertEqual(r.sheet, self.tmp / "in - T - load sheet.txt")
        self.assertTrue(r.sheet.exists())
        [plain] = pipeline.run([src], self.job(), self.heard)
        self.assertIsNone(plain.sheet)

    def test_test_slice_with_g_code_kept_and_cost(self):
        calls = self.fake_slicer()
        src = self.cube()
        kept = self.tmp / "kept"
        options = ConvertOptions(prices={name: 300.0 for name in ("Testvendor PLA Basic @T", "Generic PLA @T",
                                                                    "Generic PETG @T")})
        [r] = pipeline.run([src], self.job(tester=object(), keep=lambda: kept, options=options, load_sheet=True),
                           self.heard)
        self.assertEqual(calls, [r.output])
        self.assertTrue(r.slice.ok and r.ok)
        self.assertEqual(r.gcode, [kept / "plate_1.gcode"])
        self.assertEqual(r.sliced, testslice.stamp(r.output))   # what was sliced: sending checks it later
        total, missing = r.cost
        self.assertGreater(total, 0)
        sheet = r.sheet.read_text(encoding="utf-8")   # written again with what each one used
        self.assertIn("Toolhead 1: 30.0 g", sheet)
        self.assertIn("Total: 50.0 g", sheet)
        self.assertEqual([s[0] for s in self.heard.said], ["converting", "converted", "step", "slicing", "sliced", "step"])

    def test_a_failed_test_slice(self):
        self.fake_slicer(ok=False)
        [r] = pipeline.run([self.cube()], self.job(tester=object()), self.heard)
        self.assertTrue(r.converted)
        self.assertFalse(r.ok)
        self.assertTrue(r.slice_failed)
        self.assertIsNone(r.cost)

    def test_stopping_part_way(self):
        stop = threading.Event()
        self.fake_slicer(then=stop.set)   # stopped while the first file is test sliced
        a, b = self.cube("a.3mf"), self.cube("b.3mf")
        results = pipeline.run([a, b], self.job(tester=object()), self.heard, stop)
        self.assertEqual([(r.source.name, r.converted, r.stopped) for r in results],
                         [("a.3mf", True, False), ("b.3mf", False, True)])
        self.assertFalse((self.tmp / "b - T.3mf").exists())

    def test_explain(self):
        from plateshift.convert import ConversionError
        self.assertEqual(pipeline.explain(ConversionError("x.3mf looks damaged")), "x.3mf looks damaged")
        self.assertEqual(pipeline.explain(OSError(13, "Access is denied")), "[Errno 13] Access is denied")


if __name__ == "__main__":
    unittest.main()
