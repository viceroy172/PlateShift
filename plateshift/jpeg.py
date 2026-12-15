# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small baseline JPEG decoder, for showing a printer's camera in the window.

Tk can show PNG, GIF and PPM but not JPEG, and PlateShift uses nothing outside
Python's standard library, so camera frames are decoded here. Only what printer
cameras send is handled: baseline (sequential, Huffman) JPEG with 1 or 3 components,
any sampling factors, restart markers allowed. Progressive JPEG, which phones often save
photos as, is read too (for photos of a calibration card), more slowly. Frames are decoded at half or quarter
size, which needs only the low-frequency corner of each block: much less work, and a
preview doesn't need more.

On Windows, decode_fast hands frames to Windows' own decoder (GDI+) instead. Python's
decoder takes about a third of a second for a full-size frame and holds the lock every
Python thread shares while it does, so the window stutters, worst of all while it's
being dragged; Windows' takes a few milliseconds and lets the window carry on."""

from __future__ import annotations

import math
import re
import sys
import threading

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
    quant: dict = {}
    huff: dict = {}
    frame, restart = None, 0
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
            _read_quant(body, quant)
        elif marker == 0xC4:
            _read_huff(body, huff)
        elif marker == 0xC0 or marker == 0xC1:
            frame = _read_frame(body)
        elif marker == 0xC3 or 0xC5 <= marker <= 0xCF and marker != 0xC8 and marker != 0xCC:
            raise JpegError("only baseline and progressive JPEG are supported")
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


def _read_quant(body: bytes, quant: dict) -> None:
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


def _read_huff(body: bytes, huff: dict) -> None:
    j = 0
    while j < len(body):
        cls, tid = body[j] >> 4, body[j] & 15
        counts = body[j + 1:j + 17]
        total = sum(counts)
        huff[(cls, tid)] = _lut(counts, body[j + 17:j + 17 + total])
        j += 17 + total


def _read_frame(body: bytes):
    height = int.from_bytes(body[1:3], "big")
    width = int.from_bytes(body[3:5], "big")
    comps = []
    for k in range(body[5]):
        cid, samp, tq = body[6 + 3 * k], body[7 + 3 * k], body[8 + 3 * k]
        comps.append({"id": cid, "h": samp >> 4, "v": samp & 15, "tq": tq})
    if not comps or width == 0 or height == 0 or any(c["h"] == 0 or c["v"] == 0 for c in comps):
        raise JpegError("bad frame header")
    return width, height, comps


def _is_progressive(data: bytes) -> bool:
    """whether the frame header, before the first scan, is a progressive one"""
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xC2:
            return True
        if marker in (0xC0, 0xC1, 0xDA):
            return False
        i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    return False


def decode(data: bytes, scale: int = 2) -> tuple[int, int, bytes]:
    """(width, height, RGB bytes) at 1/scale size; scale is 1, 2 or 4"""
    if scale not in (1, 2, 4):
        raise ValueError("scale must be 1, 2 or 4")
    if data[:2] == b"\xff\xd8" and _is_progressive(data):
        return _decode_progressive(data, scale)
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


class _Bits:
    """the bits of one stretch of scan data (between restart markers), stuffing removed"""
    __slots__ = ("data", "size", "pos", "acc", "n")

    def __init__(self, data: bytes):
        self.data, self.size, self.pos, self.acc, self.n = data, len(data), 0, 0, 0

    def _fill(self, need: int) -> None:
        while self.n < need:
            self.acc = ((self.acc & ((1 << self.n) - 1)) << 8) | (self.data[self.pos] if self.pos < self.size else 0)
            self.pos += 1
            self.n += 8

    def huff(self, lut) -> int:
        self._fill(16)
        e = lut[(self.acc >> (self.n - 16)) & 0xFFFF]
        if not e:
            raise JpegError("bad Huffman code")
        self.n -= e >> 8
        return e & 255

    def bits(self, k: int) -> int:
        if not k:
            return 0
        self._fill(k)
        self.n -= k
        return (self.acc >> self.n) & ((1 << k) - 1)

    def signed(self, k: int) -> int:
        """k bits as a coefficient: the low half of the range stands for negative values"""
        v = self.bits(k)
        return v - (1 << k) + 1 if k and v < (1 << (k - 1)) else v


