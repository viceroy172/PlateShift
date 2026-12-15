# SPDX-License-Identifier: AGPL-3.0-or-later
"""One PlateShift window: starting it again (Open with on a 3MF, or the exe twice) hands
the files to the window that's open and brings it forward, instead of a second window
that also watches Downloads and saves the same settings."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import instance  # noqa: E402


class InstanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.first = instance.Instance(self.tmp)
        self.addCleanup(self.first.release)

    def test_only_the_first_holds_it(self):
        self.assertTrue(self.first.claim())
        second = instance.Instance(self.tmp)
        self.addCleanup(second.release)
        self.assertFalse(second.claim())
        # once the first window closes, the next start is the first again
        self.first.release()
        third = instance.Instance(self.tmp)
        self.addCleanup(third.release)
        self.assertTrue(third.claim())

    def test_files_are_handed_to_the_first(self):
        self.assertTrue(self.first.claim())
        self.assertEqual(self.first.take(), [])
        second = instance.Instance(self.tmp)
        self.addCleanup(second.release)
        self.assertFalse(second.claim())
        model = self.tmp / "Dragon.3mf"
        self.assertTrue(second.hand_over([model]))
        self.assertTrue(instance.Instance(self.tmp).hand_over([]))   # started again with no file: come forward
        self.assertEqual(self.first.take(), [[model], []])
        self.assertEqual(self.first.take(), [])                       # each only once

    def test_half_written_requests_wait(self):
        self.assertTrue(self.first.claim())
        (self.first.folder / "request-1.json.part").write_text('{"files": ["a.3', encoding="utf-8")
        (self.first.folder / "request-2.json").write_text("not json", encoding="utf-8")
        self.assertEqual(self.first.take(), [])   # still being written, or damaged: not files
        self.assertEqual([p.name for p in self.first.folder.iterdir()], ["request-1.json.part"])

    def test_requests_say_only_which_files(self):
        self.assertTrue(self.first.claim())
        second = instance.Instance(self.tmp)
        self.addCleanup(second.release)
        second.hand_over([self.tmp / "a.3mf"])
        sent = [json.loads(p.read_text(encoding="utf-8")) for p in self.first.folder.glob("request-*.json")]
        self.assertEqual(sent, [{"files": [str(self.tmp / "a.3mf")]}])

    def test_windows_lets_the_first_come_to_the_front(self):
        # windows only lets the program you just started take the foreground; it passes that on
        self.assertTrue(self.first.claim())
        allowed = []
        with mock.patch.object(instance, "_allow_foreground", lambda: allowed.append(1)):
            instance.Instance(self.tmp).hand_over([])
        self.assertEqual(allowed, [1])

    def test_a_request_nobody_collects_is_taken_back(self):
        # the open window was closing: the second start opens its own window instead, and
        # the request mustn't be acted on later by some other window
        self.assertTrue(self.first.claim())
        second = instance.Instance(self.tmp)
        request = second.hand_over([self.tmp / "a.3mf"])
        self.assertFalse(second.delivered(request, wait=0.2))
        self.assertEqual(self.first.take(), [])
        request = second.hand_over([self.tmp / "b.3mf"])
        self.assertEqual(self.first.take(), [[self.tmp / "b.3mf"]])
        self.assertTrue(second.delivered(request, wait=0.2))

    def test_leftovers_from_a_crash_are_dropped(self):
        old = instance.Instance(self.tmp).hand_over([self.tmp / "old.3mf"])   # nobody was there
        self.assertTrue(old.exists())
        self.assertTrue(self.first.claim())
        self.assertEqual(self.first.take(), [])


class MainTests(unittest.TestCase):
    """starting the window when one is open already"""

    def setUp(self):
        import plateshift.gui as gui
        self.gui = gui
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.first = instance.Instance(self.tmp)
        self.addCleanup(self.first.release)
        self.assertTrue(self.first.claim())
        self.windows = []

    def start(self, files):
        def window():
            self.windows.append(1)
            raise RuntimeError("no window in a test")
        from test_gui import swap_gui
        restore = [swap_gui("_settings_file", lambda: self.tmp / "settings.json"),
                   swap_gui("make_dpi_aware", lambda: None)]
        try:
            with mock.patch.object(self.gui.tk, "Tk", window):
                return self.gui.main(files)
        finally:
            for undo in restore:
                undo()

    def test_a_second_start_hands_over_and_opens_no_window(self):
        import threading
        taken = []

        def open_window():   # the first window, looking every so often
            for _ in range(100):
                taken.extend(self.first.take())
                if taken:
                    return
                threading.Event().wait(0.05)
        looker = threading.Thread(target=open_window)
        looker.start()
        self.assertEqual(self.start([str(self.tmp / "Robot.3mf"), "notes.txt"]), 0)
        looker.join()
        self.assertEqual(self.windows, [])
        self.assertEqual(taken, [[self.tmp / "Robot.3mf"]])

    def test_opens_its_own_window_when_the_open_one_doesnt_answer(self):
        with mock.patch.object(instance, "HANDOVER_WAIT", 0.2):
            with self.assertRaises(RuntimeError):
                self.start([str(self.tmp / "Robot.3mf")])
        self.assertEqual(self.windows, [1])
        self.assertEqual(self.first.take(), [])


if __name__ == "__main__":
    unittest.main()
