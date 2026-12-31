# SPDX-License-Identifier: AGPL-3.0-or-later
"""The text in a design, such as the name on a keyring: changing it while converting, and
keeping it changeable in the slicer afterwards.

Bambu Studio keeps what a text part says, and in which font, in a <text_info> of its own.
OrcaSlicer and the slicers built on it (Flash Studio, Creality Print) skip that and look
for PrusaSlicer's <slic3rpe:text>, so the letters arrive as a plain shape. Here the one is
written as the other. The mesh itself isn't touched: until somebody edits the text it
prints exactly as designed.

Changing it here needs the font's file, as the project only names the font. The old text is
drawn first and compared with the design: that shows whether it's really the same font, and
where the new text goes.
"""

from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import fonts, letters
from .common import MAIN_MODEL, ConversionError

# attributes one by one: a > is allowed inside a value
_ATTRIBUTE = re.compile(r'([\w:]+)="([^"]*)"')
_TEXT = re.compile(r'<text_info(?:\s+[\w:]+="[^"]*")*\s*/>')
_OBJECT = re.compile(r'<object id="([^"]+)"[^>]*>.*?</object>', re.DOTALL)
_PART = re.compile(r'<part id="([^"]+)"([^>]*)>.*?</part>', re.DOTALL)
_COMPONENT = re.compile(r"<component\b[^>]*>")
_VERTEX = re.compile(r"<vertex\b[^>]*>")
_SVG = "<BambuStudioShape "   # an embossed svg: the same thing under another name

_SINK = 0.015   # mm the slicers push text into what it stands on
_FLAT, _FOLLOWS, _FOLLOWS_LEVEL, _CUT_BY_SURFACE = range(4)   # text_info's surface_type


@dataclass
class Text:
    text: str
    font: str


@dataclass
class Found:
    texts: list[Text] = field(default_factory=list)   # can be edited in the slicer
    left: list[str] = field(default_factory=list)     # what the ones that stay plain shapes say
    shapes: int = 0                                   # embossed svgs


def _attributes(tag: str) -> dict[str, str]:
    return {k: html.unescape(v) for k, v in _ATTRIBUTE.findall(tag)}


def _escaped(value: str) -> str:
    value = html.escape(value, quote=True)
    return value.replace("\n", "&#10;").replace("\r", "&#13;").replace("\t", "&#9;")


def _number(a: dict[str, str], key: str, default: float = 0.0) -> float:
    """ValueError when it isn't a usable number"""
    value = float(a.get(key) or default)
    if not math.isfinite(value):
        raise ValueError(f"{key} is {value}")
    return value


def _object(xml: str, number: str) -> str | None:
    m = re.search(rf'<object\b[^>]*?\bid="{re.escape(number)}".*?</object>', xml, re.DOTALL)
    return m.group(0) if m else None


def _mesh_of(models: dict[str, str], owner: str, part: str) -> tuple[str, str]:
    """(model file, object id) of a part's own mesh"""
    for tag in _COMPONENT.findall(_object(models.get(MAIN_MODEL, ""), owner) or ""):
        a = _attributes(tag)
        if a.get("objectid") == part:
            return a.get("p:path", MAIN_MODEL).lstrip("/"), part
    return MAIN_MODEL, owner


def _corners(body: str) -> list[tuple[float, float, float]]:
    return [(float(a["x"]), float(a["y"]), float(a["z"])) for a in map(_attributes, _VERTEX.findall(body))]


def _bounds(models: dict[str, str], owner: str, part: str) -> tuple[list[float], list[float]] | None:
    """the lowest and highest corner of a part's own mesh"""
    where, number = _mesh_of(models, owner, part)
    corners = _corners(_object(models.get(where, ""), number) or "")
    if not corners:
        return None
    axes = list(zip(*corners, strict=True))
    return [min(a) for a in axes], [max(a) for a in axes]


def _old_size(size: float, italic: bool) -> float:
    """before 2.0 Bambu Studio measured letters differently; these are its own corrections"""
    return size * (0.92 if italic else 0.93)


