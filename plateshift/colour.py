# SPDX-License-Identifier: AGPL-3.0-or-later
"""sRGB <-> CIE Lab (D65), and how far apart two Lab colours are.

The same maths ChromaPrint3D's colour databases were measured in, so a picture's
colours and the printed stacks' colours compare like for like.
Adapted from ChromaPrint3D (Apache-2.0), core/include/chromaprint3d/color/conversions.h"""
from __future__ import annotations

import math

# reference white, D65
_XN, _YN, _ZN = 0.95047, 1.0, 1.08883
_DELTA = 6 / 29


def _to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _to_gamma(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


_LINEAR = [_to_linear(i / 255) for i in range(256)]


def _f(t: float) -> float:
    return math.copysign(abs(t) ** (1 / 3), t) if t > _DELTA ** 3 else t / (3 * _DELTA * _DELTA) + 4 / 29


def _f_inverse(t: float) -> float:
    return t ** 3 if t > _DELTA else 3 * _DELTA * _DELTA * (t - 4 / 29)


def srgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """0-255 sRGB -> (L, a, b)"""
    r, g, b = (_LINEAR[c] for c in rgb)
    x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = 0.0193339 * r + 0.1191920 * g + 0.9503041 * b
    fx, fy, fz = _f(x / _XN), _f(y / _YN), _f(z / _ZN)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def lab_to_srgb(lab: tuple[float, float, float]) -> tuple[int, int, int]:
    """(L, a, b) -> 0-255 sRGB, the nearest one when the colour is outside sRGB"""
    big_l, a, b = lab
    fy = (big_l + 16) / 116
    x, y, z = _XN * _f_inverse(fy + a / 500), _YN * _f_inverse(fy), _ZN * _f_inverse(fy - b / 200)
    linear = (3.2404542 * x - 1.5371385 * y - 0.4985314 * z,
              -0.9692660 * x + 1.8760108 * y + 0.0415560 * z,
              0.0556434 * x - 0.2040259 * y + 1.0572252 * z)
    return tuple(round(_to_gamma(min(1.0, max(0.0, c))) * 255) for c in linear)  # type: ignore[return-value]


def delta_e76(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    """CIE76 colour difference: the straight-line distance in Lab"""
    return math.dist(a, b)
