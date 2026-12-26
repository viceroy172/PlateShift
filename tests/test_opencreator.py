# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Creator 5 on the OpenCreator firmware: Moonraker on port 7125 in place of
Flashforge's own service on 8898."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_sendprint import FakePrinter  # noqa: E402

from plateshift import opencreator, screen, sendprint  # noqa: E402

COLOURS = ["#FFFFFF", "#00BCD4", "#9E9E9E", "#212121"]


def idle() -> dict:
    """what a Creator 5 Pro on OpenCreator reports, standing by"""
    status = {
        "webhooks": {"state": "ready", "state_message": "Printer is ready"},
        "print_stats": {"filename": "", "print_duration": 0.0, "state": "standby", "message": "",
                        "info": {"total_layer": None, "current_layer": None}},
        "virtual_sdcard": {"progress": 0.0, "is_active": False, "file_size": 0},
        "idle_timeout": {"state": "Ready"},
        "gcode_move": {"speed_factor": 1.0, "homing_origin": [0.0, 0.0, 0.0, 0.0]},
        "heater_bed": {"temperature": 23.69, "target": 0.0},
        "heater_generic chamber_heater": {"temperature": 24.06, "target": 0.0},
        "led chamber_led": {"color_data": [[0.0, 0.0, 0.0, 1.0]]},
        "fan_generic fanM106": {"speed": 0.0}, "fan_generic chamber_fan": {"speed": 0.0},
        "gcode_button frontDoor": {"state": "PRESSED"}, "gcode_button topDoor": {"state": "PRESSED"},
        "AFC": {"error_state": False, "bypass_state": False},
    }
    for i in range(4):
        status["extruder" + (str(i) if i else "")] = {"temperature": 24.5 + i, "target": 0.0}
        status[f"AFC_lane extruder{i}"] = {"map": [f"T{i}"], "load": True, "prep": True, "tool_loaded": i == 3,
                                           "material": "PLA", "color": COLOURS[i]}
    return status


class FakeOpenCreator(FakePrinter):
    """Moonraker with OpenCreator's own parts, remembering its colour mapping"""

    def __init__(self, status=None, takes_maps=True):
        self.status = status or idle()
        self.takes_maps = takes_maps
        self.scripts = []
        super().__init__(self.answer)

    def answer(self, method, path, headers):
        path = unquote(path)
        if path == "/server/info":
            return {"result": {"klippy_state": "ready", "components": ["file_manager", "opencreator_cancel"]}}
        if path.startswith("/printer/objects/query"):
            if self.status["webhooks"]["state"] == "startup":
                return {"error": {"code": 503, "message": "Klippy Host not connected"}}
            return {"result": {"status": self.status}}
        if path == "/printer/info":
            return {"result": {"state": self.status["webhooks"]["state"],
                               "state_message": self.status["webhooks"]["state_message"]}}
        if path.startswith("/server/files/metadata"):
            return {"result": {"estimated_time": 1000, "layer_count": 15, "filament_weight_total": 20.0,
                               "thumbnails": [{"width": 32, "relative_path": ".thumbs/a b-32x32.png"},
                                              {"width": 140, "relative_path": ".thumbs/a b-140x110.png"}]}}
        if path == "/printer/gcode/script":
            script = json.loads(self.body_of(path))["script"]
            self.scripts.append(script)
            if script.startswith("SET_MAP") and self.takes_maps:
                for line in script.splitlines():
                    parts = dict(p.split("=") for p in line.split()[1:])
                    lanes = {k[9:]: v for k, v in self.status.items() if k.startswith("AFC_lane ")}
                    new = lanes[parts["LANE"]]
                    old = next(v for v in lanes.values() if parts["MAP"] in v["map"])
                    if old is not new:   # AFC swaps the two
                        old["map"], new["map"] = new["map"], [parts["MAP"]]
        return {"result": "ok"}

    def body_of(self, path):
        return self.requests[-1][2]

    def paths(self):
        return [unquote(r[0]) for r in self.requests]


class OpenCreatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.conn = sendprint.Connection("flashforge", "127.0.0.1")   # no serial number or check code
        sendprint.forget_firmware()
        self.addCleanup(sendprint.forget_firmware)

    def printer(self, **options):
        fake = FakeOpenCreator(**options)
        self.addCleanup(fake.close)
        patch = mock.patch.object(opencreator, "PORT", fake.port)
        patch.start()
        self.addCleanup(patch.stop)
        return fake

    def gcode(self, colours="#212121;#FFFFFF", used="1.0, 2.0", extra=""):
        path = self.tmp / "Robot - C5P.gcode"
        path.write_text(f"T0\nT1\n; filament_colour = {colours}\n; filament_type = PLA;PLA\n{extra}"
                        f"; filament used [g] = {used}\n")
        return path

    def send(self, gcode, start, **options):
        colours, materials = sendprint.gcode_filaments(gcode)
        return sendprint.send(self.conn, gcode, start, colours, materials, **options)

    # --- telling the firmware apart

    def test_the_firmware_is_recognised_and_remembered(self):
        fake = self.printer()
        self.assertTrue(sendprint.on_opencreator(self.conn))
        self.assertTrue(sendprint.on_opencreator(self.conn))
        self.assertEqual(fake.paths(), ["GET /server/info"])

    def test_another_moonraker_isnt_taken_for_opencreator(self):
        fake = FakePrinter(lambda m, p, h: {"result": {"components": ["file_manager"]}})
        self.addCleanup(fake.close)
        with mock.patch.object(opencreator, "PORT", fake.port):
            self.assertFalse(sendprint.on_opencreator(self.conn))

    def test_stock_firmware_still_uses_its_own_service(self):
        stock = FakePrinter(lambda m, p, h: {"code": 0, "detail": {"status": "ready"}})
        self.addCleanup(stock.close)
        conn = sendprint.Connection("flashforge", "127.0.0.1", "SN", "code")
        with mock.patch.object(sendprint, "FLASHFORGE_PORT", stock.port), \
                mock.patch.object(opencreator, "answers", return_value=False):
            self.assertEqual(sendprint.flashforge_detail(conn), {"status": "ready"})
            self.assertEqual(stock.requests[0][0], "POST /detail")

    def test_a_printer_that_was_off_is_asked_again(self):
        # off when first asked, so taken for stock; it must not stay that way
        conn = sendprint.Connection("flashforge", "127.0.0.1", "SN", "code")
        with mock.patch.object(opencreator, "answers", return_value=False), \
                mock.patch.object(sendprint, "_request", side_effect=sendprint.SendError("off")):
            with self.assertRaises(sendprint.SendError):
                sendprint.flashforge_detail(conn)
        self.printer()
        self.assertEqual(sendprint.flashforge_detail(conn)["status"], "ready")

    def test_stock_without_its_codes_says_so(self):
        with mock.patch.object(opencreator, "answers", return_value=False):
            with self.assertRaises(sendprint.NeedsCodes):
                sendprint.flashforge_detail(self.conn)

    # --- the printer's screen

    def test_idle_status(self):
        self.printer()
        s = screen.Status.from_detail(sendprint.flashforge_detail(self.conn))
        self.assertEqual((s.model, s.state, s.busy), ("Creator 5 Pro", "Ready", False))
        self.assertEqual([n.current for n in s.nozzles], [24, 26, 26, 28])
        self.assertEqual((s.bed.current, s.chamber.current), (24, 24))
        self.assertEqual([f.colour for f in s.slots], COLOURS)
        self.assertEqual(s.active_slot, 4)
        self.assertTrue(s.light)
        self.assertFalse(s.door_open)

    def test_printing_status(self):
        status = idle()
        status["print_stats"].update(state="printing", filename="sub/a b.gcode", print_duration=400.0)
        status["print_stats"]["info"] = {"total_layer": 15, "current_layer": 6}
        status["virtual_sdcard"].update(progress=0.25, file_size=9)
        status["gcode_move"].update(speed_factor=1.2, homing_origin=[0, 0, 0.05, 0])
        status["fan_generic fanM106"]["speed"] = 0.5
        status["gcode_button topDoor"]["state"] = "RELEASED"
        fake = self.printer(status=status)
        detail = sendprint.flashforge_detail(self.conn)
        s = screen.Status.from_detail(detail)
        self.assertEqual((s.raw, s.job, s.percent, s.remaining), ("printing", "a b", 25, 600))
        self.assertEqual((s.layer, s.layers, s.grams_left), (6, 15, 15))
        self.assertEqual((s.speed, s.z_offset, s.part_fan, s.door_open), (120, 0.05, 50, True))
        # the biggest picture, in the file's own folder, in a form flashforge_thumbnail takes
        self.assertEqual(s.thumb_url, f"http://127.0.0.1:{fake.port}/server/files/gcodes/sub/.thumbs/"
                                      "a%20b-140x110.png")
        sendprint.flashforge_detail(self.conn)      # the file's details are asked for once
        self.assertEqual(sum("metadata" in p for p in fake.paths()), 1)

    def test_a_print_past_its_estimate_goes_by_its_rate(self):
        status = idle()
        status["print_stats"].update(state="printing", filename="a.gcode", print_duration=1200.0)
        status["virtual_sdcard"]["progress"] = 0.75
        self.printer(status=status)
        self.assertEqual(sendprint.flashforge_detail(self.conn)["estimatedTime"], 400)

    def test_other_states(self):
        for state, raw in (("paused", "paused"), ("complete", "completed"), ("cancelled", "cancelled")):
            status = idle()
            status["print_stats"].update(state=state, filename="a.gcode")
            self.assertEqual(opencreator.detail_from(status, "h", {})["status"], raw)

    def test_errors_carry_the_printers_words(self):
        status = idle()
        status["print_stats"].update(state="error", message="Extruder not heating")
        s = screen.Status.from_detail(opencreator.detail_from(status, "h", {}))
        self.assertEqual((s.state, s.error_text), ("Error", "Extruder not heating"))
        self.assertTrue(s.needs_someone)

    def test_firmware_stopped(self):
        for state in ("shutdown", "startup"):   # answering with its status, and refusing to
            status = idle()
            status["webhooks"].update(state=state, state_message="Lost communication\nwith MCU")
            self.printer(status=status)
            sendprint.forget_firmware()
            s = screen.Status.from_detail(sendprint.flashforge_detail(self.conn))
            self.assertEqual((s.state, s.error_text), ("Error", "Lost communication with MCU"), state)

    def test_buttons(self):
        fake = self.printer()
        sendprint.flashforge_light(self.conn, True)
        sendprint.flashforge_light(self.conn, False)
        sendprint.flashforge_clear(self.conn)
        for action in ("pause", "resume", "cancel"):
            sendprint.flashforge_job(self.conn, action)
        self.assertEqual(fake.scripts, ["SET_LED LED=chamber_led WHITE=1", "SET_LED LED=chamber_led WHITE=0",
                                        "SDCARD_RESET_FILE"])
        self.assertEqual(fake.paths()[-3:], ["POST /printer/print/pause", "POST /printer/print/resume",
                                             "POST /printer/print/cancel"])

    # --- sending

    def test_send_and_start_maps_first(self):
        fake = self.printer()
        sent = self.send(self.gcode(), True)
        self.assertTrue(sent.started)
        self.assertEqual(sent.notes, [])
        body = next(r[2] for r in fake.requests if r[0] == "POST /server/files/upload")
        self.assertIn(b'name="file"; filename="Robot - C5P.gcode"', body)
        self.assertNotIn(b'name="print"', body)     # never started by the upload, before the mapping
        # black (filament 1) is in toolhead 4, white (filament 2) in toolhead 1
        self.assertEqual(fake.scripts, ["SET_MAP LANE=extruder3 MAP=T0\nSET_MAP LANE=extruder0 MAP=T1"])
        self.assertEqual(fake.status["AFC_lane extruder3"]["map"], ["T0"])
        self.assertEqual(fake.status["AFC_lane extruder0"]["map"], ["T1"])
        paths = fake.paths()
        start = "POST /printer/print/start?filename=Robot - C5P.gcode"
        self.assertLess(paths.index("POST /server/files/upload"), paths.index("POST /printer/gcode/script"))
        self.assertEqual(paths[-1], start)

    def test_a_filament_on_another_tool_is_followed(self):
        # orca can print filament 1 with tool 3: the mapping is by the tool in the g-code
        fake = self.printer()
        self.send(self.gcode(extra="; filament_nozzle_map = 2,1\n"), True)
        self.assertEqual(fake.scripts, ["SET_MAP LANE=extruder3 MAP=T2\nSET_MAP LANE=extruder0 MAP=T1"])

    def test_not_started_if_the_mapping_doesnt_take(self):
        fake = self.printer(takes_maps=False)
        with self.assertRaisesRegex(sendprint.SendError, "wasn't started"):
            self.send(self.gcode(), True)
        self.assertFalse([p for p in fake.paths() if "/print/start" in p])

    def test_two_filaments_cant_share_a_toolhead(self):
        fake = self.printer()
        with self.assertRaisesRegex(sendprint.SendError, "toolhead 1"):
            self.send(self.gcode(), True, mapping={0: 1, 1: 1})
        self.assertFalse([p for p in fake.paths() if p.startswith("POST")])   # nothing sent

    def test_nothing_is_sent_to_start_on_a_busy_printer(self):
        for change in ({"print_stats": {"state": "printing"}}, {"idle_timeout": {"state": "Printing"}},
                       {"AFC": {"error_state": True}}):
            status = idle()
            for key, value in change.items():
                status[key].update(value)
            fake = self.printer(status=status)
            sendprint.forget_firmware()
            with self.assertRaises(sendprint.SendError):
                self.send(self.gcode(), True)
            self.assertFalse([p for p in fake.paths() if p.startswith("POST")], change)

    def test_sent_during_a_print_leaves_its_mapping_alone(self):
        status = idle()
        status["print_stats"].update(state="printing", filename="other.gcode")
        fake = self.printer(status=status)
        sent = self.send(self.gcode(), False, mapping={0: 4, 1: 1})
        self.assertEqual(fake.scripts, [])
        self.assertIn("POST /server/files/upload", fake.paths())
        self.assertTrue(any("mapping" in n for n in sent.notes))

    def test_only_sent_with_a_mapping_chosen(self):
        fake = self.printer()
        sent = self.send(self.gcode(), False, mapping={0: 4, 1: 1})
        self.assertEqual(len(fake.scripts), 1)
        self.assertFalse(sent.started)
        self.assertTrue(any("keeps" in n for n in sent.notes))   # it stays for whatever prints next
        self.assertFalse([p for p in fake.paths() if "/print/start" in p])

    def test_sending_every_file_leaves_the_mapping_to_the_printer(self):
        fake = self.printer()
        sent = self.send(self.gcode(), False)
        self.assertEqual(fake.scripts, [])
        self.assertTrue(any("mapping" in n for n in sent.notes))

    def test_a_finished_print_doesnt_stop_the_next(self):
        status = idle()
        status["print_stats"].update(state="complete", filename="old.gcode")
        self.printer(status=status)
        self.assertTrue(self.send(self.gcode(), True).started)

    def test_a_refusal_is_in_the_printers_words(self):
        fake = FakePrinter(lambda m, p, h: {"error": {"code": 403, "message": "File is loaded"}})
        self.addCleanup(fake.close)
        with mock.patch.object(opencreator, "PORT", fake.port):
            with self.assertRaisesRegex(sendprint.SendError, "File is loaded"):
                opencreator.upload("127.0.0.1", self.gcode())

    def test_names_klipper_would_misread(self):
        self.assertEqual(opencreator.file_name("a;b#c'd e.gcode"), "a_b_c_d e.gcode")


if __name__ == "__main__":
    unittest.main()
