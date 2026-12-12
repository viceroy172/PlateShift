# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small baseline JPEG decoder, for showing a printer's camera in the window.

Tk can show PNG, GIF and PPM but not JPEG, and PlateShift uses nothing outside
Python's standard library, so camera frames are decoded here. Only what printer
cameras send is handled: baseline (sequential, Huffman) JPEG with 1 or 3 components,
any sampling factors, restart markers allowed. Frames are decoded at half or quarter
size, which needs only the low-frequency corner of each block: much less work, and a
preview doesn't need more."""

from __future__ import annotations

import math
import re

ZIGZAG = (
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14,
    21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53,
    60, 61, 54, 47, 55, 62, 63)
_RST = re.compile(rb"\xff[\xd0-\xd7]")


class JpegError(Exception):
    pass


_lut_cache: dict[bytes, list[int]] = {}


def _lut(counts: bytes, symbols: bytes) -> list[int]:
    """16-bit lookahead -> (code length << 8) | symbol; 0 for no code"""
    key = counts + symbols
    cached = _lut_cache.get(key)
    if cached is not None:
        return cached
    table = [0] * 65536
    code, k = 0, 0
    for length in range(1, 17):
        for _ in range(counts[length - 1]):
            if k >= len(symbols):
                raise JpegError("bad Huffman table")
            start = code << (16 - length)
            span = 1 << (16 - length)
            if start + span > 65536:
                raise JpegError("bad Huffman table")
            entry = (length << 8) | symbols[k]
            table[start:start + span] = [entry] * span
            code += 1
            k += 1
        code <<= 1
    if len(_lut_cache) > 16:
        _lut_cache.clear()
    _lut_cache[key] = table
    return table


def _reduced_idct(n: int) -> list[list[float]]:
    """n x n output from the n x n lowest coefficients (n = 8: full size, 4: half, 2: quarter)"""
    def c(u):
        return math.sqrt(0.5) if u == 0 else 1.0
    return [[0.5 * c(u) * math.cos((2 * x + 1) * u * math.pi / (2 * n)) for u in range(n)] for x in range(n)]


def _parse(data: bytes):
    if data[:2] != b"\xff\xd8":
        raise JpegError("not a JPEG")
    quant, huff, frame, restart = {}, {}, None, 0
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise JpegError("damaged JPEG")
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        length = int.from_bytes(data[i + 2:i + 4], "big")
        body = data[i + 4:i + 2 + length]
        if marker == 0xDB:
            j = 0
            while j < len(body):
                precision, tid = body[j] >> 4, body[j] & 15
                size = 128 if precision else 64
                raw = body[j + 1:j + 1 + size]
                values = ([int.from_bytes(raw[k:k + 2], "big") for k in range(0, 128, 2)] if precision
                          else list(raw))
                table = [0] * 64
                for k, v in enumerate(values):
                    table[ZIGZAG[k]] = v
                quant[tid] = table
                j += 1 + size
        elif marker == 0xC4:
            j = 0
            while j < len(body):
                cls, tid = body[j] >> 4, body[j] & 15
                counts = body[j + 1:j + 17]
                total = sum(counts)
                huff[(cls, tid)] = _lut(counts, body[j + 17:j + 17 + total])
                j += 17 + total
        elif marker == 0xC0 or marker == 0xC1:
            height = int.from_bytes(body[1:3], "big")
            width = int.from_bytes(body[3:5], "big")
            comps = []
            for k in range(body[5]):
                cid, samp, tq = body[6 + 3 * k], body[7 + 3 * k], body[8 + 3 * k]
                comps.append({"id": cid, "h": samp >> 4, "v": samp & 15, "tq": tq})
            frame = (width, height, comps)
        elif marker in (0xC2, 0xC3) or 0xC5 <= marker <= 0xCF and marker != 0xC8 and marker != 0xCC:
            raise JpegError("only baseline JPEG is supported")
        elif marker == 0xDD:
            restart = int.from_bytes(body[:2], "big")
        elif marker == 0xDA:
            if frame is None:
                raise JpegError("scan before frame header")
            order = []
            for k in range(body[0]):
                cid, tables = body[1 + 2 * k], body[2 + 2 * k]
                comp = next((c for c in frame[2] if c["id"] == cid), None)
                if comp is None:
                    raise JpegError("scan names an unknown component")
                comp["td"], comp["ta"] = tables >> 4, tables & 15
                order.append(comp)
            start = i + 2 + length
            end = data.rfind(b"\xff\xd9")
            return frame, order, quant, huff, restart, data[start:end if end > start else len(data)]
        i += 2 + length
    raise JpegError("no image data")


