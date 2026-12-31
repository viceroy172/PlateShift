from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_font import LETTERS, make_font  # noqa: E402
from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import fonts, letters  # noqa: E402
from plateshift.convert import ConversionError, convert, design_texts  # noqa: E402
from plateshift.convert.text import _bounds, why_not  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

K = 0.01 / letters.GRID   # a 10 mm font with 1000 units


def text_part(font: fonts.Font, words: str, paint: str = "", shift=(0.0, 0.0), z=(-0.015, 1.985)) -> str:
    """the mesh bambu studio would save for it"""
    points, triangles = letters.solid(letters.merge(letters.place(font, words)), z)
    return ("<mesh><vertices>" + "".join(f'<vertex x="{x * K + shift[0]}" y="{y * K + shift[1]}" z="{h}"/>'
                                         for x, y, h in points)
            + "</vertices><triangles>"
            + "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"{paint}/>' for a, b, c in triangles)
            + "</triangles></mesh>")


def text_project(path: Path, font: fonts.Font, words: list[str], paint: str = "", name: str = "Test Block",
                 shift=(0.0, 0.0), extra: str = "", plain_plate: bool = False) -> Path:
    """a project with one text per plate"""
    import re
    count = len(words) + plain_plate
    source = write_project(path.with_suffix(".tmp"), bambu_settings(), [[(100 + 307.2 * i, 100)] for i in range(count)])
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(path, "w") as b:
        for entry in a.namelist():
            data = a.read(entry).decode()
            for i, w in enumerate(words, start=1):
                if entry == "3D/3dmodel.model":
                    data = re.sub(rf'(<object id="{i}" type="model">)<mesh>.*?</mesh>',
                                  lambda m, w=w: m.group(1) + text_part(font, w, paint, shift), data, count=1, flags=re.DOTALL)
                if entry == "Metadata/model_settings.config":
                    tag = (f'<text_info text="{w.replace(chr(10), "&#10;")}" font_name="{name}" font_version="2.5" '
                           f'font_size="10" thickness="2" embeded_depth="0" surface_type="0" {extra}/>')
                    data = re.sub(rf'(<object id="{i}">.*?)</object>',
                                  lambda m, i=i, tag=tag: f'{m.group(1)}<part id="{i}" subtype="normal_part">{tag}'
                                                          '<mesh_stat face_count="1"/></part></object>', data, count=1)
            b.writestr(entry, data)
    return path


class FontTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = make_font(self.root / "block.ttf")
        self.font = fonts.Font(self.path)

    def size(self, words, **kw):
        loops = letters.merge(letters.place(self.font, words, **kw))
        points, _ = letters.solid(loops)
        g = letters.GRID
        return (round(min(p[0] for p in points) / g), round(min(p[1] for p in points) / g),
                round(max(p[0] for p in points) / g), round(max(p[1] for p in points) / g),
                sum(map(letters.area, loops)) / g / g)

    def test_reads_names_widths_and_outlines(self):
        self.assertEqual((self.font.family, self.font.units, self.font.line_height), ("Test Block", 1000, 1200))
        self.assertEqual(self.font.advance("O"), 800)
        self.assertEqual(self.font.missing("LOZ é"), ["Z", "é"])
        self.assertEqual(len(self.font.outline("O")), 2)

    def test_letters_are_laid_out_by_their_widths(self):
        x0, y0, x1, y1, area = self.size("LO", horizontal="left", vertical="top")
        self.assertEqual((x0, y0, x1, y1), (50, 0, 600 + 750, 700))
        self.assertAlmostEqual(area, (200 * 700 + 300 * 200) + (700 * 700 - 300 * 300))
        self.assertEqual(self.size("LO", horizontal="left", gap=40)[2], 1390)
        x0, _, x1, *_ = self.size("LO")
        self.assertEqual(x0, -x1)

    def test_overlapping_shapes_are_joined(self):
        # in a letter (T) and between letters (J reaches back into the I)
        self.assertAlmostEqual(self.size("T")[4], 600 * 200 + 200 * 500)
        self.assertAlmostEqual(self.size("IJ")[4], 200 * 700 + 150 * 700 + 350 * 200 - 100 * 200)
        self.assertEqual(len(letters.merge(letters.place(self.font, "IJ"))), 1)

    def test_curves(self):
        area = self.size("o")[4]
        self.assertTrue(600 * 600 * 0.8 < area < 600 * 600 * 0.85, area)

    def test_lines(self):
        _, y0, _, y1, _ = self.size("L\nO", vertical="top")
        self.assertEqual((y0, y1), (-1200, 700))
        self.assertEqual(self.size("L\nO", vertical="middle")[1], -600)

    def test_shapes_that_touch_in_a_point_still_close(self):
        a = [(0, 0), (10, 0), (10, 10), (0, 10)]
        b = [(10, 10), (20, 10), (20, 20), (10, 20)]
        points, triangles = letters.solid(letters.merge([a, b]))   # checks itself that it's closed
        self.assertEqual(len(triangles), 24)

    def test_a_hole_that_touches_the_edge(self):
        outer = [(0, 0), (20, 0), (20, 20), (0, 20)]
        hole = [(0, 10), (5, 15), (10, 10), (5, 5)]
        loops = letters.merge([outer, hole])
        self.assertEqual(sum(map(letters.area, loops)), 350)
        letters.solid(loops)

    def test_found_by_name_whatever_the_case(self):
        make_font(self.root / "other.ttf", "Other")
        (self.root / "broken.ttf").write_bytes(b"\0\1\0\0nonsense")
        found = fonts.installed("test  BLOCK", [self.root])
        self.assertEqual([f.path for f in found], [self.path])
        self.assertEqual(fonts.installed("Nothing", [self.root]), [])

    def test_unusable_files_say_why(self):
        data = self.path.read_bytes()
        for name, content, words in (("a.otf", b"OTTO" + data[4:].replace(b"glyf", b"CFF "), "PostScript"),
                                     ("b.ttf", b"hello", "isn't a font"), ("c.ttf", b"", "isn't a font"),
                                     ("d.ttf", data[:300], "isn't a font")):
            path = self.root / name
            path.write_bytes(content)
            with self.assertRaises(fonts.FontError) as caught:
                fonts.faces(path)
            self.assertIn(words, str(caught.exception))
            self.assertIn(name, str(caught.exception))


class ChangeTextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = make_font(self.root / "block.ttf")
        self.font = fonts.Font(self.file)
        self.files = {"Test Block": self.file}
        self.lib = ProfileLibrary(make_profiles(self.root / "profiles"), "Testvendor")
        # never the fonts of the computer the tests run on
        real = fonts.folders
        fonts.folders = lambda: [self.root / "installed"]
        fonts._installed.cache_clear()
        self.addCleanup(fonts._installed.cache_clear)
        self.addCleanup(setattr, fonts, "folders", real)

    def project(self, *words, **kw):
        return text_project(self.root / "names.3mf", self.font, list(words), **kw)

    def convert(self, source, changes: dict[str, str], **kw):
        keys = {t.text: t.key for t in design_texts(source)[0]}
        out = self.root / "out.3mf"
        report = convert(source, out, TARGET, self.lib, texts={keys[a]: b for a, b in changes.items()},
                         **{"font_files": self.files, **kw})
        return out, report

    def bounds(self, path, number="1"):
        with zipfile.ZipFile(path) as z:
            models = {n: z.read(n).decode() for n in z.namelist() if n.endswith(".model")}
        low, high = _bounds(models, number, number)
        return [round(v, 2) for v in low], [round(v, 2) for v in high]

    def test_lists_the_text_with_its_font_and_plates(self):
        found, _ = design_texts(self.project("LO", "TO"))
        self.assertEqual([(t.text, t.font, t.plates, t.problem) for t in found],
                         [("LO", "Test Block", [1], ""), ("TO", "Test Block", [2], "")])

    def side_by_side(self, *places, words=("I", "I")):
        """texts on one plate, at these places"""
        import re
        source = self.project(*words)
        out = self.root / "beside.3mf"
        with zipfile.ZipFile(source) as a, zipfile.ZipFile(out, "w") as b:
            for n in a.namelist():
                data = a.read(n).decode()
                if n == "3D/3dmodel.model":
                    for oid, (x, y) in enumerate(places, start=1):
                        data = re.sub(rf'(<item objectid="{oid}" transform="1 0 0 0 1 0 0 0 1 )\S+ \S+',
                                      rf"\g<1>{x} {y}", data)
                if n == "Metadata/model_settings.config":
                    data = re.sub(r"<plate>.*</plate>", '<plate><metadata key="plater_id" value="1"/>' + "".join(
                        f'<model_instance><metadata key="object_id" value="{i}"/><metadata key="instance_id" value="0"/>'
                        "</model_instance>" for i in range(1, len(places) + 1)) + "</plate>", data, flags=re.DOTALL)
                b.writestr(n, data)
        return out

    def boxes(self, path):
        from plateshift import fit
        from plateshift.convert.archive import _read_models
        with zipfile.ZipFile(path) as z:
            models = _read_models(z)
            objects = fit._parse_all(models)
            return [(min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts))
                    for _, _, _, pts in fit._items(models, "3D/3dmodel.model", {}, objects)]

    def change_first(self, source, new):
        out = self.root / "out.3mf"
        first = design_texts(source)[0][0]
        return convert(source, out, TARGET, self.lib, texts={first.key: new},
                       font_files={"Test Block": self.font.path}), out

    def test_a_name_that_grew_into_its_neighbour_is_moved_clear(self):
        report, out = self.change_first(self.side_by_side((100, 100), (110, 100)), "LOO")
        a, b = self.boxes(out)
        self.assertTrue(a[1] + 1 < b[0] or b[1] + 1 < a[0] or a[3] + 1 < b[2] or b[3] + 1 < a[2], (a, b))
        self.assertTrue([x for x in report.extra if x.startswith("Moved") and "LOO" in x], report.extra)

    def test_a_name_with_room_stays_where_it_was(self):
        report, out = self.change_first(self.side_by_side((100, 100), (150, 100)), "LOO")
        a, b = self.boxes(out)
        self.assertAlmostEqual((b[0] + b[1]) / 2 - (a[0] + a[1]) / 2, 50, places=2)
        self.assertFalse([x for x in report.extra if x.startswith("Moved")])

    def test_objects_the_designer_overlapped_stay_together(self):
        report, _ = self.change_first(self.side_by_side((100, 100), (101, 100)), "LOO")
        self.assertFalse([x for x in report.extra if x.startswith("Moved")])

    def test_a_plate_with_no_room_is_said(self):
        from plateshift import fit
        from plateshift.convert.archive import _read_models
        with zipfile.ZipFile(self.side_by_side((10, 10), (12, 10), words=("LOO", "LOO"))) as z:
            models = _read_models(z)
        moves, stuck = fit.clear_moves(models, "3D/3dmodel.model", {}, lambda p: (12, 10), (0, 0, 28, 14), {"1"}, set())
        self.assertEqual((moves, stuck), ({}, {0: 0}))

    def test_listed_by_plate_then_from_the_top_of_the_plate_down(self):
        import re
        source = self.project("LO", "TO", "IO", "LL")
        mixed = self.root / "mixed.3mf"
        step = 256 * 1.2
        where = {"1": (100 + step, 100), "2": (100, 40), "3": (100, 200), "4": (50, 40)}   # as laid out below
        plates = {"1": 2, "2": 1, "3": 1, "4": 1}
        with zipfile.ZipFile(source) as a, zipfile.ZipFile(mixed, "w") as b:
            for n in a.namelist():
                data = a.read(n).decode()
                if n == "3D/3dmodel.model":
                    for oid, (x, y) in where.items():
                        data = re.sub(rf'(<item objectid="{oid}" transform="1 0 0 0 1 0 0 0 1 )\S+ \S+',
                                      rf"\g<1>{x} {y}", data)
                if n == "Metadata/model_settings.config":
                    data = re.sub(r"<plate>.*</plate>", "".join(
                        f'<plate><metadata key="plater_id" value="{p}"/>' + "".join(
                            f'<model_instance><metadata key="object_id" value="{o}"/><metadata key="instance_id" '
                            'value="0"/></model_instance>' for o, at in plates.items() if at == p) + "</plate>"
                        for p in (1, 2)), data, flags=re.DOTALL)
                b.writestr(n, data)
        self.assertEqual([(t.text, t.plates) for t in design_texts(mixed)[0]],
                         [("IO", [1]), ("LL", [1]), ("TO", [1]), ("LO", [2])])

    def test_a_new_name_in_the_same_font_size_and_place(self):
        source = self.project("LO", shift=(3.0, -1.0))
        old_low, old_high = self.bounds(source)
        out, report = self.convert(source, {"LO": "TOLL"})
        low, high = self.bounds(out)
        self.assertAlmostEqual(high[0] - low[0], 0.01 * (700 + 800 + 600 + 550 - 50), places=2)
        self.assertAlmostEqual((low[0] + high[0]) / 2, (old_low[0] + old_high[0]) / 2, delta=0.02)
        self.assertEqual((low[1:], high[1:]), (old_low[1:], old_high[1:]))    # same line, height and depth
        found, _ = design_texts(out)
        self.assertEqual((found[0].text, found[0].problem), ("TOLL", ""))     # and can be changed again
        self.assertTrue(any('"LO" is now "TOLL"' in e for e in report.extra), report.extra)
        self.assertTrue(any("wider" in str(w) for w in report.warnings), report.warnings)

    def test_only_the_text_asked_for_changes(self):
        source = self.project("LO", "TO")
        out, _ = self.convert(source, {"LO": "IO"})
        self.assertEqual([t.text for t in design_texts(out)[0]], ["IO", "TO"])
        self.assertEqual(self.bounds(source, "2"), self.bounds(out, "2"))

    def test_longer_text_can_be_made_to_fit(self):
        source = self.project("LO")
        out, report = self.convert(source, {"LO": "TOLL"}, text_fit="shrink")
        (a, b), (c, d) = self.bounds(source), self.bounds(out)
        self.assertAlmostEqual(d[0] - c[0], b[0] - a[0], delta=0.02)
        self.assertLess(d[1] - c[1], b[1] - a[1])
        self.assertFalse(any("wider" in str(w) for w in report.warnings))
        out2, _ = self.convert(source, {"LO": "I"}, text_fit="shrink")     # shorter: never stretched
        self.assertEqual(self.bounds(out2)[1][1], b[1])

    def test_text_as_wide_as_the_old(self):
        # an ornament's name is held up by its two ends: a short one has to reach them too
        source = self.project("LO")
        for new in ("I", "TOLL"):
            out, _ = self.convert(source, {"LO": new}, text_fit="width")
            (a, b), (c, d) = self.bounds(source), self.bounds(out)
            self.assertAlmostEqual(c[0], a[0], delta=0.02)
            self.assertAlmostEqual(d[0], b[0], delta=0.02)

    def test_a_narrower_name_in_a_bigger_object_gives_a_warning(self):
        source = self.project("LO")
        _, report = self.convert(source, {"LO": "I"})
        self.assertFalse(any("touches" in str(w) for w in report.warnings))     # on its own: nothing to touch
        two = self.root / "two.3mf"
        with zipfile.ZipFile(source) as a, zipfile.ZipFile(two, "w") as b:
            for n in a.namelist():
                b.writestr(n, a.read(n).replace(b"</part></object>", b'</part><part id="9" subtype="normal_part"/></object>'))
        _, report = self.convert(two, {"LO": "I"})
        self.assertTrue(any("touches" in str(w) for w in report.warnings), report.warnings)

    def test_the_right_plate_is_changed_when_others_are_left_out(self):
        out, report = self.convert(self.project("LO", "TO"), {"TO": "LL"}, plates=[2])
        self.assertEqual([(t.text, t.plates) for t in design_texts(out)[0]], [("LL", [1])])

    def test_the_picture_is_drawn_again(self):
        source = self.project("LO", plain_plate=True)
        with zipfile.ZipFile(source, "a") as z:
            for n in ("plate_1", "plate_1_small", "plate_2"):
                z.writestr(f"Metadata/{n}.png", b"\x89PNG old")
        out, _ = self.convert(source, {"LO": "TO"})
        with zipfile.ZipFile(out) as z:
            self.assertGreater(len(z.read("Metadata/plate_1.png")), 100)
            self.assertNotEqual(z.read("Metadata/plate_1_small.png"), b"\x89PNG old")
            self.assertEqual(z.read("Metadata/plate_2.png"), b"\x89PNG old")   # nothing changed on it

    def test_a_font_that_isnt_here(self):
        with self.assertRaisesRegex(ConversionError, "Test Block.*choose its font file"):
            self.convert(self.project("LO"), {"LO": "TO"}, font_files={})
        self.assertFalse((self.root / "out.3mf").exists())

    def test_an_installed_font_is_found_by_itself(self):
        (self.root / "installed").mkdir()
        make_font(self.root / "installed" / "x.ttf")
        fonts._installed.cache_clear()
        out, _ = self.convert(self.project("LO"), {"LO": "TO"}, font_files={})
        self.assertEqual(design_texts(out)[0][0].text, "TO")

    def test_the_wrong_font_is_refused(self):
        source = self.project("LO")
        found, models = design_texts(source)
        wide = make_font(self.root / "wide.ttf", wide=1.1)
        # the same outside size, other letters inside it
        filled = make_font(self.root / "filled.ttf", letters={**LETTERS, "O": (800, LETTERS["O"][1][:1])})
        for wrong in (wide, filled):
            self.assertIn("different shape", why_not(found[0], "TO", models, {"Test Block": wrong}))
        self.assertEqual(why_not(found[0], "TO", models, self.files), "")

    def test_letters_the_font_hasnt_got(self):
        with self.assertRaisesRegex(ConversionError, "Test Block has no Z"):
            self.convert(self.project("LO"), {"LO": "ZOO"})

    def test_paint_all_one_colour_is_kept(self):
        out, _ = self.convert(self.project("LO", paint=' paint_color="4"'), {"LO": "I"})
        with zipfile.ZipFile(out) as z:
            body = z.read("3D/3dmodel.model").decode()
        self.assertEqual(body.count("<triangle "), body.count("paint_color="))

    def test_text_that_cant_be_changed_says_why(self):
        for extra, why in (('boldness="20" ', "thicker"), ('skew="0.3" ', "slanted")):
            found, models = design_texts(self.project("LO", extra=extra))
            self.assertIn(why, why_not(found[0], "TO", models, self.files))
        found, models = design_texts(self.project("LO"))
        self.assertIn("empty", why_not(found[0], "  ", models, self.files))

    def test_text_the_slicer_saved_can_be_changed_too(self):
        out, _ = self.convert(self.project("LO"), {})       # as <slic3rpe:text>
        with zipfile.ZipFile(out) as z:
            self.assertIn("<slic3rpe:text", z.read("Metadata/model_settings.config").decode())
        again = self.root / "again.3mf"
        found, _ = design_texts(out)
        settings = {"TARGET": TARGET}
        from dataclasses import replace
        other = replace(settings["TARGET"], machine="Test C5P 0.4 nozzle")
        with zipfile.ZipFile(out) as a, zipfile.ZipFile(again, "w") as b:
            for n in a.namelist():
                b.writestr(n, a.read(n).replace(b"Test C5P 0.4 nozzle", b"Another printer"))
        done = self.root / "done.3mf"
        convert(again, done, other, self.lib, texts={found[0].key: "TOLL"}, font_files=self.files)
        with zipfile.ZipFile(done) as z:
            xml = z.read("Metadata/model_settings.config").decode()
        self.assertIn('text="TOLL"', xml)
        low, high = self.bounds(done)
        fix = [float(v) for v in xml.split('transform="')[1].split('"')[0].split()][9:]
        # the text's origin hasn't moved
        for axis, at in enumerate((0, 0, 0)):
            self.assertAlmostEqual((low[axis] + high[axis]) / 2 - fix[axis], at, delta=0.02)


if __name__ == "__main__":
    unittest.main()
