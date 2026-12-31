from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plateshift.testslice import SliceResult, _seconds, _why  # noqa: E402


class WhyTests(unittest.TestCase):
    def test_skips_noise_for_the_real_reason(self):
        log = "\n".join([
            "Error: Potentially lost branch!, critical: 1",
            "Error: Not precalculated Placeable areas requested, radius 0, layer 0, critical: 0",
            "FF_CRASH_TRACE PlaceholderParser::process_macro end, ctx=0000, output_len=0, error_len=89",
            "gcode path conflicts found between WipeTower and Object_1",
            "plate 1: found slicing result conflict!",
            "Slic3r::CLI::run found error, exit",
        ])
        self.assertEqual(_why(log), "gcode path conflicts found between WipeTower and Object_1")

    def test_a_grumble_about_the_shape_does_not_hide_the_real_reason(self):
        # the slicer carries on after this one; the tower clash further down is what stopped it
        voronoi = "Detected finite Voronoi vertex with non finite vertex even after the rotation of input."
        log = "\n".join([
            f"[2026-12-26 13:54:24.113919] [0x0000629c] [error]   {voronoi}",
            "[2026-12-26 13:54:52.971309] [0x0000629c] [error]   gcode path conflicts found between WipeTower and Assembly",
            "[2026-12-26 13:54:52.971309] [0x0000629c] [error]   plate 1: found slicing result conflict!",
            "",
            "Slic3r::CLI::run found error, exit",
        ])
        self.assertEqual(_why(log), "gcode path conflicts found between WipeTower and Assembly")
        # with nothing else to go on it's still worth showing
        self.assertEqual(_why(f"[error]   {voronoi}\nSlic3r::CLI::run found error, exit"), voronoi)

    def test_orcas_reason_for_refusing_the_tower(self):
        log = "\n".join([
            "Slic3r::PresetBundle::find_preset_vendor Could not find vendor for preset 0.20mm Standard @FF C5 - PLA",
            "wipe tower footprint [203.845,198.228]-[263.769,259.414] leaves printable [0,0]-[256,256]",
            "found slicing or export error for partplate 1",
            "Prime tower is partially outside the printable area, and it cannot be printed.",
            "",
            "Slic3r::CLI::run found error, exit",
        ])
        self.assertEqual(_why(log), "Prime tower is partially outside the printable area, and it cannot be printed.")

    def test_joins_a_message_split_over_two_lines(self):
        log = "[2026-11-20 10:00:00] [0x1] [error] retraction_distances_when_cut: \n30 not in range [10, 18]"
        self.assertEqual(_why(log), "retraction_distances_when_cut: 30 not in range [10, 18]")

    def test_falls_back_to_the_last_line(self):
        self.assertEqual(_why("starting\nstopped"), "stopped")
        self.assertEqual(_why(""), "no output")


class StopTests(unittest.TestCase):
    """a test slice can take minutes: stopping ends it at once, slicer and all"""

    def test_stopping_ends_the_slicer_and_what_it_started(self):
        import shutil
        import tempfile
        import threading
        import time
        from plateshift import testslice
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        child_pid = tmp / "child.pid"
        # a slicer that starts a helper of its own, then takes forever
        script = (f"import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', "
                  f"'import time; time.sleep(60)']); open(r'{child_pid}', 'w').write(str(p.pid)); time.sleep(60)")

        class Slow:
            label = "Slow slicer"

            def command(self, *args):
                return [sys.executable, "-c", script]
        project = tmp / "x.3mf"
        project.write_bytes(b"")
        stop = threading.Event()
        threading.Timer(1.5, stop.set).start()
        start = time.monotonic()
        result = testslice.run(Slow(), project, timeout=60, stop=stop)
        self.assertLess(time.monotonic() - start, 10)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "stopped")
        # the helper went too: nothing left running
        pid = int(child_pid.read_text())
        time.sleep(0.5)
        self.assertFalse(testslice._running(pid), "the slicer's helper is still running")

    def test_not_stopped_runs_to_the_end(self):
        import threading
        from plateshift import testslice

        class Quick:
            def command(self, *args):
                return [sys.executable, "-c", "print('done')"]
        result = testslice.run(Quick(), Path(__file__), timeout=60, stop=threading.Event())
        self.assertFalse(result.ok)   # no g-code from that one, but it wasn't stopped
        self.assertNotEqual(result.error, "stopped")

    def test_a_crash_is_called_a_crash(self):
        from plateshift import testslice

        class Crashes:
            label = "OrcaSlicer"

            def command(self, *args):
                code = "0xC0000005" if sys.platform == "win32" else "None"
                return [sys.executable, "-c", f"import os; c = {code}\n"
                        "if c: import ctypes; ctypes.windll.kernel32.ExitProcess(c)\n"
                        "os.kill(os.getpid(), 11)"]
        result = testslice.run(Crashes(), Path(__file__), timeout=60)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "OrcaSlicer crashed while slicing it")


class ResultTests(unittest.TestCase):
    def test_time_and_weight(self):
        self.assertEqual(_seconds("1d 2h 3m 4s"), 93784)
        self.assertEqual(SliceResult(True, 1, 3 * 3600 + 5 * 60, 41.4).line(), "Test slice OK: 3 h 5 min, 41 g")
        self.assertEqual(SliceResult(True, 2, 600, 10).line(), "Test slice OK: 10 min, 10 g, 2 plates")
        self.assertEqual(SliceResult(False, error="nope").line(), "Test slice failed: nope")


if __name__ == "__main__":
    unittest.main()