def _translated(a: dict[str, str], low: list[float], high: list[float], solid: bool) -> str | None:
    """the <slic3rpe:text> for a text_info, or None when a changed text wouldn't land where
    the old one was"""
    size, sunk = _number(a, "font_size"), _number(a, "embeded_depth")
    depth = _number(a, "thickness") + sunk
    if not a.get("text") or size <= 0 or depth <= 0:
        return None
    old = _number(a, "font_version") < 2
    bold, italic = a.get("bold") == "1", a.get("italic") == "1"
    kind = _FLAT if old else int(_number(a, "surface_type"))
    flat = abs((high[2] - low[2]) - depth) < 0.05

    # where the text's origin is in its mesh: mid-line, on the surface it stands on.
    # sideways bambu studio centres on a letter, orcaslicer on the whole width
    x = y = 0.0
    if flat:
        x = {"left": low[0], "right": high[0]}.get(a.get("horizontal", ""), (low[0] + high[0]) / 2)
    z = low[2] - (-_SINK if solid else _SINK - depth) if flat else -sunk
    if old:
        if not flat:
            return None   # bent letters, turned any which way: no telling where they started
        size = _old_size(size, italic)
        y = (low[1] + high[1]) / 2

    out = {"text": a["text"], "style_name": a.get("style_name", ""), "font_descriptor": "",
           "font_descriptor_type": ""}
    for theirs, ours in (("text_gap", "char_gap"), ("line_gap", "line_gap")):
        if gap := round(_number(a, theirs)):
            out[ours] = str(gap)
    out["line_height"] = f"{size:.6g}"
    for key in ("boldness", "skew"):
        if value := _number(a, key):
            out[key] = f"{value:.6g}"
    if kind in (_FOLLOWS, _FOLLOWS_LEVEL):
        out["per_glyph"] = "1"
    out["horizontal"] = a.get("horizontal", "center")
    out["vertical"] = a.get("vertical", "middle")
    if a.get("font_name"):
        out["face_name"] = a["font_name"]
    if italic:
        out["style"] = "italic"
    if bold:
        out["weight"] = "bold"
    if kind == _CUT_BY_SURFACE:
        out["use_surface"] = "1"
    out["depth"] = f"{depth:.6g}"
    # the slicer centres a mesh as it loads and takes this off again before it puts the
    # changed text in
    shift = [(lo + hi) / 2 - o for lo, hi, o in zip(low, high, (x, y, z), strict=True)]
    out["transform"] = "1 0 0 0 1 0 0 0 1 " + " ".join(f"{s:.9g}" for s in shift)
    return "<slic3rpe:text " + " ".join(f'{k}="{_escaped(v)}"' for k, v in out.items()) + " />"


def editable(models: dict[str, str], settings: str) -> tuple[str, Found]:
    """model_settings.config with its text and svgs written the way OrcaSlicer reads them"""
    found = Found()

    def in_object(obj: re.Match) -> str:
        def in_part(part: re.Match) -> str:
            def one(tag: re.Match) -> str:
                a = _attributes(tag.group(0))
                new = None
                try:
                    box = _bounds(models, obj.group(1), part.group(1))
                    if box is not None:
                        new = _translated(a, *box, 'subtype="normal_part"' in part.group(2))
                except (ValueError, KeyError, OverflowError):
                    pass   # damaged: it stays the plain shape it is
                if new is None:
                    if a.get("text"):
                        found.left.append(a["text"])
                    return tag.group(0)
                found.texts.append(Text(a["text"], a.get("font_name", "")))
                return new
            return _TEXT.sub(one, part.group(0))
        return _PART.sub(in_part, obj.group(0)) if "<text_info" in obj.group(0) else obj.group(0)

    if "<text_info" in settings:
        settings = _OBJECT.sub(in_object, settings)
    found.shapes = settings.count(_SVG)
    return settings.replace(_SVG, "<slic3rpe:shape "), found


# --- changing it ------------------------------------------------------------------

_SLICER_TEXT = re.compile(r'<slic3rpe:text(?:\s+[\w:]+="[^"]*")*\s*/>')
_SLICER_SHAPE = re.compile(r'<slic3rpe:shape(?:\s+[\w:]+="[^"]*")*\s*/>')
_TRIANGLE = re.compile(r"<triangle\b[^>]*>")
_FACES = re.compile(r'(<mesh_stat\b[^>]*?\bface_count=")\d+(")')


