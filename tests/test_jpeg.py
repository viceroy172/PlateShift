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
        start = time.perf_counter()
        w, h, rgb = jpeg.decode(frame, 1)
        self.assertEqual((w, h), (640, 480))
        self.assertLess(time.perf_counter() - start, 1.0)   # a picture a second at the very least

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

    def test_progressive_is_refused(self):
        sof = RED_BLUE.index(b"\xff\xc0")
        with self.assertRaises(jpeg.JpegError):
            jpeg.decode(RED_BLUE[:sof] + b"\xff\xc2" + RED_BLUE[sof + 2:], 2)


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
