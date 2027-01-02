# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer's screen beside the camera: what the printer reports, read into one
status, and drawn read-only."""

import os
import sys
import tkinter as tk
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from plateshift import screen  # noqa: E402

try:
    tk.Tk().destroy()
    HAVE_TK = True
except Exception:  # no tk, or no display (e.g. headless linux ci)
    HAVE_TK = False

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
                platTemp=59.8, matlStationInfo=dict(IDLE["matlStationInfo"], currentSlot=1),
                estimatedRightWeight=18.4, estimatedLeftWeight=0.0, estimatedRightLen=6150,
                coolingFanSpeed=100, chamberFanSpeed=40, internalFanStatus="open", externalFanStatus="close",
                printSpeedAdjust=120, zAxisCompensation=0.05,
                printFileThumbUrl="http://192.168.1.9:8898/getThum")

# a 2 x 2 red PNG, as the printer's /getThum sends a job's picture
THUMB = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001049444154789c63f8cfc000"
    "440c100a001fee03fd8b5f14d40000000049454e44ae426082")

# an Adventurer 5M: one nozzle, no material station, temperatures in the older fields
ONE_NOZZLE = {"model": "Adventurer 5M", "status": "ready", "rightTemp": 31, "rightTargetTemp": 0,
              "platTemp": 25, "platTargetTemp": 0, "lightStatus": "close", "doorStatus": "open"}


# a K1 Max's status messages on port 9999, idle (as read from Robin's printer; names made up)
K1_IDLE = {
    "TotalLayer": 0, "auxiliaryFanPct": 0, "bedTemp0": "29.850000", "boxTemp": 28, "caseFanPct": 0,
    "curFeedratePct": 100, "err": {"errcode": 0, "key": 0, "value": ""}, "layer": 0, "lightSw": 1,
    "model": "K1 Max", "modelFanPct": 0, "nozzleTemp": "32.190000", "printFileName": "", "printJobTime": 0,
    "printLeftTime": 0, "printProgress": 0, "state": 0, "targetBedTemp0": 0, "targetBoxTemp": 0,
    "targetNozzleTemp": 0, "cfsConnect": 0,
}
K1_PRINTING = dict(K1_IDLE, state=1, printFileName="/usr/data/printer_data/gcodes/Robot - K1M.gcode",
                   printProgress=37, printLeftTime=2700, printJobTime=1500, layer=42, TotalLayer=120,
                   nozzleTemp="219.700000", targetNozzleTemp=220, bedTemp0="59.900000", targetBedTemp0=60,
                   modelFanPct=100, auxiliaryFanPct=60, caseFanPct=40, curFeedratePct=120)


class K1Tests(unittest.TestCase):
    def test_idle(self):
        s = screen.Status.from_k1(K1_IDLE, "192.168.1.8")
        self.assertEqual((s.model, s.state, s.busy, s.clearable), ("K1 Max", "Ready", False, False))
        self.assertEqual([(n.current, n.target) for n in s.nozzles], [(32, 0)])
        self.assertEqual(((s.bed.current, s.bed.target), (s.chamber.current, s.chamber.target)), ((30, 0), (28, 0)))
        self.assertEqual(s.slots, [])
        self.assertTrue(s.light)
        self.assertIsNone(s.door_open)

    def test_printing(self):
        s = screen.Status.from_k1(K1_PRINTING, "192.168.1.8")
        self.assertEqual((s.raw, s.state, s.busy), ("printing", "Printing", True))
        self.assertEqual(s.job, "Robot - K1M")
        self.assertEqual((s.percent, s.remaining, s.layer, s.layers), (37, 2700, 42, 120))
        self.assertTrue(s.finishing)
        self.assertEqual((s.part_fan, s.side_fan, s.chamber_fan, s.speed), (100, 60, 40, 120))
        self.assertEqual(s.thumb_url, "http://192.168.1.8/downloads/original/current_print_image.png")

    def test_other_states(self):
        for changes, raw, state in (({"state": 5}, "paused", "Paused"), ({"state": 4}, "cancel", "Cancelled"),
                                    ({"printProgress": 100, "state": 0}, "completed", "Finished"),
                                    ({"state": 7, "printProgress": 0}, "preparing", "Preparing"),
                                    ({"state": 7}, "stopping", "Stopping"),   # a K1 Max for 16 s after a cancel
                                    ({"state": 8}, "resuming", "Resuming")):   # a K1 Max heating up again after a pause
            s = screen.Status.from_k1(dict(K1_PRINTING, **changes), "h")
            self.assertEqual((s.raw, s.state), (raw, state), changes)
        resuming = screen.Status.from_k1(dict(K1_PRINTING, state=8), "h")
        self.assertEqual((resuming.busy, resuming.job, resuming.layer), (True, "Robot - K1M", 42))
        self.assertFalse(screen.Status.from_k1(dict(K1_PRINTING, state=4), "h").clearable)  # no OK to press here
        err = screen.Status.from_k1(dict(K1_PRINTING, err={"errcode": 2003, "key": 1, "value": "Nozzle heating failed"}), "h")
        self.assertEqual((err.error, err.error_text), ("Error 2003", "Nozzle heating failed"))
        self.assertTrue(err.needs_someone)

    @unittest.skipUnless(HAVE_TK, "needs Tk and a display")
    def test_drawn_like_the_flashforge_screen(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        panel = screen.Panel(root, on_action=lambda a: None)
        panel.show(screen.Status.from_k1(K1_PRINTING, "h"))
        c = panel.canvas
        texts = " ".join(c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text")
        for bit in ("K1 Max", "Printing", "Nozzle", "220 °C", "Bed", "Chamber", "37%", "Layer 42 / 120",
                    "Part fan 100%", "Side fan 60%", "Chamber fan 40%", "Speed 120%"):
            self.assertIn(bit, texts)
        self.assertTrue(panel.buttons["pause"].winfo_manager())

    @unittest.skipUnless(HAVE_TK, "needs Tk and a display")
    def test_no_buttons_for_the_job_while_it_stops(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        panel = screen.Panel(root, on_action=lambda name: None)
        for state, wanted in ((1, {"pause", "cancel"}), (5, {"resume", "cancel"}), (8, {"cancel"}), (7, set())):
            panel.show(screen.Status.from_k1(dict(K1_PRINTING, state=state), "h"))
            shown = {name for name, button in panel.buttons.items() if button.winfo_manager()}
            self.assertEqual(shown - {"light"}, wanted, state)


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

    def test_more_of_the_job(self):
        import datetime
        s = screen.Status.from_detail(PRINTING)
        self.assertEqual(s.grams_left, 18)
        self.assertEqual(s.speed, 120)
        self.assertEqual(s.z_offset, 0.05)
        self.assertEqual((s.part_fan, s.chamber_fan, s.internal_fan, s.external_fan), (100, 40, True, False))
        self.assertEqual(s.thumb_url, "http://192.168.1.9:8898/getThum")
        now = datetime.datetime(2026, 12, 12, 21, 30)
        self.assertEqual(screen.finish_time(1065, now), "21:47")
        self.assertEqual(screen.finish_time(5 * 3600, now), "tomorrow 02:30")
        self.assertEqual(screen.finish_time(None, now), "")
        # paused: the countdown is frozen, so no finish time
        self.assertEqual(screen.Status.from_detail(dict(PRINTING, status="paused")).finishing, False)
        self.assertTrue(s.finishing)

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


@unittest.skipUnless(HAVE_TK, "needs Tk and a display")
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

    def test_draws_the_rest_of_the_job(self):
        panel = screen.Panel(self.root)
        panel.show(screen.Status.from_detail(PRINTING))
        texts = " ".join(self.texts(panel))
        for bit in ("18 g left", "Done at", "Speed 120%", "Z +0.05 mm", "Part fan 100%", "Chamber fan 40%",
                    "Internal fan on", "External fan off"):
            self.assertIn(bit, texts)
        self.assertEqual([i for i in panel.canvas.find_all() if panel.canvas.type(i) == "image"], [])
        panel.set_thumbnail(THUMB)
        panel.show(screen.Status.from_detail(PRINTING))
        self.assertEqual(len([i for i in panel.canvas.find_all() if panel.canvas.type(i) == "image"]), 1)
        panel.set_thumbnail(b"not a picture")      # a bad one is left out, not an error
        panel.show(screen.Status.from_detail(PRINTING))
        # idle: no job, so no picture
        panel.show(screen.Status.from_detail(IDLE))
        self.assertEqual([i for i in panel.canvas.find_all() if panel.canvas.type(i) == "image"], [])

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

    def test_control_buttons_follow_the_state(self):
        done = []
        panel = screen.Panel(self.root, on_action=done.append)

        def shown():
            return {name for name, b in panel.buttons.items() if b.winfo_manager()}
        panel.show(screen.Status.from_detail(PRINTING))
        self.assertEqual(shown(), {"light", "pause", "cancel"})
        self.assertIn("off", str(panel.buttons["light"].cget("text")).lower())   # the light is on now
        panel.buttons["light"].invoke()
        panel.buttons["pause"].invoke()
        panel.show(screen.Status.from_detail(dict(PRINTING, status="paused", lightStatus="close")))
        self.assertEqual(shown(), {"light", "resume", "cancel"})
        panel.buttons["light"].invoke()
        panel.buttons["resume"].invoke()
        panel.buttons["cancel"].invoke()
        self.assertEqual(done, ["light_off", "pause", "light_on", "resume", "cancel"])
        panel.show(screen.Status.from_detail(dict(IDLE, status="ready")))
        self.assertEqual(shown(), {"light"})
        panel.offline("No reply")
        self.assertEqual(shown(), set())
        # nobody to do it: no buttons at all
        quiet = screen.Panel(self.root)
        quiet.show(screen.Status.from_detail(PRINTING))
        self.assertEqual({n for n, b in quiet.buttons.items() if b.winfo_manager()}, set())

    def test_text_fits_on_a_high_resolution_screen(self):
        # the screen's layout is in pixels, so its text must be too: at twice the usual
        # scaling (a Mac's Retina screen, Windows at 200%) it would otherwise overlap
        self.root.tk.call("tk", "scaling", 2.67)
        panel = screen.Panel(self.root)
        self.assertLessEqual(panel.big.metrics("linespace"), 22)
        self.assertLessEqual(panel.bold.metrics("linespace"), 17)
        self.assertLessEqual(panel.small.metrics("linespace"), 15)

    def test_drawn_bigger_on_a_scaled_screen(self):
        # windows at 150% draws plateshift at the real dpi rather than stretching it: the
        # screen grows with the text around it, laid out the same
        plain = screen.Panel(self.root)
        plain.show(screen.Status.from_detail(PRINTING))
        big = screen.Panel(self.root, scale=1.5)
        big.show(screen.Status.from_detail(PRINTING))
        self.assertEqual(int(big.canvas.cget("width")), 480)
        self.assertEqual((-big.big.cget("size"), -big.bold.cget("size"), -big.small.cget("size")), (24, 18, 16))
        self.assertAlmostEqual(int(big.canvas.cget("height")), int(plain.canvas.cget("height")) * 1.5, delta=2)
        self.assertEqual(self.texts(big), self.texts(plain))
        # the temperature tiles: half as wide again, in the same order
        tiles = [big.canvas.coords(i) for i in big.canvas.find_all() if big.canvas.type(i) == "rectangle"]
        plain_tiles = [plain.canvas.coords(i) for i in plain.canvas.find_all() if plain.canvas.type(i) == "rectangle"]
        for a, b in zip(plain_tiles, tiles, strict=True):
            self.assertEqual([round(v * 1.5) for v in a], [round(v) for v in b])
        big.offline("No reply from the printer")
        self.assertEqual(int(big.canvas.cget("width")), 480)

    def test_one_nozzle_panel(self):
        panel = screen.Panel(self.root)
        panel.show(screen.Status.from_detail(ONE_NOZZLE))
        texts = self.texts(panel)
        self.assertIn("Nozzle", texts)
        self.assertNotIn("T2", texts)


if __name__ == "__main__":
    unittest.main()
