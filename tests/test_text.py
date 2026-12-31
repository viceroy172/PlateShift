from __future__ import annotations

import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift.convert import convert  # noqa: E402
from plateshift.convert.text import editable  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

INFO = {"text": "Victoria", "font_name": "Pacifico", "font_version": "2.5", "style_name": "Recommend",
        "boldness": "0", "skew": "0", "font_index": "-1", "font_size": "10", "thickness": "2",
        "embeded_depth": "0", "rotate_angle": "0", "text_gap": "0", "bold": "0", "italic": "0",
        "surface_type": "0", "hit_mesh": "-1", "hit_position": "0 0 0", "hit_normal": "0 0 0"}


def box(low, high) -> str:
    corners = [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])]
    return ("<mesh><vertices>" + "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in corners)
            + '</vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh>')


def info(**changes) -> str:
    return "<text_info " + " ".join(f'{k}="{v}"' for k, v in {**INFO, **changes}.items()) + " />"


def project(tag: str, low=(-16, -5, -0.015), high=(18, 4, 1.985), subtype="normal_part"):
    """(models, model settings) of an object with a plate and one text part"""
    models = {
        "3D/3dmodel.model":
            '<model><resources><object id="3" type="model"><components>'
            '<component p:path="/3D/Objects/object_1.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
            '<component p:path="/3D/Objects/object_1.model" objectid="2" transform="2 0 0 0 2 0 0 0 1 5 5 3"/>'
            '</components></object></resources></model>',
        "3D/Objects/object_1.model":
            f'<model><resources><object id="1" type="model">{box((0, 0, 0), (50, 20, 3))}</object>'
            f'<object id="2" type="model">{box(low, high)}</object></resources></model>'}
    settings = ('<config>\n  <object id="3">\n    <part id="1" subtype="normal_part">\n'
                '      <metadata key="name" value="plate"/>\n    </part>\n'
                f'    <part id="2" subtype="{subtype}">\n      <metadata key="name" value="text_shape"/>\n'
                f'      {tag}\n    </part>\n  </object>\n</config>\n')
    return models, settings


def written(xml: str) -> dict:
    """the attributes of the one text the slicer will read"""
    root = ET.fromstring(xml.replace("slic3rpe:", ""))
    found = root.findall(".//part/text")
    assert len(found) == 1, xml
    return dict(found[0].attrib)


def origin(attributes: dict, low, high) -> list[float]:
    """where the slicer puts the new text's origin, in the old mesh's own coordinates: it
    centres the mesh when loading and undoes `transform` before replacing it"""
    fix = [float(v) for v in attributes["transform"].split()]
    assert fix[:9] == [1, 0, 0, 0, 1, 0, 0, 0, 1]
    return [round((a + b) / 2 - t, 3) for a, b, t in zip(low, high, fix[9:], strict=True)]


