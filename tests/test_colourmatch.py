from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import colordb, colourmatch, thumbnails  # noqa: E402
from plateshift.colour import delta_e76, lab_to_srgb, srgb_to_lab  # noqa: E402

DB = colordb.load(colordb.DATA / "PLA" / "BambuLab" / "CMYW_008_5L.json")

RED, GREEN, BLUE, YELLOW = (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)
CLEAR = (0, 0, 0, 0)


def png(path: Path, rows: list[list[tuple]]) -> Path:
    data = b"".join(bytes(p) for row in rows for p in row)
    path.write_bytes(thumbnails.encode(len(rows[0]), len(rows), data))
    return path


def quadrants() -> list[list[tuple]]:
    """4 x 4: red, green over blue, yellow; the bottom right corner see-through"""
    rows = [[RED, RED, GREEN, GREEN], [RED, RED, GREEN, GREEN],
            [BLUE, BLUE, YELLOW, YELLOW], [BLUE, BLUE, YELLOW, CLEAR]]
    return rows


class ImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_reads_a_png_with_holes(self):
        pic = colourmatch.load(png(self.tmp / "q.png", quadrants()))
        self.assertEqual((pic.width, pic.height), (4, 4))
        self.assertEqual(pic.pixels[0], (255, 0, 0))
        self.assertEqual(pic.pixels[3], (0, 255, 0))
        self.assertEqual(pic.pixels[12], (0, 0, 255))
        self.assertIsNone(pic.pixels[15])        # see-through: no pixel there

    def test_shrinks_to_the_size_asked(self):
        pic = colourmatch.load(png(self.tmp / "q.png", quadrants()), width=2)
        self.assertEqual((pic.width, pic.height), (2, 2))
        self.assertEqual(pic.pixels[:3], [(255, 0, 0), (0, 255, 0), (0, 0, 255)])

    def test_resize_picks_the_nearest_pixel(self):
        pic = colourmatch.Picture(2, 1, [(1, 1, 1), (2, 2, 2)])
        big = colourmatch.resize(pic, 4, 2)
        self.assertEqual(big.pixels, [(1, 1, 1), (1, 1, 1), (2, 2, 2), (2, 2, 2)] * 2)

    def test_pixels_for_a_width_in_mm(self):
        self.assertEqual(colourmatch.size_for(400, 200, 60, 0.42), (143, 71))
        self.assertEqual(colourmatch.size_for(400, 200, 10, 1.0), (10, 5))
        with self.assertRaises(ValueError):
            colourmatch.size_for(400, 200, 0.1, 1.0)    # too small for one pixel

    def test_a_gif_is_read_too(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as exc:  # no display
            self.skipTest(f"no Tk: {exc}")
        self.addCleanup(root.destroy)
        root.withdraw()
        img = tk.PhotoImage(master=root, width=2, height=2)
        img.put("#FF0000", to=(0, 0, 2, 1))
        img.put("#0000FF", to=(0, 1, 2, 2))
        path = self.tmp / "g.gif"
        img.write(str(path), format="gif")
        pic = colourmatch.load(path)
        self.assertEqual((pic.width, pic.height), (2, 2))
        self.assertEqual(pic.pixels[0], (255, 0, 0))
        self.assertEqual(pic.pixels[3], (0, 0, 255))

    def test_a_jpeg_photo_is_read_too(self):
        # photos come as JPEGs, progressive ones from phones included
        from plateshift import jpeg
        data = Path(__file__).resolve().parent / "data" / "jpeg"
        for name in ("photo_baseline.jpg", "photo_progressive.jpg"):
            want = jpeg.decode_fast((data / name).read_bytes(), 1)
            picture = colourmatch.load(data / name)
            self.assertEqual((picture.width, picture.height), (45, 29))
            self.assertEqual(picture.pixels[10 * 45 + 7], tuple(want[2][(10 * 45 + 7) * 3:(10 * 45 + 7) * 3 + 3]))

    def test_not_a_picture(self):
        bad = self.tmp / "bad.png"
        bad.write_bytes(b"nothing")
        with self.assertRaises(colourmatch.ImageError):
            colourmatch.load(bad)


class MatchTests(unittest.TestCase):
    def test_each_pixel_gets_the_nearest_recipe(self):
        printed = [DB.entries[0], DB.entries[300], DB.entries[700]]
        pixels = [lab_to_srgb(e.lab) for e in printed] + [None]
        rmap = colourmatch.match(colourmatch.Picture(2, 2, pixels), DB)
        self.assertEqual((rmap.width, rmap.height), (2, 2))
        for got, pixel in zip(rmap.recipes[:3], pixels[:3], strict=True):
            self.assertEqual(got, DB.nearest(srgb_to_lab(pixel)).recipe)
        self.assertIsNone(rmap.recipes[3])
        self.assertIsNone(rmap.labs[3])

    def test_the_same_matched_on_several_cores(self):
        # a photo's many colours shared out between processes: the same stacks as one process
        pixels = [(x * 3 % 256, y * 5 % 256, (x * y) % 256) for y in range(60) for x in range(80)]
        picture = colourmatch.Picture(80, 60, pixels)
        one = colourmatch.match(picture, DB, workers=1)
        several = colourmatch.match(picture, DB, workers=3, parallel_from=100)
        self.assertEqual(one.recipes, several.recipes)
        self.assertEqual(one.labs, several.labs)

    def test_each_colour_is_matched_once(self):
        asked = []
        real = DB.nearest

        class Counting:
            def __getattr__(self, name):
                return getattr(DB, name)

            def nearest(self, lab):
                asked.append(lab)
                return real(lab)

        pic = colourmatch.Picture(10, 10, [(200, 30, 30)] * 50 + [(30, 30, 200)] * 50)
        rmap = colourmatch.match(pic, Counting())
        self.assertEqual(len(asked), 2)
        self.assertEqual(len(set(rmap.recipes)), 2)

    def test_preview_shows_what_prints(self):
        pic = colourmatch.Picture(2, 1, [lab_to_srgb(DB.entries[5].lab), None])
        preview = colourmatch.match(pic, DB).preview()
        self.assertEqual(preview[0], lab_to_srgb(DB.entries[5].lab))
        self.assertIsNone(preview[1])

    def test_dithering_gets_closer_on_average(self):
        # a colour between printable ones: one recipe everywhere misses it, mixing gets nearer
        target = (150, 120, 90)
        lab = srgb_to_lab(target)
        pic = colourmatch.Picture(24, 24, [target] * (24 * 24))
        flat = colourmatch.match(pic, DB)
        mixed = colourmatch.match(pic, DB, dither=True)
        self.assertEqual(len(set(flat.recipes)), 1)
        self.assertGreater(len(set(mixed.recipes)), 1)

        def mean(labs):
            return tuple(sum(c[i] for c in labs) / len(labs) for i in range(3))
        self.assertLess(delta_e76(mean(mixed.labs), lab), delta_e76(mean(flat.labs), lab))

    def test_dithering_leaves_holes_alone(self):
        pic = colourmatch.Picture(2, 2, [(150, 120, 90), None, None, (10, 200, 10)])
        rmap = colourmatch.match(pic, DB, dither=True)
        self.assertIsNone(rmap.recipes[1])
        self.assertIsNotNone(rmap.recipes[3])


if __name__ == "__main__":
    unittest.main()
