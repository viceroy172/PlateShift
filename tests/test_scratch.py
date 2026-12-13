from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import scratch  # noqa: E402


class ScratchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def folder(self, name: str, age_days: float, files=("plate_1.gcode",)) -> Path:
        path = self.tmp / name
        path.mkdir()
        for f in files:
            (path / f).write_text("G28\n")
        old = time.time() - age_days * 86400
        for p in [*path.iterdir(), path]:
            os.utime(p, (old, old))
        return path

    def test_a_session_folder_for_this_run(self):
        session = scratch.new_session(self.tmp)
        self.assertTrue(session.is_dir())
        self.assertEqual(session.parent, self.tmp)
        self.assertTrue(session.name.startswith("plateshift-session-"))
        part = scratch.make(session, "gcode")
        self.assertTrue(part.is_dir())
        self.assertEqual(part.parent, session)
        scratch.remove(session)
        self.assertFalse(session.exists())
        scratch.remove(session)   # twice is fine

    def test_leftovers_from_earlier_runs_are_swept(self):
        # what earlier versions left: a folder per test slice and per send, never removed
        gone = [self.folder("plateshift-gcode-abc", 3), self.folder("plateshift-send-def", 2),
                self.folder("plateshift-gcode-empty", 5, files=()), self.folder("plateshift-session-old", 1.5)]
        # another PlateShift may be open: its folders are recent
        kept = [self.folder("plateshift-session-now", 0.01), self.folder("plateshift-gcode-today", 0.2),
                self.folder("something-else", 30)]
        page = self.tmp / "plateshift-camera-c5p.html"   # the camera page, rewritten each time
        page.write_text("<html>")
        os.utime(page, (time.time() - 9 * 86400,) * 2)
        self.assertEqual(scratch.sweep(self.tmp), len(gone))
        for p in gone:
            self.assertFalse(p.exists(), p.name)
        for p in [*kept, page]:
            self.assertTrue(p.exists(), p.name)

    def test_sweep_never_raises(self):
        self.assertEqual(scratch.sweep(self.tmp / "not there"), 0)


if __name__ == "__main__":
    unittest.main()