class TextTests(unittest.TestCase):
    def change(self, tag, **kw):
        models, settings = project(tag, **kw)
        return editable(models, settings)

    def test_bambu_text_becomes_text_the_other_slicers_can_edit(self):
        xml, found = self.change(info(font_size="11.9", text_gap="3", line_gap="-20", horizontal="left",
                                      vertical="top"))
        self.assertNotIn("text_info", xml)
        a = written(xml)
        self.assertEqual((a["text"], a["face_name"], a["line_height"]), ("Victoria", "Pacifico", "11.9"))
        self.assertEqual((a["char_gap"], a["line_gap"], a["horizontal"], a["vertical"]),
                         ("3", "-20", "left", "top"))
        self.assertEqual(float(a["depth"]), 2)
        self.assertNotIn("use_surface", a)
        self.assertNotIn("per_glyph", a)
        self.assertEqual([(t.text, t.font) for t in found.texts], [("Victoria", "Pacifico")])

    def test_it_stays_inside_its_own_part(self):
        xml, _ = self.change(info())
        part = re.search(r'<part id="2".*?</part>', xml, re.DOTALL).group(0)
        self.assertIn("<slic3rpe:text ", part)
        self.assertIn('value="text_shape"', part)

    def test_a_changed_text_lands_where_the_old_one_was(self):
        low, high = (-16, -5, -0.015), (18, 4, 1.985)
        xml, _ = self.change(info(), low=low, high=high)
        self.assertEqual(origin(written(xml), low, high), [1, 0, 0])

    def test_left_and_right_aligned_text_keeps_its_edge(self):
        low, high = (-16, -5, -0.015), (18, 4, 1.985)
        for side, x in (("left", -16), ("right", 18)):
            xml, _ = self.change(info(horizontal=side), low=low, high=high)
            self.assertEqual(origin(written(xml), low, high), [x, 0, 0], side)

    def test_sunk_text_keeps_its_full_depth_and_its_place(self):
        low, high = (-16, -5, -0.515), (18, 4, 1.985)
        xml, _ = self.change(info(embeded_depth="0.5"), low=low, high=high)
        a = written(xml)
        self.assertEqual(float(a["depth"]), 2.5)
        self.assertEqual(origin(a, low, high), [1, 0, -0.5])

    def test_cut_out_text_goes_down_from_the_surface(self):
        low, high = (-16, -5, -1.985), (18, 4, 0.015)
        xml, _ = self.change(info(), low=low, high=high, subtype="negative_part")
        self.assertEqual(origin(written(xml), low, high), [1, 0, 0])

    def test_text_that_follows_a_surface(self):
        # bent round a cylinder: the mesh is deeper than the letters are
        low, high = (-16, -5, -9), (18, 4, 1.985)
        for kind, attribute in (("1", "per_glyph"), ("2", "per_glyph"), ("3", "use_surface")):
            xml, _ = self.change(info(surface_type=kind), low=low, high=high)
            a = written(xml)
            self.assertEqual(a[attribute], "1", kind)
            self.assertEqual(origin(a, low, high), [0, 0, 0], kind)

    def test_bold_and_italic(self):
        a = written(self.change(info(bold="1", italic="1", boldness="12.5", skew="0.2"))[0])
        self.assertEqual((a["weight"], a["style"], a["boldness"], a["skew"]), ("bold", "italic", "12.5", "0.2"))
        plain = written(self.change(info())[0])
        self.assertFalse({"weight", "style", "boldness", "skew"} & set(plain))

    def test_special_characters_survive(self):
        # bambu studio itself wrote the bare & of "&Matchmaker", which no xml reader takes
        xml, found = self.change(info(text="Tom &amp; &quot;Jo&quot;&#10;&lt;3 Zoë", font_name="&Matchmaker"))
        a = written(xml)
        self.assertEqual(a["text"], 'Tom & "Jo"\n<3 Zoë')
        self.assertEqual(a["face_name"], "&Matchmaker")
        self.assertEqual(found.texts[0].text, 'Tom & "Jo"\n<3 Zoë')

    def test_old_flat_text_is_centred_on_the_old_one(self):
        old = {"font_version": "", "surface_text": "0", "keep_horizontal": "0"}
        low, high = (100, 50, 7), (134, 59, 9)
        a = written(self.change(info(**old), low=low, high=high)[0])
        self.assertEqual(origin(a, low, high), [117, 54.5, 7.015])
        self.assertAlmostEqual(float(a["line_height"]), 9.3)   # what bambu studio makes of an old size

    def test_old_bent_text_is_left_alone_and_reported(self):
        tag = info(font_version="1.1", surface_text="1", keep_horizontal="0")
        xml, found = self.change(tag, low=(0, 0, 0), high=(30, 30, 30))
        self.assertNotIn("slic3rpe:text", xml)
        self.assertEqual((found.texts, found.left), ([], ["Victoria"]))

    def test_damaged_text_never_stops_a_conversion(self):
        for tag in (info(font_size="big"), info(thickness="nan"), info(font_size="0"), "<text_info />"):
            xml, found = self.change(tag)
            self.assertNotIn("slic3rpe:text", xml, tag)
            self.assertEqual(found.texts, [], tag)
        models, settings = project(info())
        del models["3D/Objects/object_1.model"]
        self.assertEqual(editable(models, settings)[1].texts, [])

    def test_svg_shapes_get_the_name_the_other_slicers_know(self):
        shape = ('<BambuStudioShape filepath="logo.svg" filepath3mf="/3D/logo.svg" scale="1e-05" depth="2" '
                 'transform="1 0 0 0 1 0 0 0 1 0 0 1" />')
        xml, found = self.change(shape)
        self.assertIn(shape.replace("BambuStudioShape", "slic3rpe:shape"), xml)
        self.assertNotIn("BambuStudioShape", xml)
        self.assertEqual(found.shapes, 1)

    def test_nothing_to_do_changes_nothing(self):
        models, settings = project("")
        self.assertEqual(editable(models, settings)[0], settings)


