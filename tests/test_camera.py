from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import camera  # noqa: E402
from plateshift.printers import BY_KEY  # noqa: E402


class CameraTests(unittest.TestCase):
    def test_which_printers_have_a_known_camera(self):
        self.assertEqual(camera.kind_for(BY_KEY["c5p"]), camera.MJPEG)
        self.assertEqual(camera.kind_for(BY_KEY["ad5x"]), camera.MJPEG)
        self.assertEqual(camera.kind_for(BY_KEY["k1max"]), camera.WEBRTC)
        self.assertEqual(camera.kind_for(BY_KEY["k1maxcfs"]), camera.WEBRTC)
        self.assertIsNone(camera.kind_for(BY_KEY["k2"]))
        self.assertIsNone(camera.kind_for(BY_KEY["g4"]))
        self.assertIsNone(camera.kind_for(BY_KEY["u1"]))

    def test_frame_rate_follows_the_decoder(self):
        # Windows' own decoder keeps up with 10 frames a second; Python's manages about 3
        self.assertEqual(camera.frame_rate(), 10.0 if sys.platform == "win32" else 3.0)
        saved = camera.jpeg.fast_available
        try:
            camera.jpeg.fast_available = lambda: False
            self.assertEqual(camera.frame_rate(), 3.0)
        finally:
            camera.jpeg.fast_available = saved

    def test_names_leave_out_notes(self):
        self.assertEqual(camera.name(BY_KEY["k1max"]), "Creality K1 Max")
        self.assertEqual(camera.name(BY_KEY["c5p"]), "Flashforge Creator 5 Pro")

    def test_addresses(self):
        self.assertEqual(camera.clean_host(" http://192.168.1.50:8898/x "), "192.168.1.50")
        self.assertEqual(camera.clean_host("printer.lan"), "printer.lan")
        for bad in ("", "1.2.3.4'><script>", "a b"):
            with self.assertRaises(camera.CameraError):
                camera.clean_host(bad)

    def config(self, html: str) -> dict:
        return json.loads(re.search(r"const CONFIG = (\{.*?\});", html).group(1))

    def test_a_big_picture_is_halved_to_fit_the_tab(self):
        # OpenCreator's camera sends 1280 x 720, a stock Creator 5's 640 x 480
        def frame(w, h):
            return b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x0b\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
        self.assertEqual(camera.fit_scale(frame(640, 480), 1), 1)
        self.assertEqual(camera.fit_scale(frame(1280, 720), 1), 2)
        self.assertEqual(camera.fit_scale(frame(1920, 1080), 1), 4)
        self.assertEqual(camera.fit_scale(frame(640, 480), 2), 2)     # never bigger than asked for
        self.assertEqual(camera.fit_scale(b"\xff\xd8junk", 1), 1)

    def test_mjpeg_page(self):
        html = camera.page(camera.MJPEG, "192.168.1.50", "Flashforge Creator 5 Pro")
        self.assertEqual(self.config(html), {"kind": "mjpeg", "host": "192.168.1.50", "me": "", "compact": False})
        self.assertIn("<title>Flashforge Creator 5 Pro camera</title>", html)
        self.assertIn(":8080/?action=stream", html)

    def test_webrtc_page_puts_this_computer_in_for_mdns_names(self):
        html = camera.page(camera.WEBRTC, "192.168.1.60", "Creality K1 Max", me="192.168.1.10")
        self.assertEqual(self.config(html)["me"], "192.168.1.10")
        self.assertIn(":8000/call/webrtc_local", html)
        # the regex reaches the page with single backslashes
        self.assertIn(r"/^(a=candidate:\S+ \d+ \S+ \d+ )\S+\.local( )/gm", html)
        self.assertIn("RSASSA-PKCS1-v1_5", html)

    def test_the_page_talks_to_nothing_but_the_printer(self):
        for kind in (camera.MJPEG, camera.WEBRTC):
            html = camera.page(kind, "10.0.0.5", "P", me="10.0.0.2")
            urls = re.findall(r"https?://[^`'\"\s]+", html)
            self.assertTrue(urls)
            self.assertTrue(all(u.startswith("http://${CONFIG.host}:") for u in urls), urls)

    def test_open_viewer_writes_the_page_and_opens_it(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        opened = []
        path = camera.open_viewer(BY_KEY["c5p"], "192.168.1.50", tmp, opener=opened.append)
        self.assertEqual(path, tmp / "plateshift-camera-c5p.html")
        self.assertEqual(opened, [path.resolve().as_uri()])
        with self.assertRaises(camera.CameraError):
            camera.open_viewer(BY_KEY["k2"], "192.168.1.50", tmp, opener=opened.append)

    def test_compact_page_for_the_small_window(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = camera.write_page(BY_KEY["k1max"], "192.168.1.60", tmp, compact=True)
        html = path.read_text(encoding="utf-8")
        self.assertIn("<title>Creality K1 Max camera · PlateShift</title>", html)
        self.assertTrue(self.config(html)["compact"])

    def test_app_window_is_a_browser_of_its_own(self):
        calls = []

        class Proc:
            def poll(self):
                return None

            def terminate(self):
                calls.append("terminate")

            def wait(self, timeout):
                return 0
        win = camera.AppWindow("edge.exe", Path("cam.html"), 10, 20, 320, 220,
                               popen=lambda args, **kw: calls.append(args) or Proc(), docking=True)
        win.start()
        args = calls[0]
        self.assertTrue(args[1].startswith("--app=file:"))
        self.assertIn(f"--user-data-dir={camera.profile_folder()}", args)
        self.assertIn("--window-position=10,20", args)
        self.assertIn("--disable-direct-composition", args)
        self.assertTrue(win.running)
        win.close()
        self.assertEqual(calls[-1], "terminate")
        self.assertFalse(win.running)

    def test_local_address_never_raises(self):
        self.assertIsInstance(camera.local_address("192.0.2.1"), str)


if __name__ == "__main__":
    unittest.main()
