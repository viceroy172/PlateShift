from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import units  # noqa: E402
from plateshift.convert import convert  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

MODEL = ('<model unit="{unit}" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
         '<resources><object id="1" type="model"><mesh><vertices>'
         '<vertex x="0" y="0" z="0"/><vertex x="1.5" y="2" z="0.25"/></vertices></mesh></object>'
         '<object id="2" type="model"><components>'
         '<component objectid="1" transform="2 0 0 0 2 0 0 0 2 1 2 3"/></components></object></resources>'
         '<build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 10 20 0.5"/></build></model>')


class UnitTests(unittest.TestCase):
    def test_millimetres_are_left_alone(self):
        xml = MODEL.format(unit="millimeter")
        self.assertEqual(units.to_millimetres(xml), (xml, None))

    def test_no_unit_means_millimetres(self):
        xml = MODEL.replace(' unit="{unit}"', "")
        self.assertEqual(units.unit_of(xml), "millimeter")
        self.assertEqual(units.to_millimetres(xml), (xml, None))

    def test_centimetres_become_millimetres(self):
        xml, unit = units.to_millimetres(MODEL.format(unit="centimeter"))
        self.assertEqual(unit, "centimeter")
        self.assertIn('unit="millimeter"', xml)
        self.assertIn('<vertex x="15" y="20" z="2.5"/>', xml)
        # only the translation scales; the rotation and scale part stays
        self.assertIn('transform="2 0 0 0 2 0 0 0 2 10 20 30"', xml)
        self.assertIn('transform="1 0 0 0 1 0 0 0 1 100 200 5"', xml)

    def test_inches(self):
        xml, unit = units.to_millimetres(MODEL.format(unit="inch"))
        self.assertEqual(unit, "inch")
        self.assertIn('<vertex x="38.1" y="50.8" z="6.35"/>', xml)

    def test_unknown_unit_is_left_and_reported(self):
        xml = MODEL.format(unit="furlong")
        self.assertEqual(units.to_millimetres(xml), (xml, None))
        self.assertEqual(units.unknown(xml), "furlong")
        self.assertIsNone(units.unknown(MODEL.format(unit="inch")))

    def test_vertices_written_any_way_the_format_allows(self):
        # xml allows attributes in any order, either quote and any spacing, and other
        # attributes beside them: every vertex must scale, or part of the model is the wrong size
        xml = MODEL.format(unit="centimeter").replace(
            '<vertex x="1.5" y="2" z="0.25"/>',
            "<vertex z='0.25'  x=\"1.5\"\n y='2' p:extra=\"keep\" />"
            '<vertex\tx="1" y="1" z="1"></vertex>')
        out, unit = units.to_millimetres(xml)
        self.assertEqual(unit, "centimeter")
        self.assertIn("z='2.5'", out)
        self.assertIn('x="15"', out)
        self.assertIn("y='20'", out)
        self.assertIn('p:extra="keep"', out)            # left as it was
        self.assertIn('<vertex\tx="10" y="10" z="10"></vertex>', out)

    def test_a_vertex_that_cant_be_read_stops_it(self):
        # rather than a model with some parts ten times the size of the rest
        for bad in ('<vertex x="1" y="oops" z="1"/>', '<vertex x="1" y="2"/>'):
            xml = MODEL.format(unit="centimeter").replace('<vertex x="0" y="0" z="0"/>', bad)
            with self.assertRaises(ValueError) as e:
                units.to_millimetres(xml)
            self.assertIn("vertex", str(e.exception))
        # in millimetres nothing is rewritten, so nothing to stop
        xml = MODEL.format(unit="millimeter").replace('<vertex x="0" y="0" z="0"/>', '<vertex x="1" y="2"/>')
        self.assertEqual(units.to_millimetres(xml)[1], None)


class ConvertInOtherUnitsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")

    def project(self, unit: str, size: float, x: float) -> Path:
        src = write_project(self.tmp / f"{unit}.3mf", bambu_settings(), [[(x, x)]], size=size)
        with zipfile.ZipFile(src) as z:
            items = [(i, z.read(i.filename)) for i in z.infolist()]
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
            for info, data in items:
                if info.filename == "3D/3dmodel.model":
                    data = (data.decode("utf-8").replace('unit="millimeter"', f'unit="{unit}"')
                            .replace(" 5\" printable", " 0.5\" printable")).encode("utf-8")
                z.writestr(info, data)
        return src

    def test_a_centimetre_project_converts_in_millimetres(self):
        # a 1 cm cube in the middle of a 25.6 cm bed
        out = self.tmp / "out.3mf"
        report = convert(self.project("centimeter", 1, 12.8), out, TARGET, self.lib)
        with zipfile.ZipFile(out) as z:
            model = z.read("3D/3dmodel.model").decode("utf-8")
        self.assertIn('unit="millimeter"', model)
        self.assertIn('<vertex x="10" y="10" z="10"/>', model)
        self.assertIn("  Converted the model from centimetres to millimetres (same size)", report.lines())
        self.assertEqual([w for w in report.warnings if "fit" in w or "bed" in w], [])

    def test_a_model_too_big_in_centimetres_is_noticed(self):
        # 30 cm doesn't fit a 25.6 cm bed, though "30" would fit as millimetres
        report = convert(self.project("centimeter", 30, 12.8), self.tmp / "big.3mf", TARGET, self.lib)
        self.assertTrue(report.warnings, "a 300 mm cube on a 256 mm bed should warn")


if __name__ == "__main__":
    unittest.main()
