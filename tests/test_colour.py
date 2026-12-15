from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift.colour import delta_e76, lab_to_srgb, srgb_to_lab  # noqa: E402


class LabTests(unittest.TestCase):
    def assertLab(self, got, want, places=2):
        for g, w in zip(got, want, strict=True):
            self.assertAlmostEqual(g, w, places=places, msg=f"{got} != {want}")

    def test_white_and_black(self):
        self.assertLab(srgb_to_lab((255, 255, 255)), (100.0, 0.0, 0.0))
        self.assertLab(srgb_to_lab((0, 0, 0)), (0.0, 0.0, 0.0))

    def test_primaries_against_known_values(self):
        # CIE Lab (D65) of the sRGB primaries, as published
        for rgb, lab in (((255, 0, 0), (53.24, 80.09, 67.20)),
                         ((0, 255, 0), (87.73, -86.18, 83.18)),
                         ((0, 0, 255), (32.30, 79.19, -107.86))):
            for g, w in zip(srgb_to_lab(rgb), lab, strict=True):
                self.assertAlmostEqual(g, w, delta=0.05, msg=f"{rgb}: {srgb_to_lab(rgb)} != {lab}")

    def test_back_to_the_same_colour(self):
        for rgb in ((255, 0, 0), (12, 200, 99), (128, 128, 128), (1, 2, 3), (255, 255, 255)):
            self.assertEqual(lab_to_srgb(srgb_to_lab(rgb)), rgb)

    def test_colours_outside_srgb_are_clamped(self):
        self.assertEqual(lab_to_srgb((150.0, 0.0, 0.0)), (255, 255, 255))
        self.assertEqual(lab_to_srgb((-5.0, 0.0, 0.0)), (0, 0, 0))
        r, g, b = lab_to_srgb((50.0, 200.0, 0.0))
        self.assertTrue(all(0 <= c <= 255 for c in (r, g, b)))

    def test_delta_e76_is_the_straight_line_distance(self):
        self.assertEqual(delta_e76((0, 0, 0), (3, 4, 0)), 5.0)
        self.assertEqual(delta_e76((50, 10, -10), (50, 10, -10)), 0.0)


if __name__ == "__main__":
    unittest.main()
