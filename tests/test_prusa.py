from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_prusa import CONFIG, write_prusa_project  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402
from plateshift import paint, prusa  # noqa: E402
from plateshift.convert import analyse, convert  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402


def read(path: Path, name: str) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode("utf-8")


class SettingsTests(unittest.TestCase):
    def test_lists(self):
        self.assertEqual(prusa.split('"Prusament PLA @MK4S";"Generic PETG"'), ["Prusament PLA @MK4S", "Generic PETG"])
        self.assertEqual(prusa.split("0.4,0.6"), ["0.4", "0.6"])
        self.assertEqual(prusa.split("#FF0000;#00FF00"), ["#FF0000", "#00FF00"])
        self.assertEqual(prusa.split(""), [])

    def test_settings_get_orcas_names_and_values(self):
        s = prusa.project_settings(prusa.read_config(CONFIG))
        self.assertEqual(s["filament_settings_id"], ["Prusament PLA @MMU3", "Prusament PETG @MMU3",
                                                     "Prusament PLA @MMU3"])
        self.assertEqual(s["filament_type"], ["PLA", "PETG", "PLA"])
        self.assertEqual(s["nozzle_temperature"], ["215", "240", "215"])
        self.assertEqual(s["printable_area"], ["0x0", "250x0", "250x210", "0x210"])
        self.assertEqual((s["wall_loops"], s["sparse_infill_density"]), ("3", "20%"))
        self.assertEqual(s["sparse_infill_pattern"], "zig-zag")        # rectilinear
        self.assertEqual(s["top_surface_pattern"], "monotonicline")
        self.assertEqual(s["seam_position"], "back")                   # rear
        self.assertEqual(s["support_type"], "tree(auto)")              # organic, automatic
        self.assertEqual(s["enable_support"], "0")
        self.assertEqual(s["ironing_type"], "no ironing")
        self.assertEqual(s["wall_sequence"], "inner wall/outer wall")
        self.assertEqual((s["wipe_tower_x"], s["wipe_tower_y"]), (["170"], ["140"]))
        self.assertEqual(s["initial_layer_print_height"], "0.2")

    def test_colour_is_the_extruders_when_it_has_one(self):
        config = prusa.read_config(CONFIG.replace('; extruder_colour = "";"";""',
                                                  '; extruder_colour = "#123456";"";""'))
        self.assertEqual(prusa.project_settings(config)["filament_colour"], ["#123456", "#00FF00", "#0000FF"])

    def test_line_width_percentages_are_left_out(self):
        config = prusa.read_config(CONFIG.replace("; support_material_contact_distance = 0.2",
                                                  "; brim_separation = 50%"))
        self.assertNotIn("brim_object_gap", prusa.project_settings(config))


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def translate(self, **kw) -> Path:
        src = write_prusa_project(self.tmp / "p.3mf", **kw)
        out = self.tmp / "bambu.3mf"
        with zipfile.ZipFile(src) as z:
            prusa.translate(z, out)
        return out

    def test_parts_become_their_own_meshes(self):
        out = self.translate(paint=paint.encode(3))
        model = read(out, "3D/3dmodel.model")
        self.assertIn("BambuStudio", model)
        self.assertNotIn("slic3rpe:Version3mf", model)
        self.assertNotIn("slic3rpe:mmu_segmentation", model)
        self.assertEqual(model.count('paint_color="'), 12)             # the first part's triangles
        objects = dict(re.findall(r'<object id="(\d+)" type="model">(.*?)</object>', model, re.S))
        # the two parts, each with its own eight corners, then the object made of them
        self.assertEqual([objects[i].count("<vertex") for i in ("1", "2")], [8, 8])
        self.assertIn('<component objectid="1"/><component objectid="2"/>', objects["3"])
        self.assertEqual(max(int(v) for v in re.findall(r'v\d="(\d+)"', objects["2"])), 7)
        self.assertEqual(re.findall(r'<item objectid="(\d+)"', model), ["3", "4", "4"])

    def test_model_settings(self):
        config = read(self.translate(), "Metadata/model_settings.config")
        self.assertIn('<part id="2" subtype="normal_part">', config)
        self.assertIn('<metadata key="wall_loops" value="4"/>', config)   # an object's own setting
        part = config[config.index('<part id="2"'):]
        self.assertIn('<metadata key="extruder" value="2"/>', part[:part.index("</part>")])
        self.assertEqual(config.count("<model_instance>"), 3)
        self.assertIn('<metadata key="instance_id" value="1"/>', config)

    def test_colour_changes_by_height(self):
        xml = read(self.translate(), "Metadata/custom_gcode_per_layer.xml")
        self.assertIn('<layer top_z="5.0" type="2" extruder="3" color="#0000FF"', xml)
        self.assertIn('<mode value="MultiAsSingle"/>', xml)
        self.assertNotIn("custom_gcode", " ".join(zipfile.ZipFile(self.translate(change_at=None)).namelist()))


