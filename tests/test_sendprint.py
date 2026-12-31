from __future__ import annotations

import base64
import json
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import sendprint  # noqa: E402


class FakePrinter:
    """answers http requests (and a websocket) on a local port, recording them"""

    def __init__(self, reply_for, chunked: bool = False):
        self.reply_for = reply_for
        self.chunked = chunked     # answer in pieces, as some printer firmware does
        self.requests: list[tuple[str, dict, bytes]] = []
        self.ws_messages: list[str] = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            head, _, body = data.partition(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in lines[1:])}
            if headers.get("upgrade", "").lower() == "websocket":
                conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
                frame = conn.recv(65536)
                n = frame[1] & 0x7F
                offset = 2 if n < 126 else 4
                mask, payload = frame[offset:offset + 4], frame[offset + 4:]
                self.ws_messages.append(bytes(b ^ mask[i % 4] for i, b in enumerate(payload)).decode())
                return
            length = int(headers.get("content-length", 0))
            while len(body) < length:
                body += conn.recv(65536)
            method, path, _ = lines[0].split(" ", 2)
            self.requests.append((f"{method} {path}", headers, body))
            reply = json.dumps(self.reply_for(method, path, headers)).encode()
            if self.chunked:
                pieces = b"".join(f"{len(reply[i:i + 7]):x}\r\n".encode() + reply[i:i + 7] + b"\r\n"
                                  for i in range(0, len(reply), 7))
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n" + pieces + b"0\r\n\r\n")
                return
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(reply)).encode() + b"\r\n\r\n" + reply)

    def close(self):
        self.server.close()


class SendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.gcode = self.tmp / "Robot - C5P.gcode"
        self.gcode.write_text("G28\n; filament_colour = #FF0000;#00FF00\n; filament_type = PLA;PETG\n")

    def test_flashforge_upload_with_slots(self):
        def reply(method, path, headers):
            if path == "/detail":
                return {"code": 0, "detail": {"matlStationInfo": {"slotInfos": [
                    {"slotId": 1, "hasFilament": True, "materialName": "PLA", "materialColor": "#FF0000"},
                    {"slotId": 2, "hasFilament": True, "materialName": "PLA", "materialColor": "#FFFFFF"}]}}}
            return {"code": 0, "message": "Success"}
        printer = FakePrinter(reply)
        self.addCleanup(printer.close)
        sendprint.FLASHFORGE_PORT, saved = printer.port, sendprint.FLASHFORGE_PORT
        self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
        conn = sendprint.Connection("flashforge", "http://127.0.0.1/", "SN123", "abcd1234")
        colours, materials = sendprint.gcode_filaments(self.gcode)
        self.assertEqual((colours, materials), (["#FF0000", "#00FF00"], ["PLA", "PETG"]))
        sent = sendprint.send(conn, self.gcode, start=False, tool_colours=colours, tool_materials=materials)
        self.assertFalse(sent.started)
        # slot 2 has white PLA; the print wants green PETG there: both said
        self.assertEqual(sent.notes, ["slot 2 has PLA, the print wants PETG",
                                      "slot 2 holds #FFFFFF, the print wants #00FF00 there"])
        detail, upload = printer.requests
        self.assertEqual(detail[0], "POST /detail")
        self.assertEqual(json.loads(detail[2]), {"serialNumber": "SN123", "checkCode": "abcd1234"})
        self.assertEqual(upload[0], "POST /uploadGcode")
        headers = upload[1]
        self.assertEqual((headers["serialnumber"], headers["checkcode"], headers["printnow"]),
                         ("SN123", "abcd1234", "false"))
        self.assertEqual(headers["gcodetoolcnt"], "2")
        mappings = json.loads(base64.b64decode(headers["materialmappings"]))
        self.assertEqual(mappings[0], {"toolId": 0, "slotId": 1, "materialName": "PLA",
                                       "toolMaterialColor": "#FF0000", "slotMaterialColor": "#FF0000"})
        self.assertIn(b'filename="Robot - C5P.gcode"', upload[2])
        self.assertIn(b"G28", upload[2])

    def test_uploads_stream_the_file(self):
        # a big file goes out in pieces, never read into memory whole
        from unittest import mock
        big = self.tmp / "Big - C5P.gcode"
        content = b"".join(f"G1 X{i % 200} Y{i % 150} E0.05 ; line {i}\n".encode() for i in range(120_000))
        big.write_bytes(content)
        printer = FakePrinter(lambda m, p, h: {"code": 0, "message": "Success"})
        self.addCleanup(printer.close)
        sendprint.FLASHFORGE_PORT, saved = printer.port, sendprint.FLASHFORGE_PORT
        self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
        conn = sendprint.Connection("flashforge", "127.0.0.1", "SN", "code")
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read whole")):
            sendprint.flashforge_upload(conn, big, start=False)
        (_, headers, body), = printer.requests
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertEqual(headers["filesize"], str(len(content)))
        self.assertIn(b"\r\n\r\n" + content + b"\r\n--", body)
        boundary = headers["content-type"].split("boundary=")[1].encode()
        self.assertTrue(body.endswith(b"--" + boundary + b"--\r\n"))

    def test_a_reply_in_pieces_is_read(self):
        printer = FakePrinter(lambda m, p, h: {"code": 0, "detail": {"status": "ready", "name": "x" * 40}},
                              chunked=True)
        self.addCleanup(printer.close)
        sendprint.FLASHFORGE_PORT, saved = printer.port, sendprint.FLASHFORGE_PORT
        self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
        detail = sendprint.flashforge_detail(sendprint.Connection("flashforge", "127.0.0.1", "SN", "code"))
        self.assertEqual(detail["status"], "ready")
        self.assertEqual(detail["name"], "x" * 40)

    LOADED = {"code": 0, "detail": {"matlStationInfo": {"slotInfos": [
        {"slotId": 1, "hasFilament": True, "materialName": "PLA", "materialColor": "#FFFFFF"},
        {"slotId": 2, "hasFilament": True, "materialName": "PLA", "materialColor": "#F82D29"},
        {"slotId": 3, "hasFilament": True, "materialName": "PLA", "materialColor": "#FFF245"},
        {"slotId": 4, "hasFilament": True, "materialName": "PLA", "materialColor": "#2E54DD"}]}}}
    CMYW = ["#FFFFFF", "#F4EE2A", "#EC008C", "#0086D6"]    # white, yellow, magenta, cyan

    def loaded_printer(self):
        printer = FakePrinter(lambda m, p, h: self.LOADED if p == "/detail" else {"code": 0, "message": "Success"})
        self.addCleanup(printer.close)
        sendprint.FLASHFORGE_PORT, saved = printer.port, sendprint.FLASHFORGE_PORT
        self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
        return printer, sendprint.Connection("flashforge", "127.0.0.1", "SN", "code")

    def test_each_colour_goes_to_the_closest_loaded_filament(self):
        # white, red, yellow, blue loaded; the file wants white, yellow, magenta, cyan:
        # yellow must go to toolhead 3 (yellow), not 2 (red), as it did by number
        slots = sendprint.flashforge_slots(self.LOADED["detail"])
        self.assertEqual(sendprint.suggest_slots(self.CMYW, slots), {0: 1, 1: 3, 2: 2, 3: 4})
        # by number when they all match
        same = [s.colour for s in slots]
        self.assertEqual(sendprint.suggest_slots(same, slots), {0: 1, 1: 2, 2: 3, 3: 4})
        # filaments the print never uses get no toolhead
        self.assertEqual(sendprint.suggest_slots(self.CMYW, slots, used=[True, True, False, False]), {0: 1, 1: 3})
        # an empty toolhead is left out
        empty = [sendprint.Slot(1, "PLA", "#FFFFFF", True), sendprint.Slot(2, "PLA", "#FFF245", False),
                 sendprint.Slot(3, "PLA", "#FFF245", True)]
        self.assertEqual(sendprint.suggest_slots(["#FFFFFF", "#FFFF00"], empty), {0: 1, 1: 3})

    def test_sending_maps_by_colour(self):
        printer, conn = self.loaded_printer()
        gcode = self.tmp / "chart.gcode"
        gcode.write_text("G28\nT0\nT1\nT2\nT3\n")
        sendprint.send(conn, gcode, False, self.CMYW, ["PLA"] * 4)
        upload = printer.requests[-1]
        mappings = json.loads(base64.b64decode(upload[1]["materialmappings"]))
        self.assertEqual([(m["toolId"], m["slotId"]) for m in mappings], [(0, 1), (1, 3), (2, 2), (3, 4)])

    def test_a_mapping_chosen_by_hand_is_kept_and_a_poor_match_said(self):
        printer, conn = self.loaded_printer()
        gcode = self.tmp / "chart.gcode"
        gcode.write_text("G28\nT0\nT1\nT2\nT3\n")
        sent = sendprint.send(conn, gcode, False, self.CMYW, ["PLA"] * 4, mapping={0: 1, 1: 2, 2: 3, 3: 4})
        mappings = json.loads(base64.b64decode(printer.requests[-1][1]["materialmappings"]))
        self.assertEqual([(m["toolId"], m["slotId"]) for m in mappings], [(0, 1), (1, 2), (2, 3), (3, 4)])
        self.assertTrue(any("slot 2" in n and "#F4EE2A" in n for n in sent.notes), sent.notes)
        self.assertTrue(sendprint.poor_match("#F4EE2A", "#F82D29"))      # yellow wanted, red loaded
        self.assertFalse(sendprint.poor_match("#F4EE2A", "#FFF245"))     # two yellows

    def test_a_printer_still_showing_the_last_print_is_said_plainly(self):
        # it refuses uploads until OK is pressed: "couldn't reach the printer" sent people looking
        # at the wrong thing
        for raw, word in (("cancel", "cancelled"), ("completed", "finished")):
            printer = FakePrinter(lambda m, p, h, raw=raw: {"code": 0, "detail": {"status": raw}}
                                  if p == "/detail" else {"code": 0, "message": "Success"})
            self.addCleanup(printer.close)
            sendprint.FLASHFORGE_PORT, saved = printer.port, sendprint.FLASHFORGE_PORT
            self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
            conn = sendprint.Connection("flashforge", "127.0.0.1", "SN", "code")
            with self.assertRaises(sendprint.SendError) as e:
                sendprint.send(conn, self.gcode, start=False, tool_colours=["#FF0000"])
            self.assertIn(word, str(e.exception))
            self.assertIn("Clear and set to Ready", str(e.exception))
            self.assertEqual([r[0] for r in printer.requests], ["POST /detail"])   # nothing uploaded

    def test_flashforge_refusal_is_explained(self):
        printer = FakePrinter(lambda m, p, h: {"code": 1, "message": "Parameters is error"})
        self.addCleanup(printer.close)
        sendprint.FLASHFORGE_PORT, saved = printer.port, sendprint.FLASHFORGE_PORT
        self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
        conn = sendprint.Connection("flashforge", "127.0.0.1", "SN", "bad")
        with self.assertRaisesRegex(sendprint.SendError, "Check the serial number and check code"):
            sendprint.send(conn, self.gcode, start=True, tool_colours=["#FF0000"])
        with self.assertRaisesRegex(sendprint.SendError, "serial number and check code"):
            sendprint.send(sendprint.Connection("flashforge", "127.0.0.1"), self.gcode, start=False)

    def test_creality_upload_and_start(self):
        printer = FakePrinter(lambda m, p, h: {"model": "K1 Max"} if p == "/info" else {"code": 200})
        self.addCleanup(printer.close)
        real = sendprint._request

        def to_fake(host, port, *args, **kw):
            return real(host, printer.port, *args, **kw)
        sendprint._request = to_fake
        self.addCleanup(setattr, sendprint, "_request", real)
        sendprint.CREALITY_WS_PORT, saved = printer.port, sendprint.CREALITY_WS_PORT
        self.addCleanup(setattr, sendprint, "CREALITY_WS_PORT", saved)
        sent = sendprint.send(sendprint.Connection("creality", "127.0.0.1"), self.gcode, start=True)
        self.assertTrue(sent.started)
        self.assertEqual(sent.file, "Robot_-_C5P.gcode")
        paths = [r[0] for r in printer.requests]
        self.assertEqual(paths, ["GET /info", "POST /upload/Robot_-_C5P.gcode"])
        self.assertEqual(json.loads(printer.ws_messages[0]), {
            "method": "set", "params": {"opGcodeFile": "printprt:/usr/data/printer_data/gcodes/Robot_-_C5P.gcode"}})

    def test_flashforge_clear_sets_the_printer_ready(self):
        sent = []
        real = sendprint._request

        def fake(host, port, method, path, headers, body, timeout):
            sent.append((host, port, method, path, json.loads(body)))
            return 200, b'{"code":0,"message":"Success"}'
        sendprint._request = fake
        self.addCleanup(setattr, sendprint, "_request", real)
        sendprint.flashforge_clear(sendprint.Connection("flashforge", "192.168.1.9", "SN1", "c0de"))
        self.assertEqual(sent, [("192.168.1.9", sendprint.FLASHFORGE_PORT, "POST", "/control", {
            "serialNumber": "SN1", "checkCode": "c0de",
            "payload": {"cmd": "stateCtrl_cmd", "args": {"action": "setClearPlatform"}}})])
        # a refusal is said plainly
        sendprint._request = lambda *a: (200, b'{"code":1,"message":"Not allowed"}')
        with self.assertRaisesRegex(sendprint.SendError, "Not allowed"):
            sendprint.flashforge_clear(sendprint.Connection("flashforge", "192.168.1.9", "SN1", "c0de"))

    def test_flashforge_light_and_job_control(self):
        sent = []
        real = sendprint._request

        def fake(host, port, method, path, headers, body, timeout):
            sent.append(json.loads(body)["payload"])
            return 200, b'{"code":0,"message":"Success"}'
        sendprint._request = fake
        self.addCleanup(setattr, sendprint, "_request", real)
        conn = sendprint.Connection("flashforge", "192.168.1.9", "SN1", "c0de")
        sendprint.flashforge_light(conn, True)
        sendprint.flashforge_light(conn, False)
        for action in ("pause", "resume", "cancel"):
            sendprint.flashforge_job(conn, action)
        self.assertEqual(sent, [
            {"cmd": "lightControl_cmd", "args": {"status": "open"}},
            {"cmd": "lightControl_cmd", "args": {"status": "close"}},
            {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "pause"}},
            {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "continue"}},
            {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "cancel"}}])
        with self.assertRaises(ValueError):
            sendprint.flashforge_job(conn, "explode")

    def test_flashforge_thumbnail(self):
        asked = []
        real = sendprint._request

        def fake(host, port, method, path, headers, body, timeout):
            asked.append((host, port, method, path))
            return 200, b"\x89PNG\r\n\x1a\nrest"
        sendprint._request = fake
        self.addCleanup(setattr, sendprint, "_request", real)
        self.assertTrue(sendprint.flashforge_thumbnail("http://192.168.1.9:8898/getThum").startswith(b"\x89PNG"))
        self.assertEqual(asked, [("192.168.1.9", 8898, "GET", "/getThum")])
        # not a picture, or not from the printer's own address: nothing
        sendprint._request = lambda *a: (200, b"<html>")
        self.assertIsNone(sendprint.flashforge_thumbnail("http://192.168.1.9:8898/getThum"))
        self.assertIsNone(sendprint.flashforge_thumbnail("ftp://elsewhere/x"))

    def test_websocket_frames(self):
        def frame(text, opcode=1):
            data = text.encode()
            n = len(data)
            head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + n.to_bytes(2, "big"))
            return head + data
        big = '{"x": "' + "y" * 300 + '"}'
        buf = frame('{"a": 1}') + frame("ok") + frame(big) + frame('{"b"')[:4]
        texts, rest = sendprint._frames(buf)
        self.assertEqual(texts, ['{"a": 1}', "ok", big])
        self.assertEqual(rest, frame('{"b"')[:4])      # a frame not all here yet waits

    def test_creality_status_and_commands(self):
        sent = []

        class FakeSocket:
            def __init__(self, host, port):
                self.host = host

            def send(self, text):
                sent.append(json.loads(text))

            def messages(self, seconds):
                return ['{"nozzleTemp": "210.5", "state": 1}', "ok", '{"ModeCode": "heart_beat"}',
                        "not json", '{"bedTemp0": "60.0", "state": 1}', "[1, 2]"]

            def close(self):
                pass
        real = sendprint._WebSocket
        sendprint._WebSocket = FakeSocket
        self.addCleanup(setattr, sendprint, "_WebSocket", real)
        conn = sendprint.Connection("creality", "192.168.1.8")
        status = sendprint.creality_status(conn)
        self.assertEqual(status, {"nozzleTemp": "210.5", "state": 1, "bedTemp0": "60.0"})
        self.assertEqual(sent, [{"method": "get", "params": {"ReqPrinterPara": 1}}])
        sent.clear()
        sendprint.creality_set(conn, lightSw=0)
        sendprint.creality_set(conn, pause=1)
        self.assertEqual(sent, [{"method": "set", "params": {"lightSw": 0}},
                                {"method": "set", "params": {"pause": 1}}])

    def test_unreachable_printer(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]   # nothing listens here once closed
        sendprint.FLASHFORGE_PORT, saved = port, sendprint.FLASHFORGE_PORT
        self.addCleanup(setattr, sendprint, "FLASHFORGE_PORT", saved)
        with self.assertRaisesRegex(sendprint.SendError, "Couldn't reach the printer"):
            sendprint.flashforge_detail(sendprint.Connection("flashforge", "127.0.0.1", "a", "b"))

    def test_flash_studio_printers(self):
        folder = self.tmp / "Orca-Flashforge"
        folder.mkdir()
        (folder / "Orca-Flashforge.conf").write_text(json.dumps({
            "header": "Flash Studio 1.7.23",
            "local_machines": {"SN1": {"dev_ip": "", "dev_name": "Creator 5 Pro"},
                               "SN2": {"dev_ip": "10.0.0.9", "dev_name": "AD5X"}},
            "user_access_code": {"SN1": "abcd1234", "SN2": "wxyz9876"}}, indent=1)
            + "\n# MD5 checksum 7BAFF0761D45DA218836AE5186734A76\n")
        printers = sendprint.flash_studio_printers([self.tmp])
        self.assertEqual(len(printers), 2)
        c5p = sendprint.flash_studio_match("Flashforge Creator 5 Pro", printers)
        self.assertEqual((c5p["serial"], c5p["check_code"], c5p["host"]), ("SN1", "abcd1234", ""))
        self.assertEqual(sendprint.flash_studio_match("Flashforge AD5X", printers)["host"], "10.0.0.9")
        self.assertIsNone(sendprint.flash_studio_match("Flashforge Adventurer 5M", printers))
        self.assertEqual(sendprint.flash_studio_printers([self.tmp / "none"]), [])

    def test_used_filaments_at_either_end(self):
        flash = self.tmp / "flash.gcode"      # flash studio: the summary comes first
        flash.write_text("; filament used [g] = 4.00, 0.00, 1.50\n" + "G1 X1\n" * 50000)
        self.assertEqual(sendprint.gcode_used(flash), [True, False, True])
        orca = self.tmp / "orca.gcode"        # orca: at the end
        orca.write_text("G1 X1\n" * 50000 + "; filament used [g] = 0.00, 2.00\n")
        self.assertEqual(sendprint.gcode_used(orca), [False, True])
        self.assertEqual(sendprint.gcode_used(self.tmp / "missing.gcode"), [])

    def test_names_and_brands(self):
        self.assertEqual(sendprint.safe_name("a<b>:c?.gcode"), "a_b__c_.gcode")
        self.assertEqual(sendprint.kind_for("Flashforge"), "flashforge")
        self.assertEqual(sendprint.kind_for("Creality"), "creality")
        self.assertIsNone(sendprint.kind_for("Prusa"))


class OfferedTests(unittest.TestCase):
    def test_not_for_printers_nothing_can_slice_for(self):
        from plateshift.printers import BY_KEY
        cant = {k for k, t in BY_KEY.items() if t.vendor == "Creality" and not sendprint.offered(t)}
        self.assertEqual(cant, {"k1c2025cfs", "k1max2025cfs", "sparkxi8"})
        self.assertTrue(sendprint.offered(BY_KEY["c5p"]))
        self.assertFalse(sendprint.offered(BY_KEY["g4"]))    # not tried yet
        self.assertFalse(sendprint.offered(BY_KEY["u1"]))


if __name__ == "__main__":
    unittest.main()
