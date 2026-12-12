# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer's screen beside the camera: what the printer reports, read into one
status, and drawn read-only."""

import os
import sys
import tkinter as tk
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from plateshift import screen  # noqa: E402

# a Creator 5 Pro's /detail reply, idle after a cancelled print (identity fields made up)
IDLE = {
    "chamberTargetTemp": 0, "chamberTemp": 28, "doorStatus": "close", "estimatedTime": 1065,
    "leftFilamentType": "PLA;PLA;PLA;PLA", "lightStatus": "open",
    "matlStationInfo": {"currentLoadSlot": 0, "currentSlot": 0, "slotCnt": 4, "slotInfos": [
        {"hasFilament": True, "materialColor": "#FFFFFF", "materialName": "PLA", "slotId": 1},
        {"hasFilament": True, "materialColor": "#F82D29", "materialName": "PLA", "slotId": 2},
        {"hasFilament": True, "materialColor": "#21CC3D", "materialName": "PETG", "slotId": 3},
        {"hasFilament": True, "materialColor": "#1B1B1B", "materialName": "PLA", "slotId": 4}]},
    "model": "Creator 5 Pro", "name": "Workshop", "nozzleCnt": 4,
    "nozzleTargetTemps": [0, 0, 0, 0], "nozzleTemps": [28, 29, 29, 29.4],
    "platTargetTemp": 0, "platTemp": 28, "printDuration": 0, "printFileName": "Old job.gcode",
    "printLayer": 0, "printProgress": 0.0, "printSpeedAdjust": 100, "status": "cancel",
    "targetPrintLayer": 13,
}

PRINTING = dict(IDLE, status="printing", printFileName="C5P_logo-06_PLA - plate 1.gcode",
                printProgress=0.42, printLayer=6, targetPrintLayer=13, estimatedTime=1065, printDuration=450,
                nozzleTargetTemps=[220, 0, 0, 0], nozzleTemps=[219.6, 29, 29, 29], platTargetTemp=60,
                platTemp=59.8, matlStationInfo=dict(IDLE["matlStationInfo"], currentSlot=1))

# an Adventurer 5M: one nozzle, no material station, temperatures in the older fields
ONE_NOZZLE = {"model": "Adventurer 5M", "status": "ready", "rightTemp": 31, "rightTargetTemp": 0,
              "platTemp": 25, "platTargetTemp": 0, "lightStatus": "close", "doorStatus": "open"}


class StatusTests(unittest.TestCase):
    def test_idle_creator_5_pro(self):
        s = screen.Status.from_detail(IDLE)
        self.assertEqual(s.model, "Creator 5 Pro")
        self.assertFalse(s.busy)                     # a cancelled job isn't shown as a job
        self.assertEqual(s.state, "Cancelled")
        self.assertEqual([(n.current, n.target) for n in s.nozzles], [(28, 0), (29, 0), (29, 0), (29, 0)])
        self.assertEqual((s.bed.current, s.bed.target), (28, 0))
        self.assertEqual((s.chamber.current, s.chamber.target), (28, 0))
        self.assertEqual([(f.colour, f.material) for f in s.slots],
                         [("#FFFFFF", "PLA"), ("#F82D29", "PLA"), ("#21CC3D", "PETG"), ("#1B1B1B", "PLA")])
        self.assertTrue(s.light)
        self.assertFalse(s.door_open)

    def test_printing(self):
        s = screen.Status.from_detail(PRINTING)
        self.assertTrue(s.busy)
        self.assertEqual(s.state, "Printing")
        self.assertEqual(s.job, "C5P_logo-06_PLA - plate 1")   # without .gcode
        self.assertEqual(s.percent, 42)
        self.assertEqual((s.layer, s.layers), (6, 13))
        self.assertEqual(s.remaining, 1065)       # the printer's estimatedTime is already what's left
        self.assertEqual((s.nozzles[0].current, s.nozzles[0].target), (220, 220))   # rounded
        self.assertEqual(s.active_slot, 1)

    def test_time_and_temperature_text(self):
        self.assertEqual(screen.duration(615), "0h 10min")
        self.assertEqual(screen.duration(3 * 3600 + 59 * 60 + 50), "3h 59min")
        self.assertEqual(screen.duration(None), "")
        self.assertEqual(screen.degrees(219.6), "220 °C")

    def test_finished_or_cancelled_can_be_cleared(self):
        for raw, clearable in (("cancel", True), ("completed", True), ("printing", False), ("ready", False),
                               ("paused", False), ("error", False)):
            self.assertEqual(screen.Status.from_detail(dict(IDLE, status=raw)).clearable, clearable, raw)

    def test_errors_say_what_they_are(self):
        runout = screen.Status.from_detail(dict(PRINTING, status="pausing", errorCode="E0162"))
        self.assertEqual(runout.error, "E0162")
        self.assertIn("Filament runout", runout.error_text)
        self.assertFalse(runout.clearable)          # needs someone at the printer
        self.assertTrue(runout.needs_someone)
        # a problem with the file: fixed by slicing again, but the printer's message still has to be
        # closed on its screen (the clear command leaves errors alone: tried on a Creator 5 Pro)
        mismatch = screen.Status.from_detail(dict(IDLE, status="error", errorCode="E0169"))
        self.assertIn("model mismatch", mismatch.error_text.lower())
        self.assertFalse(mismatch.clearable)
        self.assertFalse(mismatch.needs_someone)
        # codes written without the E, or as numbers, are read the same way
        self.assertEqual(screen.Status.from_detail(dict(IDLE, status="error", errorCode=169)).error, "E0169")
        self.assertEqual(screen.Status.from_detail(dict(IDLE, status="error", errorCode="0169")).error, "E0169")
        # a code PlateShift doesn't know is still shown, and left for the printer
        odd = screen.Status.from_detail(dict(IDLE, status="error", errorCode="E0777"))
        self.assertEqual(odd.error, "E0777")
        self.assertFalse(odd.clearable)
        self.assertTrue(odd.needs_someone)
        self.assertEqual(screen.Status.from_detail(IDLE).error, "")

    def test_one_nozzle_printer(self):
        s = screen.Status.from_detail(ONE_NOZZLE)
        self.assertEqual([(n.current, n.target) for n in s.nozzles], [(31, 0)])
        self.assertIsNone(s.chamber)
        self.assertEqual(s.slots, [])
        self.assertTrue(s.door_open)
        self.assertEqual(s.state, "Ready")

    def test_odd_replies_dont_break_it(self):
        s = screen.Status.from_detail({"status": "weird_state", "nozzleTemps": ["x", None],
                                       "matlStationInfo": {"slotInfos": ["bad", {"hasFilament": False}]}})
        self.assertEqual(s.state, "Weird state")
        self.assertEqual(len(s.slots), 1)
        self.assertFalse(s.slots[0].loaded)


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)

    def texts(self, panel):
        c = panel.canvas
        return [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"]

    def test_draws_what_the_printer_says(self):
        panel = screen.Panel(self.root)
        panel.show(screen.Status.from_detail(PRINTING))
        texts = self.texts(panel)
        self.assertIn("Creator 5 Pro", texts)
        self.assertIn("Printing", texts)
        self.assertIn("T1", texts)
        self.assertIn("T4", texts)
        self.assertIn("220 °C", texts)
        self.assertIn("60 °C", texts)               # the bed's target
        self.assertIn("42%", texts)
        self.assertIn("Remaining: 0h 17min", texts)
        self.assertIn("Layer 6 / 13", texts)
        self.assertIn("PETG", texts)
        # each slot's colour is drawn
        fills = {panel.canvas.itemcget(i, "fill").upper() for i in panel.canvas.find_all()
                 if panel.canvas.type(i) == "oval"}
        self.assertTrue({"#F82D29", "#21CC3D", "#1B1B1B"} <= fills)

    def test_idle_has_no_job_and_updates_in_place(self):
        panel = screen.Panel(self.root)
        panel.show(screen.Status.from_detail(PRINTING))
        panel.show(screen.Status.from_detail(IDLE))
        texts = self.texts(panel)
        self.assertNotIn("42%", texts)
        self.assertTrue(any("Cancelled" in t for t in texts))
        panel.offline("No reply from the printer")
        self.assertIn("No reply from the printer", self.texts(panel))

    def test_clear_button_only_when_finished_or_cancelled(self):
        cleared = []
        panel = screen.Panel(self.root, on_clear=lambda: cleared.append(1))
        panel.show(screen.Status.from_detail(PRINTING))
        self.assertFalse(panel.clear_button.winfo_manager())
        panel.show(screen.Status.from_detail(IDLE))            # cancelled, waiting for OK on its screen
        self.assertTrue(panel.clear_button.winfo_manager())
        self.assertIn("Ready", str(panel.clear_button.cget("text")))
        panel.clear_button.invoke()
        self.assertEqual(cleared, [1])
        panel.offline("No reply")
        self.assertFalse(panel.clear_button.winfo_manager())
        # without anyone to do it, no button
        quiet = screen.Panel(self.root)
        quiet.show(screen.Status.from_detail(IDLE))
        self.assertFalse(quiet.clear_button.winfo_manager())

    def test_errors_are_shown(self):
        panel = screen.Panel(self.root, on_clear=lambda: None)
        panel.show(screen.Status.from_detail(dict(PRINTING, status="pausing", errorCode="E0162")))
        texts = " ".join(self.texts(panel))
        self.assertIn("E0162", texts)
        self.assertIn("Filament runout", texts)
        self.assertIn("at the printer", texts)
        self.assertFalse(panel.clear_button.winfo_manager())
        panel.show(screen.Status.from_detail(dict(IDLE, status="error", errorCode="E0169")))
        texts = " ".join(self.texts(panel))
        self.assertIn("E0169", texts)
        self.assertIn("Slice it again", texts)
        self.assertIn("OK on the printer", texts)
        self.assertFalse(panel.clear_button.winfo_manager())

    def test_one_nozzle_panel(self):
        panel = screen.Panel(self.root)
        panel.show(screen.Status.from_detail(ONE_NOZZLE))
        texts = self.texts(panel)
        self.assertIn("Nozzle", texts)
        self.assertNotIn("T2", texts)


if __name__ == "__main__":
    unittest.main()
