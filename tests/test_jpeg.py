from __future__ import annotations

import base64
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import camera, jpeg  # noqa: E402

# 32 x 16: red on the left half, blue on the right (made with Windows' own JPEG encoder)
RED_BLUE = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMU"
    "FRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQU"
    "FBQUFBQUFBT/wAARCAAQACADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
    "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
    "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi"
    "4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAEC"
    "AxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm"
    "Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
    "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD50ooor8MP9UzwKiiiv9xj/HQ//9k=")


def near(pixel, colour, slack=12):
    return all(abs(a - b) <= slack for a, b in zip(pixel, colour))


class JpegTests(unittest.TestCase):
    def pixel(self, w, rgb, x, y):
        i = (y * w + x) * 3
        return tuple(rgb[i:i + 3])

    def test_half_size(self):
        w, h, rgb = jpeg.decode(RED_BLUE, 2)
        self.assertEqual((w, h, len(rgb)), (16, 8, 16 * 8 * 3))
        self.assertTrue(near(self.pixel(w, rgb, 2, 4), (255, 0, 0)))
        self.assertTrue(near(self.pixel(w, rgb, 13, 4), (0, 0, 255)))

    def test_full_size(self):
        w, h, rgb = jpeg.decode(RED_BLUE, 1)
        self.assertEqual((w, h, len(rgb)), (32, 16, 32 * 16 * 3))
        self.assertTrue(near(self.pixel(w, rgb, 4, 8), (255, 0, 0)))
        self.assertTrue(near(self.pixel(w, rgb, 27, 8), (0, 0, 255)))

    def test_a_camera_frame_at_full_size_is_quick_enough(self):
        import time
        from pathlib import Path
        frame = (Path(__file__).resolve().parents[1] / "tools" / "camera_frame.jpg").read_bytes()
        w, h, rgb = jpeg.decode(frame, 1)
        self.assertEqual((w, h), (640, 480))
        if sys.gettrace() is not None:
            # under coverage or a debugger every line is watched: it says nothing about speed
            self.skipTest("timed only when nothing is tracing the code")
        best = 1e9
        for _ in range(3):   # the best of three, so a busy moment on the machine doesn't count
            start = time.perf_counter()
            jpeg.decode(frame, 1)
            best = min(best, time.perf_counter() - start)
        self.assertLess(best, 1.0)   # a picture a second at the very least

    def test_decode_fast_gives_the_same_picture(self):
        for scale, size, left, right in ((1, (32, 16), (4, 8), (27, 8)), (2, (16, 8), (2, 4), (13, 4)),
                                         (4, (8, 4), (1, 2), (6, 2))):
            w, h, rgb = jpeg.decode_fast(RED_BLUE, scale)
            self.assertEqual((w, h, len(rgb)), (*size, size[0] * size[1] * 3))
            self.assertTrue(near(self.pixel(w, rgb, *left), (255, 0, 0)), scale)
            self.assertTrue(near(self.pixel(w, rgb, *right), (0, 0, 255)), scale)
        with self.assertRaises(jpeg.JpegError):
            jpeg.decode_fast(b"\x89PNG....", 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows' own decoder")
    def test_on_windows_a_camera_frame_decodes_without_holding_up_the_window(self):
        # the Python decoder holds the lock every Python thread shares for about a
        # third of a second a frame, and the window stutters; Windows' own takes ms
        import time
        frame = (Path(__file__).resolve().parents[1] / "tools" / "camera_frame.jpg").read_bytes()
        jpeg.decode_fast(frame, 1)
        start = time.perf_counter()
        w, h, rgb = jpeg.decode_fast(frame, 1)
        self.assertLess(time.perf_counter() - start, 0.05)
        w2, h2, slow = jpeg.decode(frame, 1)
        self.assertEqual((w, h), (w2, h2))
        diff = sum(abs(a - b) for a, b in zip(rgb[::97], slow[::97])) / len(rgb[::97])
        self.assertLess(diff, 4)   # the same picture, give or take rounding

    def test_quarter_size(self):
        w, h, rgb = jpeg.decode(RED_BLUE, 4)
        self.assertEqual((w, h), (8, 4))
        self.assertTrue(near(self.pixel(w, rgb, 1, 2), (255, 0, 0)))
        self.assertTrue(near(self.pixel(w, rgb, 6, 2), (0, 0, 255)))

    def test_ppm_for_tk(self):
        self.assertEqual(jpeg.ppm(2, 1, bytes(6)), b"P6 2 1 255\n" + bytes(6))

    def test_not_a_jpeg(self):
        for bad in (b"", b"\x89PNG....", RED_BLUE[:40]):
            with self.assertRaises(jpeg.JpegError):
                jpeg.decode(bad, 2)

    def test_lossless_and_arithmetic_are_refused(self):
        sof = RED_BLUE.index(b"\xff\xc0")
        for marker in (b"\xff\xc3", b"\xff\xc9"):
            with self.assertRaises(jpeg.JpegError):
                jpeg.decode(RED_BLUE[:sof] + marker + RED_BLUE[sof + 2:], 2)


DATA = Path(__file__).resolve().parent / "data" / "jpeg"


class ProgressiveTests(unittest.TestCase):
    """phones often save photos as progressive JPEGs: the picture comes in several passes,
    rough first. Each picture here was saved both ways with the same quality, so the
    numbers in it are the same and it must come out the same, pixel for pixel"""

    def same(self, progressive: str, baseline: str):
        want_data = (DATA / baseline).read_bytes()
        got_data = (DATA / progressive).read_bytes()
        for scale in (1, 2, 4):
            want = jpeg.decode(want_data, scale)
            got = jpeg.decode(got_data, scale)
            self.assertEqual(got[:2], want[:2], scale)
            self.assertEqual(got[2], want[2], scale)

    def test_colour(self):
        self.same("photo_progressive.jpg", "photo_baseline.jpg")

    def test_grey(self):
        self.same("grey_progressive.jpg", "grey_baseline.jpg")

    def test_with_restart_markers(self):
        self.same("photo_progressive_restarts.jpg", "photo_baseline.jpg")

    def test_size(self):
        w, h, rgb = jpeg.decode((DATA / "photo_progressive.jpg").read_bytes(), 1)
        self.assertEqual((w, h, len(rgb)), (45, 29, 45 * 29 * 3))


class FakeReply:
    def __init__(self, parts):
        self.status, self.parts = 200, list(parts)

    def read1(self, n):
        return self.parts.pop(0) if self.parts else b""


class FakeConnection:
    def __init__(self, reply):
        self.reply, self.asked = reply, None

    def request(self, method, path):
        self.asked = (method, path)

    def getresponse(self):
        return self.reply

    def close(self):
        pass


class StreamTests(unittest.TestCase):
    def test_frames_from_a_multipart_stream(self):
        part = b"--boundarydonotcross\r\nContent-Type: image/jpeg\r\n\r\n" + RED_BLUE + b"\r\n"
        # one frame split over two reads, then a whole one
        conn = FakeConnection(FakeReply([part[:300], part[300:], part]))
        frames, ended = [], threading.Event()
        reason = []
        stream = camera.MjpegStream("192.168.1.50", frames.append, lambda r: reason.append(r) or ended.set(),
                                    max_fps=0, connect=lambda: conn)
        stream.start()
        self.assertTrue(ended.wait(5))
        self.assertEqual(conn.asked, ("GET", "/?action=stream"))
        self.assertEqual(len(frames), 2)
        self.assertTrue(frames[0].startswith(b"P6 16 8 255\n"))
        self.assertEqual(reason, ["the camera stopped sending"])

    def test_a_refused_stream_ends_with_the_reason(self):
        reply = FakeReply([])
        reply.status = 503
        reason = []
        done = threading.Event()
        camera.MjpegStream("192.168.1.50", lambda p: None, lambda r: reason.append(r) or done.set(),
                           connect=lambda: FakeConnection(reply)).start()
        self.assertTrue(done.wait(5))
        self.assertEqual(reason, ["the camera answered HTTP 503"])


if __name__ == "__main__":
    unittest.main()