@dataclass
class Editable:
    """one text in the design that can be given other words"""
    key: str                 # which mesh it is: the same for every copy of it
    text: str
    font: str
    parts: list[tuple[str, str]] = field(default_factory=list)   # (object, part) of each copy
    problem: str = ""        # why it can't be changed here, when it can't
    plates: list[int] = field(default_factory=list)   # 1-based
    tag: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class Changed:
    old: str
    new: str
    font: str
    widths: tuple[float, float]   # mm as drawn, before the design scales it: before and after
    factor: float = 1.0           # how much bigger or smaller its letters are than the old ones
    objects: list[str] = field(default_factory=list)


def find(models: dict[str, str], settings: str | None) -> list[Editable]:
    """every text in the design, once however many copies there are"""
    found: dict[str, Editable] = {}
    if not settings or ("<text_info" not in settings and "<slic3rpe:text" not in settings):
        return []
    for obj in _OBJECT.finditer(settings):
        for part in _PART.finditer(obj.group(0)):
            tag = _TEXT.search(part.group(0)) or _SLICER_TEXT.search(part.group(0))
            a = _attributes(tag.group(0)) if tag else {}
            if not a.get("text"):
                continue
            where, number = _mesh_of(models, obj.group(1), part.group(1))
            key = f"{where}#{number}"
            if key not in found:
                font = a.get("font_name") or a.get("face_name", "")
                found[key] = Editable(key, a["text"], font, tag=a)
                try:
                    found[key].problem = _problem(a, _object(models.get(where, ""), number) or "")
                except (ValueError, KeyError):
                    found[key].problem = "its shape is damaged"
            found[key].parts.append((obj.group(1), part.group(1)))
    return list(found.values())


def _problem(a: dict[str, str], body: str) -> str:
    corners = _corners(body)
    if not corners:
        return "it has no shape of its own"
    if not a.get("font_name") and not a.get("face_name"):
        return "the project doesn't say which font it's in"
    low, high = min(c[2] for c in corners), max(c[2] for c in corners)
    if high - low < 1e-6 or any(min(c[2] - low, high - c[2]) > 0.01 for c in corners):
        return "it's bent round a surface"
    if _number(a, "boldness") or _number(a, "skew"):
        return "its letters were made thicker or slanted by the slicer"
    if len(set(_paint(body))) > 1:
        return "it's painted by hand"
    return ""


def _paint(body: str) -> list[str]:
    """what each triangle has besides its corners: painted colour, supports, seam"""
    return ["".join(f' {k}="{v}"' for k, v in _ATTRIBUTE.findall(t) if k not in ("v1", "v2", "v3"))
            for t in _TRIANGLE.findall(body)]


def candidates(name: str, files: dict[str, Path] | None = None) -> list[fonts.Font]:
    """the faces a font called `name` may be: from the file picked for it, else installed.
    FontError when the picked file can't be used"""
    picked = (files or {}).get(name)
    return fonts.faces(Path(picked)) if picked else fonts.installed(name)


def _placed(font: fonts.Font, a: dict[str, str], words: str) -> list[letters.Loop]:
    gap = round(_number(a, "text_gap") or _number(a, "char_gap"))
    return letters.place(font, words, gap, round(_number(a, "line_gap")),
                         a.get("horizontal", "center"), a.get("vertical", "middle"))


def _drawn(font: fonts.Font, a: dict[str, str], words: str) -> list[letters.Loop]:
    return letters.merge(_placed(font, a, words))


def _box(loops: list[letters.Loop]) -> tuple[int, int, int, int]:
    xs, ys = [p[0] for loop in loops for p in loop], [p[1] for loop in loops for p in loop]
    if not xs:
        raise letters.LettersError("there's nothing to print in it")
    return min(xs), min(ys), max(xs), max(ys)