class BedTests(unittest.TestCase):
    # the test bed is 250 x 210: beds are 97.9 mm apart (0.3 of the diagonal), so
    # 347.9 mm across and 307.9 mm up from one to the next
    def test_beds_are_numbered_as_prusaslicer_does(self):
        beds = prusa.Beds(["0x0", "250x0", "250x210", "0x210"])
        self.assertAlmostEqual(beds.stride[0], 250 + 0.3 * (250 ** 2 + 210 ** 2) ** 0.5)
        self.assertEqual(beds.of(125, 105)[0], 0)
        self.assertEqual(beds.of(125 + beds.stride[0], 105)[0], 1)      # right
        self.assertEqual(beds.of(125, 105 + beds.stride[1])[0], 2)      # behind
        self.assertEqual(beds.of(125 + beds.stride[0], 105 + beds.stride[1])[0], 3)
        self.assertEqual(beds.of(125 + 2 * beds.stride[0], 105)[0], 4)

    def test_each_bed_becomes_a_plate(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        src = write_prusa_project(tmp / "beds.3mf", change_at=None)
        beds = prusa.Beds(["0x0", "250x0", "250x210", "0x210"])
        sx, sy = beds.stride
        with zipfile.ZipFile(src) as z:
            entries = {n: z.read(n) for n in z.namelist()}
        model = entries["3D/3dmodel.model"].decode()
        # the plain object's two copies go to bed 2 (behind) and bed 1 (to the right)
        model = model.replace("0 0 1 60 60 0", f"0 0 1 60 {60 + sy} 0").replace("0 0 1 60 160 0",
                                                                                f"0 0 1 {60 + sx} 160 0")
        entries["3D/3dmodel.model"] = model.encode()
        entries[prusa.CUSTOM_GCODE] = (
            b'<?xml version="1.0" encoding="utf-8"?>\n'
            b'<custom_gcodes_per_print_z bed_idx="0"><code print_z="2" type="0" extruder="1" color="#111111" '
            b'extra="" gcode="M600"/><mode value="SingleExtruder"/></custom_gcodes_per_print_z>\n'
            b'<custom_gcodes_per_print_z bed_idx="2"><code print_z="4" type="1" extruder="1" color="" '
            b'extra="Swap &quot;now&quot;" gcode="M601"/><mode value="SingleExtruder"/></custom_gcodes_per_print_z>\n')
        entries[prusa.WIPE_TOWER] = (
            b'<?xml version="1.0" encoding="utf-8"?>\n'
            b'<wipe_tower_information bed_idx="0" position_x="170" position_y="140" rotation_deg="0"/>\n'
            b'<wipe_tower_information bed_idx="1" position_x="20" position_y="30" rotation_deg="0"/>\n'
            b'<wipe_tower_information bed_idx="2" position_x="200" position_y="10" rotation_deg="0"/>\n')
        with zipfile.ZipFile(src, "w") as z:
            for n, data in entries.items():
                z.writestr(n, data)
        out = tmp / "bambu.3mf"
        with zipfile.ZipFile(src) as z:
            prusa.translate(z, out)

        config = read(out, "Metadata/model_settings.config")
        plates = re.findall(r"<plate>(.*?)</plate>", config, re.S)
        self.assertEqual(len(plates), 3)
        on = [re.findall(r'key="object_id" value="(\d+)"/><metadata key="instance_id" value="(\d+)"', p)
              for p in plates]
        self.assertEqual(on, [[("3", "0")], [("4", "1")], [("4", "0")]])   # bed 0, 1, 2 in order
        # three plates: two columns, plate 2 to the right, plate 3 below plate 1 (orca's layout)
        items = re.findall(r'transform="1 0 0 0 1 0 0 0 1 ([-\d.]+) ([-\d.]+) 0"',
                           read(out, "3D/3dmodel.model"))
        self.assertEqual([(round(float(x)), round(float(y))) for x, y in items],
                         [(100, 100), (60, 60 - 252), (60 + 300, 160)])
        xml = read(out, "Metadata/custom_gcode_per_layer.xml")
        self.assertIn('<plate_info id="1"/>\n<layer top_z="2" type="0"', xml)
        self.assertIn('<plate_info id="3"/>\n<layer top_z="4" type="1" extruder="1" color="" '
                      'extra="Swap &quot;now&quot;"', xml)
        s = json.loads(read(out, "Metadata/project_settings.config"))
        self.assertEqual((s["wipe_tower_x"], s["wipe_tower_y"]), (["170", "20", "200"], ["140", "30", "10"]))


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        cache = self.tmp / "cache"
        patcher = mock.patch.object(prusa, "_cache_dir", lambda: cache)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_prusaslicer_project_converts(self):
        src = write_prusa_project(self.tmp / "Printables.3mf", paint=paint.encode(3))
        plan = analyse(src, TARGET, self.lib)
        self.assertEqual([f.colour for f in plan.filaments], ["#FF0000", "#00FF00", "#0000FF"])
        self.assertTrue(all(f.used for f in plan.filaments))
        out = self.tmp / "out.3mf"
        report = convert(src, out, TARGET, self.lib, plan=plan)
        s = json.loads(read(out, "Metadata/project_settings.config"))
        self.assertEqual(s["printer_settings_id"], TARGET.machine)
        self.assertEqual(s["wall_loops"], "3")                       # the designer's walls kept
        self.assertIn("paint_color", read(out, "3D/3dmodel.model"))
        self.assertIn('extruder="3"', read(out, "Metadata/custom_gcode_per_layer.xml"))
        self.assertEqual(report.warnings, [])
        # the second time comes from the copy made the first time
        self.assertEqual(len(list((self.tmp / "cache").glob("*.3mf"))), 1)
        analyse(src, TARGET, self.lib)
        self.assertEqual(len(list((self.tmp / "cache").glob("*.3mf"))), 1)

    def layered(self, profiles: str, ranges: str | None = None) -> Path:
        """the test project with the plain object first in the build"""
        src = write_prusa_project(self.tmp / "made.3mf")
        out = self.tmp / "Layers.3mf"
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as z:
            for name in zin.namelist():
                data = zin.read(name)
                if name == "3D/3dmodel.model":
                    text = data.decode()
                    first = re.search(r'<item objectid="1"[^>]*/>', text).group(0)
                    text = text.replace(first, "").replace("</build>", first + "</build>")
                    data = text.encode()
                z.writestr(name, data)
            z.writestr(prusa.LAYERS, profiles)
            if ranges:
                z.writestr(prusa.LAYER_RANGES, ranges)
        return out

    def test_variable_layer_heights_come_across(self):
        src = self.layered("object_id=1|0.000000;0.200000;10.000000;0.100000\n"
                           "object_id=2|0.000000;0.300000;10.000000;0.300000\n",
                           '<?xml version="1.0" encoding="utf-8"?>\n<objects>\n <object id="1">\n'
                           '  <range min_z="2" max_z="4">\n   <option opt_key="layer_height">0.1</option>\n'
                           '   <option opt_key="perimeters">5</option>\n'
                           '   <option opt_key="gcode_comments">1</option>\n  </range>\n </object>\n</objects>\n')
        report = convert(src, self.tmp / "out.3mf", TARGET, self.lib)
        self.assertNotIn("layer heights", " ".join(report.warnings))
        # orca numbers objects as the build uses them: the plain one comes first now
        profiles = read(self.tmp / "out.3mf", "Metadata/layer_heights_profile.txt")
        self.assertEqual(profiles, "object_id=1|0.000000;0.300000;10.000000;0.300000\n"
                                   "object_id=2|0.000000;0.200000;10.000000;0.100000\n")
        ranges = read(self.tmp / "out.3mf", "Metadata/layer_config_ranges.xml")
        self.assertIn('<object id="2">', ranges)
        self.assertIn('<range min_z="2" max_z="4">', ranges)
        self.assertIn('<option opt_key="layer_height">0.1</option>', ranges)
        self.assertIn('<option opt_key="wall_loops">5</option>', ranges)
        self.assertNotIn("gcode_comments", ranges)   # nothing orca would choke on


if __name__ == "__main__":
    unittest.main()