def _decode_progressive(data: bytes, scale: int) -> tuple[int, int, bytes]:
    """a progressive JPEG: the scans each add to every block's coefficients (more of them,
    or one more bit of them), so all are kept until the last scan, then turned into pixels"""
    n = 8 // scale
    quant: dict = {}
    huff: dict = {}
    frame = None
    restart = 0
    coef: dict[int, list[int]] = {}
    size = len(data)
    i = 2
    while i + 4 <= size:
        if data[i] != 0xFF:
            raise JpegError("damaged JPEG")
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xD9:
            break
        length = int.from_bytes(data[i + 2:i + 4], "big")
        body = data[i + 4:i + 2 + length]
        if marker == 0xDB:
            _read_quant(body, quant)
        elif marker == 0xC4:
            _read_huff(body, huff)
        elif marker == 0xC2:
            frame = _read_frame(body)
            width, height, comps = frame
            hmax = max(c["h"] for c in comps)
            vmax = max(c["v"] for c in comps)
            mcux, mcuy = (width + 8 * hmax - 1) // (8 * hmax), (height + 8 * vmax - 1) // (8 * vmax)
            for c in comps:
                c["bw"], c["bh"] = mcux * c["h"], mcuy * c["v"]
                # the blocks a scan of this component alone covers: only those in the picture
                c["cw"] = (-(-width * c["h"] // hmax) + 7) // 8
                c["ch"] = (-(-height * c["v"] // vmax) + 7) // 8
                coef[id(c)] = [0] * (c["bw"] * c["bh"] * 64)
        elif marker == 0xDD:
            restart = int.from_bytes(body[:2], "big")
        elif marker == 0xDA:
            if frame is None:
                raise JpegError("scan before frame header")
            ns = body[0]
            order = []
            for k in range(ns):
                cid, tables = body[1 + 2 * k], body[2 + 2 * k]
                comp = next((c for c in frame[2] if c["id"] == cid), None)
                if comp is None:
                    raise JpegError("scan names an unknown component")
                comp["td"], comp["ta"] = tables >> 4, tables & 15
                order.append(comp)
            ss, se, ah, al = body[1 + 2 * ns], body[2 + 2 * ns], body[3 + 2 * ns] >> 4, body[3 + 2 * ns] & 15
            if ss > se or se > 63 or (ss == 0) != (se == 0) or (ss and ns != 1):
                raise JpegError("bad progressive scan")
            start = end = i + 2 + length
            while True:      # the scan's data runs to the next marker that isn't a restart
                end = data.find(b"\xff", end)
                if end < 0 or end + 1 >= size:
                    end = size
                    break
                following = data[end + 1]
                if following == 0 or 0xD0 <= following <= 0xD7:
                    end += 2
                elif following == 0xFF:
                    end += 1
                else:
                    break
            _progressive_scan(data[start:end], order, frame, huff, coef, restart, ss, se, ah, al)
            i = end
            continue
        i += 2 + length
    if frame is None:
        raise JpegError("no image data")
    width, height, comps = frame
    hmax = max(c["h"] for c in comps)
    vmax = max(c["v"] for c in comps)
    m = _reduced_idct(n)
    kept = [(z, (z // 8) * n + z % 8) for z in range(64) if z // 8 < n and z % 8 < n]
    f = [0.0] * (n * n)
    for c in comps:
        q = quant.get(c["tq"])
        if q is None:
            raise JpegError("missing quantisation table")
        stride = c["bw"] * n
        plane = c["plane"] = bytearray(stride * c["bh"] * n)
        blocks = coef[id(c)]
        for by in range(c["bh"]):
            for bx in range(c["bw"]):
                base = (by * c["bw"] + bx) * 64
                only_dc = True
                for z, spot in kept:
                    v = blocks[base + z]
                    f[spot] = v * q[z]
                    if v and z:
                        only_dc = False
                _put_block(plane, stride, (by * stride + bx) * n, f, m, n, only_dc)
    out_w, out_h = (width + scale - 1) // scale, (height + scale - 1) // scale
    return out_w, out_h, _to_rgb(comps, hmax, vmax, out_w, out_h, n)


def _progressive_scan(scan, order, frame, huff, coef, restart, ss, se, ah, al):
    width, height, comps = frame
    hmax = max(c["h"] for c in comps)
    vmax = max(c["v"] for c in comps)
    mcux = (width + 8 * hmax - 1) // (8 * hmax)
    mcuy = (height + 8 * vmax - 1) // (8 * vmax)
    # the blocks in the order the scan gives them: MCU by MCU when it has several
    # components, otherwise that one component's blocks row by row
    if len(order) == 1:
        c = order[0]
        units = [[(c, (by * c["bw"] + bx) * 64)] for by in range(c["ch"]) for bx in range(c["cw"])]
    else:
        units = []
        for my in range(mcuy):
            for mx in range(mcux):
                units.append([(c, ((my * c["v"] + v) * c["bw"] + mx * c["h"] + h) * 64)
                              for c in order for v in range(c["v"]) for h in range(c["h"])])
    for c in order:
        if (0 if ss == 0 else 1, c["td"] if ss == 0 else c["ta"]) not in huff and not (ss == 0 and ah):
            raise JpegError("missing Huffman table")
    segments = _RST.split(scan) if restart else [scan]
    per_segment = restart or len(units)
    p1, m1 = 1 << al, -1 << al
    for number, segment in enumerate(segments):
        first = number * per_segment
        if first >= len(units):
            break
        bits = _Bits(segment.replace(b"\xff\x00", b"\xff"))
        preds = {id(c): 0 for c in order}
        eobrun = 0
        for unit in units[first:first + per_segment]:
            for c, base in unit:
                block = coef[id(c)]
                if ss == 0:                     # DC
                    if ah == 0:
                        t = bits.huff(huff[(0, c["td"])])
                        preds[id(c)] += bits.signed(t)
                        block[base] = preds[id(c)] * p1
                    elif bits.bits(1):
                        block[base] |= p1
                elif ah == 0:                   # AC, first pass
                    if eobrun:
                        eobrun -= 1
                        continue
                    lut = huff[(1, c["ta"])]
                    k = ss
                    while k <= se:
                        rs = bits.huff(lut)
                        r, s = rs >> 4, rs & 15
                        if not s:
                            if r < 15:
                                eobrun = (1 << r) - 1 + bits.bits(r)
                                break
                            k += 16
                            continue
                        k += r
                        if k > 63:
                            raise JpegError("bad progressive scan")
                        block[base + ZIGZAG[k]] = bits.signed(s) * p1
                        k += 1
                else:                           # AC, one more bit
                    lut = huff[(1, c["ta"])]
                    k = ss
                    if not eobrun:
                        while k <= se:
                            rs = bits.huff(lut)
                            r, s = rs >> 4, rs & 15
                            value = 0
                            if s:
                                value = p1 if bits.bits(1) else m1
                            elif r < 15:
                                eobrun = (1 << r) + bits.bits(r)
                                break
                            while k <= se:
                                z = base + ZIGZAG[k]
                                if block[z]:
                                    if bits.bits(1) and not block[z] & p1:
                                        block[z] += p1 if block[z] > 0 else m1
                                else:
                                    if r == 0:
                                        if value:
                                            block[z] = value
                                        k += 1
                                        break
                                    r -= 1
                                k += 1
                    if eobrun:
                        while k <= se:
                            z = base + ZIGZAG[k]
                            if block[z] and bits.bits(1) and not block[z] & p1:
                                block[z] += p1 if block[z] > 0 else m1
                            k += 1
                        eobrun -= 1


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


def decode_fast(data: bytes, scale: int = 2) -> tuple[int, int, bytes]:
    """decode(), by Windows' own decoder where there is one"""
    if scale not in (1, 2, 4):
        raise ValueError("scale must be 1, 2 or 4")
    got = _windows_decode(data) if sys.platform == "win32" and data[:2] == b"\xff\xd8" else None
    if got is None:
        return decode(data, scale)
    w, h, rgb = got
    return (w, h, rgb) if scale == 1 else _shrink(w, h, rgb, scale)


def _shrink(w: int, h: int, rgb: bytes, scale: int) -> tuple[int, int, bytes]:
    """every scale-th pixel of every scale-th row, the size decode() gives"""
    out_w, out_h = (w + scale - 1) // scale, (h + scale - 1) // scale
    out = bytearray(out_w * out_h * 3)
    step, row_out = 3 * scale, out_w * 3
    for j, y in enumerate(range(0, h, scale)):
        row = rgb[y * w * 3:(y + 1) * w * 3]
        dest = out[j * row_out:(j + 1) * row_out]
        for c in range(3):
            dest[c::3] = row[c::step]
        out[j * row_out:(j + 1) * row_out] = dest
    return out_w, out_h, bytes(out)


# --- Windows' own decoder, GDI+ ---------------------------------------------

_gdip_lock = threading.Lock()
_gdip = None   # None: not tried yet; False: not there


def fast_available() -> bool:
    """whether decode_fast has Windows' own decoder to hand frames to"""
    return sys.platform == "win32" and _gdiplus() is not None


def _gdiplus():
    global _gdip
    with _gdip_lock:
        if _gdip is None:
            try:
                _gdip = _load_gdiplus()
            except (OSError, AttributeError):
                _gdip = False
        return _gdip or None


def _load_gdiplus():
    import ctypes
    from ctypes import wintypes

    class StartupInput(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint32), ("debug_callback", ctypes.c_void_p),
                    ("no_background_thread", wintypes.BOOL), ("no_external_codecs", wintypes.BOOL)]

    class Rect(ctypes.Structure):
        _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int)]

    class BitmapData(ctypes.Structure):
        _fields_ = [("width", ctypes.c_uint), ("height", ctypes.c_uint), ("stride", ctypes.c_int),
                    ("format", ctypes.c_int), ("scan0", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]

    g, shl = ctypes.WinDLL("gdiplus"), ctypes.WinDLL("shlwapi")
    vp, uint_p = ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)
    g.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(StartupInput), vp]
    g.GdipCreateBitmapFromStream.argtypes = [vp, ctypes.POINTER(vp)]
    g.GdipGetImageWidth.argtypes = g.GdipGetImageHeight.argtypes = [vp, uint_p]
    g.GdipBitmapLockBits.argtypes = [vp, ctypes.POINTER(Rect), ctypes.c_uint, ctypes.c_int,
                                     ctypes.POINTER(BitmapData)]
    g.GdipBitmapUnlockBits.argtypes = [vp, ctypes.POINTER(BitmapData)]
    g.GdipDisposeImage.argtypes = [vp]
    shl.SHCreateMemStream.argtypes = [ctypes.c_char_p, ctypes.c_uint]
    shl.SHCreateMemStream.restype = vp
    token = ctypes.c_size_t()
    if g.GdiplusStartup(ctypes.byref(token), ctypes.byref(StartupInput(1, None, False, False)), None) != 0:
        raise OSError("GDI+ didn't start")
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, vp)
    return ctypes, g, shl, Rect, BitmapData, release


PIXEL_24BPP_RGB, LOCK_READ = 0x21808, 1   # GDI+'s 24-bit format is B, G, R in memory


def _windows_decode(data: bytes) -> tuple[int, int, bytes] | None:
    """(width, height, RGB bytes), or None when GDI+ isn't there or can't read it"""
    lib = _gdiplus()
    if lib is None:
        return None
    ctypes, g, shl, Rect, BitmapData, release = lib
    stream = shl.SHCreateMemStream(data, len(data))
    if not stream:
        return None
    bitmap = ctypes.c_void_p()
    try:
        if g.GdipCreateBitmapFromStream(stream, ctypes.byref(bitmap)) != 0 or not bitmap:
            return None
        w, h = ctypes.c_uint(), ctypes.c_uint()
        g.GdipGetImageWidth(bitmap, ctypes.byref(w))
        g.GdipGetImageHeight(bitmap, ctypes.byref(h))
        w, h = w.value, h.value
        locked = BitmapData()
        if not (w and h) or g.GdipBitmapLockBits(bitmap, ctypes.byref(Rect(0, 0, w, h)), LOCK_READ,
                                                 PIXEL_24BPP_RGB, ctypes.byref(locked)) != 0:
            return None
        try:
            stride, row = locked.stride, w * 3
            if stride <= 0:
                return None
            raw = ctypes.string_at(locked.scan0, stride * h)
        finally:
            g.GdipBitmapUnlockBits(bitmap, ctypes.byref(locked))
        bgr = raw if stride == row else b"".join(raw[y * stride:y * stride + row] for y in range(h))
        rgb = bytearray(len(bgr))
        rgb[0::3], rgb[1::3], rgb[2::3] = bgr[2::3], bgr[1::3], bgr[0::3]
        return w, h, bytes(rgb)
    finally:
        if bitmap:
            g.GdipDisposeImage(bitmap)
        vtable = ctypes.cast(ctypes.cast(stream, ctypes.POINTER(ctypes.c_void_p))[0],
                             ctypes.POINTER(ctypes.c_void_p))
        release(vtable[2])(stream)   # IUnknown::Release


def ppm(width: int, height: int, rgb: bytes) -> bytes:
    """a binary PPM, which Tk's PhotoImage reads directly"""
    return f"P6 {width} {height} 255\n".encode("ascii") + rgb