def _match(font: fonts.Font, a: dict[str, str], body: str) -> tuple[float, float, float] | None:
    """(mm per grid step, x, y of the text's origin) if the design's text is in this font:
    drawn in it, the old words come out the same shape"""
    size = _number(a, "font_size") or _number(a, "line_height")
    if size <= 0 or font.missing(a["text"]):
        return None
    loops = _drawn(font, a, a["text"])
    x0, y0, x1, y1 = _box(loops)
    corners = _corners(body)
    left, right = min(c[0] for c in corners), max(c[0] for c in corners)
    low, high = min(c[1] for c in corners), max(c[1] for c in corners)
    if right - left <= 0 or high - low <= 0:
        return None
    across, up = (right - left) / (x1 - x0), (high - low) / (y1 - y0)
    scale = (across + up) / 2
    usual = size / font.units / letters.GRID
    if abs(across / up - 1) > 0.012 or not 0.88 < scale / usual < 1.12:
        return None
    # the same outside size can be luck: as much ink too
    top = max(c[2] for c in corners)
    ink = 0.0
    for t in map(_attributes, _TRIANGLE.findall(body)):
        p, q, r = (corners[int(t[v])] for v in ("v1", "v2", "v3"))
        if min(p[2], q[2], r[2]) > top - 0.01:
            ink += abs((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])) / 2
    joined = sum(letters.area(loop) for loop in loops) * scale * scale
    # bambu studio leaves letters that overlap as they are, orcaslicer joins them
    apart = abs(sum(letters.area(loop) for loop in _placed(font, a, a["text"]))) * scale * scale
    if not min(joined, apart) * 0.985 < ink < max(joined, apart) * 1.015:
        return None
    return scale, left - x0 * scale, low - y0 * scale


def matching(item: Editable, models: dict[str, str], files: dict[str, Path] | None = None) -> fonts.Font | None:
    """the font the text was made with, or None if it isn't here"""
    where, number = item.key.rsplit("#", 1)
    body = _object(models.get(where, ""), number) or ""
    for font in candidates(item.font, files):
        try:
            if _match(font, item.tag, body):
                return font
        except (fonts.FontError, letters.LettersError, ValueError, KeyError, IndexError, ZeroDivisionError):
            continue
    return None


def why_not(item: Editable, new: str, models: dict[str, str], files: dict[str, Path] | None = None) -> str:
    """why the text can't be changed to `new`, in words, or nothing if it can"""
    if item.problem:
        return f'"{_line(item.text)}" can\'t be changed: {item.problem}'
    if not new.strip():
        return f'"{_line(item.text)}": type the new text; it can\'t be empty'
    picked = (files or {}).get(item.font)
    try:
        font = matching(item, models, files)
    except fonts.FontError as exc:
        return str(exc)
    if font is None:
        if picked:
            return (f"{Path(picked).name} isn't the font this design was made with: "
                    f'"{_line(item.text)}" comes out a different shape in it')
        if fonts.installed(item.font):
            return (f'the "{item.font}" font on this computer is a different version from the design\'s; '
                    "choose the right font file")
        return f'the font "{item.font}" isn\'t on this computer; choose its font file'
    if gone := font.missing(new):
        return f"{item.font} has no {' '.join(gone)}"
    return ""


def _line(words: str) -> str:
    return " ".join(words.split())


def change(models: dict[str, str], settings: str, wanted: dict[str, str], files: dict[str, Path] | None = None,
           fit: str = "size") -> tuple[dict[str, str], str, list[Changed]]:
    """the design with other words in it. wanted: Editable.key -> the new text. fit:
    letters the same "size", "shrink" to no wider than the old, or the same "width". returns (the model files that changed, the settings, what was done).
    ConversionError if any of it can't be: never a half-changed design"""
    new_models: dict[str, str] = {}
    done = []
    known = {item.key: item for item in find(models, settings)}
    for key, new in wanted.items():
        new = new.replace("\r\n", "\n").strip("\n")
        item = known.get(key)
        if item is None:
            raise ConversionError("a text to change isn't in this project")
        if new == item.text:
            continue
        if reason := why_not(item, new, models, files):
            raise ConversionError(reason + ".")
        font = matching(item, models, files)
        assert font is not None   # why_not has just found it
        where, number = key.rsplit("#", 1)
        now = new_models.get(where, models[where])
        body = _object(now, number)
        assert body is not None
        try:
            fresh, sizes, factor = _redrawn(font, item, new, body, fit)
        except (letters.LettersError, fonts.FontError) as exc:
            raise ConversionError(f'"{_line(new)}" couldn\'t be drawn in {item.font}: {exc}.') from None
        new_models[where] = now.replace(body, fresh, 1)
        settings = _relabelled(settings, item, new, factor, body, fresh)
        done.append(Changed(item.text, new, item.font, sizes, factor, [o for o, _ in item.parts]))
    return new_models, settings, done


