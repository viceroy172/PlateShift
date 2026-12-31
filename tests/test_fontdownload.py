from __future__ import annotations

import io
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import fontdownload  # noqa: E402

FILE = "https://fonts.gstatic.com/s/some/v1/{}.ttf"


class Web:
    """google, played: address -> bytes, or an http error number"""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def __call__(self, request, timeout):
        self.asked.append(request)
        for part, page in self.pages.items():
            if part in request.full_url:
                if isinstance(page, int):
                    raise urllib.error.HTTPError(request.full_url, page, "", {}, io.BytesIO())
                return io.BytesIO(page)
        raise AssertionError(request.full_url)


def sheet(*urls) -> bytes:
    return "".join(f"@font-face {{ src: url({u}) format('truetype'); }}" for u in urls).encode()


class FontDownloadTests(unittest.TestCase):
    def test_every_style_is_fetched_once(self):
        web = Web({"css2": sheet(FILE.format("a"), FILE.format("b"), FILE.format("a")), "/a.ttf": b"A", "/b.ttf": b"B"})
        self.assertEqual(fontdownload.fetch("Some Font", web), [b"A", b"B"])

    def test_only_the_fonts_name_is_sent(self):
        web = Web({"css2": sheet(FILE.format("a")), "/a.ttf": b"A"})
        fontdownload.fetch("Some & Font", web)
        self.assertIn("family=Some%20%26%20Font", web.asked[0].full_url)
        for request in web.asked:
            self.assertIsNone(request.data)
            self.assertEqual(set(request.headers), {"User-agent"})
            self.assertRegex(request.get_header("User-agent"), r"^PlateShift/[\d.]+$")

    def test_a_font_google_hasnt_got(self):
        self.assertEqual(fontdownload.fetch("Nothing", Web({"css2": 400})), [])

    def test_a_font_without_those_styles_is_asked_for_plainly(self):
        web = Web({"ital": 400, "css2": sheet(FILE.format("a")), "/a.ttf": b"A"})
        self.assertEqual(fontdownload.fetch("Plain", web), [b"A"])

    def test_files_only_come_from_googles_font_server(self):
        web = Web({"css2": sheet("https://example.com/a.ttf", "http://fonts.gstatic.com/a.ttf",
                                 "https://fonts.gstatic.com.example.com/a.ttf")})
        self.assertEqual(fontdownload.fetch("Some", web), [])

    def test_trouble_is_an_oserror(self):
        with self.assertRaises(OSError):
            fontdownload.fetch("Some", Web({"css2": 503}))
        big = Web({"css2": sheet(FILE.format("a")), "/a.ttf": b"x" * 50})
        with self.assertRaises(OSError):
            fontdownload.fetch("Some", big, most=49)


if __name__ == "__main__":
    unittest.main()