class ConvertTextTests(unittest.TestCase):
    def convert(self, *tags: str, plates=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        lib = ProfileLibrary(make_profiles(root / "profiles"), "Testvendor")
        source = write_project(root / "name.3mf", bambu_settings(), [[(50, 50)] for _ in tags])
        # the cubes become text: 10 mm "letters" of the same depth
        rewritten = root / "text.3mf"
        with zipfile.ZipFile(source) as a, zipfile.ZipFile(rewritten, "w") as b:
            for name in a.namelist():
                data = a.read(name).decode()
                if name == "Metadata/model_settings.config":
                    for i, tag in enumerate(tags, start=1):
                        data = re.sub(rf'(<object id="{i}">.*?)</object>',
                                      lambda m, i=i, tag=tag: f'{m.group(1)}<part id="{i}" subtype="normal_part">'
                                                              f'{tag}</part></object>', data, count=1)
                b.writestr(name, data)
        out = root / "out.3mf"
        report = convert(rewritten, out, TARGET, lib, plates=plates)
        with zipfile.ZipFile(out) as z:
            return z.read("Metadata/model_settings.config").decode(), report

    def test_a_converted_project_keeps_its_text_editable(self):
        xml, report = self.convert(info(thickness="10"))
        self.assertEqual(written(xml)["text"], "Victoria")
        text = "\n".join(report.lines() + report.extra)
        self.assertIn("Victoria", text)
        self.assertIn("Pacifico", text)

    def test_only_the_kept_plates_are_reported(self):
        xml, report = self.convert(info(thickness="10"), info(thickness="10", text="Emma"), plates=[2])
        self.assertEqual(written(xml)["text"], "Emma")
        self.assertNotIn("Victoria", "\n".join(report.extra))

    def test_text_that_cant_be_carried_over_gives_a_warning(self):
        _, report = self.convert(info(font_version="1.0", surface_text="1", thickness="2"))
        self.assertTrue(any("Victoria" in str(w) for w in report.warnings), report.warnings)

    def test_a_project_saved_by_orcaslicer_converts_too(self):
        # orcaslicer and flash studio never declare the slic3rpe prefix they write
        tag = '<slic3rpe:shape scale="1" depth="2" />\n<slic3rpe:text text="Emma" face_name="Arial" />'
        xml, _ = self.convert(tag)
        self.assertIn(tag, xml)

    def test_a_bare_ampersand_is_repaired(self):
        # bambu studio and orcaslicer both write one in a font's name, then can't read it back
        for tag in (info(font_name="&Matchmaker", thickness="10"),
                    '<slic3rpe:text text="A &amp; B&#10;C" face_name="&Matchmaker" />'):
            xml, _ = self.convert(tag, tag, plates=[1])
            self.assertEqual(written(xml)["face_name"], "&Matchmaker")
        self.assertEqual(written(xml)["text"], "A & B\nC")


if __name__ == "__main__":
    unittest.main()