def _redrawn(font, item: Editable, new: str, body: str, fit: str) -> tuple[str, tuple[float, float], float]:
    match = _match(font, item.tag, body)
    assert match is not None
    scale, _, base = match
    corners = _corners(body)
    left, right = min(c[0] for c in corners), max(c[0] for c in corners)
    z = min(c[2] for c in corners), max(c[2] for c in corners)
    loops = _drawn(font, item.tag, new)
    x0, _, x1, _ = _box(loops)
    before, after = right - left, (x1 - x0) * scale
    factor = before / after if fit == "width" or (fit == "shrink" and after > before) else 1.0
    scale *= factor
    # sideways it lines up with the old text as you see it; up and down with its line
    x = {"left": left - x0 * scale, "right": right - x1 * scale}.get(
        item.tag.get("horizontal", ""), (left + right) / 2 - (x0 + x1) / 2 * scale)
    points, triangles = letters.solid(loops, z)
    paint = next(iter(_paint(body)), "")
    mesh = ("<mesh>\n    <vertices>\n"
            + "".join(f'     <vertex x="{px * scale + x:.6g}" y="{py * scale + base:.6g}" z="{pz:.9g}"/>\n'
                      for px, py, pz in points)
            + "    </vertices>\n    <triangles>\n"
            + "".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"{paint}/>\n' for a, b, c in triangles)
            + "    </triangles>\n   </mesh>")
    fresh = re.sub(r"<mesh\b.*?</mesh>", lambda _: mesh, body, count=1, flags=re.DOTALL)
    return fresh, (before, after * factor), factor


def _relabelled(settings: str, item: Editable, new: str, factor: float, before: str, after: str) -> str:
    """the project's own note of what the text says, for every copy of it"""
    def middle(body):
        return [(min(axis) + max(axis)) / 2 for axis in zip(*_corners(body), strict=True)]
    moved = [b - a for a, b in zip(middle(before), middle(after), strict=True)]
    faces = str(len(_TRIANGLE.findall(after)))

    def attribute(tag: str, name: str, value: str) -> str:
        return re.sub(rf'(\s{name}=")[^"]*(")', lambda m: m.group(1) + _escaped(value) + m.group(2), tag, count=1)

    def tagged(m: re.Match) -> str:
        tag, a = attribute(m.group(0), "text", new), _attributes(m.group(0))
        for size in ("font_size", "line_height"):
            if factor != 1 and size in a:
                tag = attribute(tag, size, f"{_number(a, size) * factor:.6g}")
        return shifted(tag)

    def shifted(tag: str) -> str:
        fix = _attributes(tag).get("transform", "").split()
        if len(fix) != 12:
            return tag   # bambu's own has none
        return attribute(tag, "transform", " ".join(
            fix[:9] + [f"{float(v) + d:.9g}" for v, d in zip(fix[9:], moved, strict=True)]))

    def in_object(obj: re.Match) -> str:
        def in_part(part: re.Match) -> str:
            if (obj.group(1), part.group(1)) not in item.parts:
                return part.group(0)
            xml = _TEXT.sub(tagged, _SLICER_TEXT.sub(tagged, part.group(0)))
            xml = _SLICER_SHAPE.sub(lambda m: shifted(m.group(0)), xml)
            return _FACES.sub(lambda m: m.group(1) + faces + m.group(2), xml)
        return _PART.sub(in_part, obj.group(0))
    return _OBJECT.sub(in_object, settings)