def decode(data: bytes, scale: int = 2) -> tuple[int, int, bytes]:
    """(width, height, RGB bytes) at 1/scale size; scale is 1, 2 or 4"""
    if scale not in (1, 2, 4):
        raise ValueError("scale must be 1, 2 or 4")
    n = 8 // scale
    frame, order, quant, huff, restart, scan = _parse(data)
    width, height, comps = frame
    hmax = max(c["h"] for c in comps)
    vmax = max(c["v"] for c in comps)
    mcux, mcuy = (width + 8 * hmax - 1) // (8 * hmax), (height + 8 * vmax - 1) // (8 * vmax)
    for c in comps:
        c["bw"], c["bh"] = mcux * c["h"], mcuy * c["v"]
        c["plane"] = bytearray(c["bw"] * n * c["bh"] * n)
        c["q"] = quant.get(c["tq"])
        if c["q"] is None:
            raise JpegError("missing quantisation table")
        if (0, c.get("td", 0)) not in huff or (1, c.get("ta", 0)) not in huff:
            raise JpegError("missing Huffman table")
    m = _reduced_idct(n)
    # which zigzag positions land in the kept n x n corner, and where
    keep = {k: (z // 8, z % 8) for k, z in enumerate(ZIGZAG) if z // 8 < n and z % 8 < n}

    segments = _RST.split(scan) if restart else [scan]
    mcus = mcux * mcuy
    per_segment = restart or mcus
    index = 0
    for segment in segments:
        if index >= mcus:
            break
        data_bytes = segment.replace(b"\xff\x00", b"\xff")
        _decode_segment(data_bytes, order, huff, keep, m, n, index, min(mcus, index + per_segment), mcux)
        index += per_segment

    out_w, out_h = (width + scale - 1) // scale, (height + scale - 1) // scale
    return out_w, out_h, _to_rgb(comps, hmax, vmax, out_w, out_h, n)


def _decode_segment(data, order, huff, keep, m, n, first, last, mcux):
    pos, acc, nbits = 0, 0, 0
    size = len(data)
    preds = {id(c): 0 for c in order}
    blocks = [(c, c["h"], c["v"], huff[(0, c["td"])], huff[(1, c["ta"])], c["q"], c["plane"], c["bw"] * n)
              for c in order]
    coeffs = [0.0] * (n * n)
    for mcu in range(first, last):
        my, mx = divmod(mcu, mcux)
        for c, ch, cv, dclut, aclut, q, plane, stride in blocks:
            for by in range(cv):
                for bx in range(ch):
                    # DC
                    while nbits < 16:
                        acc = ((acc & ((1 << nbits) - 1)) << 8) | (data[pos] if pos < size else 0)
                        pos += 1
                        nbits += 8
                    e = dclut[(acc >> (nbits - 16)) & 0xFFFF]
                    if not e:
                        raise JpegError("bad Huffman code")
                    nbits -= e >> 8
                    t = e & 255
                    diff = 0
                    if t:
                        while nbits < t:
                            acc = ((acc & ((1 << nbits) - 1)) << 8) | (data[pos] if pos < size else 0)
                            pos += 1
                            nbits += 8
                        diff = (acc >> (nbits - t)) & ((1 << t) - 1)
                        nbits -= t
                        if diff < (1 << (t - 1)):
                            diff -= (1 << t) - 1
                    dc = preds[id(c)] + diff
                    preds[id(c)] = dc
                    for i in range(n * n):
                        coeffs[i] = 0.0
                    coeffs[0] = dc * q[0]
                    only_dc = True
                    # AC
                    k = 1
                    while k < 64:
                        while nbits < 16:
                            acc = ((acc & ((1 << nbits) - 1)) << 8) | (data[pos] if pos < size else 0)
                            pos += 1
                            nbits += 8
                        e = aclut[(acc >> (nbits - 16)) & 0xFFFF]
                        if not e:
                            raise JpegError("bad Huffman code")
                        nbits -= e >> 8
                        rs = e & 255
                        s = rs & 15
                        if not s:
                            if rs == 0xF0:
                                k += 16
                                continue
                            break
                        k += rs >> 4
                        while nbits < s:
                            acc = ((acc & ((1 << nbits) - 1)) << 8) | (data[pos] if pos < size else 0)
                            pos += 1
                            nbits += 8
                        v = (acc >> (nbits - s)) & ((1 << s) - 1)
                        nbits -= s
                        if k < 64:
                            spot = keep.get(k)
                            if spot is not None:
                                if v < (1 << (s - 1)):
                                    v -= (1 << s) - 1
                                coeffs[spot[0] * n + spot[1]] = v * q[ZIGZAG[k]]
                                only_dc = False
                        k += 1
                    _put_block(plane, stride, ((my * cv + by) * stride + (mx * ch + bx)) * n,
                               coeffs, m, n, only_dc)


def _put_block(plane, stride, origin, f, m, n, only_dc):
    if only_dc:
        v = int(f[0] / 8 + 128.5)
        v = 0 if v < 0 else 255 if v > 255 else v
        row = bytes([v]) * n
        for y in range(n):
            plane[origin + y * stride:origin + y * stride + n] = row
        return
    # rows: f is n x n (v, u) -> tmp[v][x], then columns -> out[y][x]; most coefficients
    # are zero, so only the rows and terms that aren't are worked out
    rows = []
    for v in range(n):
        terms = [(u, f[v * n + u]) for u in range(n) if f[v * n + u]]
        if terms:
            rows.append((v, [sum(m[x][u] * c for u, c in terms) for x in range(n)]))
    for y in range(n):
        my = m[y]
        start = origin + y * stride
        weighted = [(my[v], t) for v, t in rows]
        for x in range(n):
            val = int(sum(w * t[x] for w, t in weighted) + 128.5)
            plane[start + x] = 0 if val < 0 else 255 if val > 255 else val


def _to_rgb(comps, hmax, vmax, w, h, n):
    out = bytearray(w * h * 3)
    if len(comps) == 1:
        c = comps[0]
        stride = c["bw"] * n
        plane = c["plane"]
        for y in range(h):
            row = plane[y * stride:y * stride + w]
            out[y * w * 3:(y + 1) * w * 3] = bytes(v for p in row for v in (p, p, p))
        return bytes(out)
    ycomp, cb, cr = comps[0], comps[1], comps[2]
    ys, cbs, crs = ycomp["bw"] * n, cb["bw"] * n, cr["bw"] * n
    fx, fy = hmax // cb["h"], vmax // cb["v"]
    yp, bp, rp = ycomp["plane"], cb["plane"], cr["plane"]
    i = 0
    for y in range(h):
        yrow = y * ys
        crow = (y // fy) * cbs
        rrow = (y // fy) * crs
        for x in range(w):
            lum = yp[yrow + x]
            b = bp[crow + x // fx] - 128
            r = rp[rrow + x // fx] - 128
            red = lum + ((91881 * r) >> 16)
            green = lum - ((22554 * b + 46802 * r) >> 16)
            blue = lum + ((116130 * b) >> 16)
            out[i] = 0 if red < 0 else 255 if red > 255 else red
            out[i + 1] = 0 if green < 0 else 255 if green > 255 else green
            out[i + 2] = 0 if blue < 0 else 255 if blue > 255 else blue
            i += 3
    return bytes(out)


def ppm(width: int, height: int, rgb: bytes) -> bytes:
    """a binary PPM, which Tk's PhotoImage reads directly"""
    return f"P6 {width} {height} 255\n".encode("ascii") + rgb
