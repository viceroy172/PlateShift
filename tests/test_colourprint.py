from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_colourmatch import CLEAR, GREEN, RED, png, quadrants  # noqa: E402
from test_convert import TARGET, make_profiles  # noqa: E402

from plateshift import cli, colordb, colourmatch, colourprint  # noqa: E402
from plateshift.convert import analyse, convert  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

DB = colordb.load(colordb.DATA / "PLA" / "BambuLab" / "CMYW_008_5L.json")
VERTEX = re.compile(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"/>')
TRIANGLE = re.compile(r'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"')


def meshes(path: Path) -> dict[str, tuple[list, list]]:
    """object id -> (vertices, triangles) of every mesh in the 3mf"""
    found = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if not name.endswith(".model"):
                continue
            xml = z.read(name).decode()
            for m in re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', xml, re.S):
                if "<mesh" in m.group(2):
                    verts = [tuple(map(float, v)) for v in VERTEX.findall(m.group(2))]
                    tris = [tuple(map(int, t)) for t in TRIANGLE.findall(m.group(2))]
                    found[m.group(1)] = (verts, tris)
    return found


def volume(verts, tris) -> float:
    total = 0.0
    for a, b, c in tris:
        (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = verts[a], verts[b], verts[c]
        total += (x1 * (y2 * z3 - y3 * z2) - x2 * (y1 * z3 - y3 * z1) + x3 * (y1 * z2 - y2 * z1)) / 6
    return total


def read(path: Path, name: str) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode()


class SurfaceTests(unittest.TestCase):
    def test_a_solid_block_is_one_box(self):
        cells = {(x, y, z) for x in range(5) for y in range(3) for z in range(2)}
        verts, tris = colourprint.surface(cells)
        self.assertEqual(len(tris), 12)
        self.assertAlmostEqual(volume(verts, tris), 30)

    def test_the_volume_is_the_cells(self):
        # an L with a hole beside it and a cell floating above: faces all point outwards
        cells = {(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (0, 2, 0), (2, 2, 0), (2, 2, 2)}
        verts, tris = colourprint.surface(cells)
        self.assertAlmostEqual(volume(verts, tris), 7)

    def test_every_edge_is_closed(self):
        # each edge used once in each direction, given faces are split where they meet others
        cells = {(x, y, 0) for x in range(4) for y in range(4)} | {(1, 1, 1), (2, 1, 1)}
        verts, tris = colourprint.surface(cells)
        self.assertAlmostEqual(volume(verts, tris), 18)


    def test_same_surface_as_checking_every_cube(self):
        # quicker than looking at every place in the box around the cubes, but the same faces:
        # random stacks like a picture's, against that slow way
        import random
        rng = random.Random(7)
        for _ in range(20):
            cells = {(x, y, z) for x in range(rng.randint(1, 9)) for y in range(rng.randint(1, 9))
                     for z in range(rng.randint(1, 5)) if rng.random() < 0.6}
            self.assertEqual(colourprint.surface(cells), every_cube_surface(cells))

    def test_only_the_cubes_are_looked_at(self):
        # time goes on the cubes there are, not the box around them: two cubes far apart are
        # as quick as two side by side (looking at every place between them took minutes)
        import time
        start = time.perf_counter()
        verts, tris = colourprint.surface({(0, 0, 0), (3000, 3000, 0)})
        self.assertLess(time.perf_counter() - start, 0.5)
        self.assertEqual(len(tris), 24)
        self.assertAlmostEqual(volume(verts, tris), 2)


def every_cube_surface(cells):
    """the surface the slow, sure way: every place in the box around the cubes, every direction"""
    if not cells:
        return [], []
    dims = [max(c[i] for c in cells) + 1 for i in range(3)]
    vertices, index, triangles = [], {}, []

    def vertex(p):
        p = tuple(p)
        if p not in index:
            index[p] = len(vertices)
            vertices.append(p)
        return index[p]
    for d in range(3):
        u, v = (d + 1) % 3, (d + 2) % 3
        size_u, size_v = dims[u], dims[v]
        for layer in range(dims[d] + 1):
            mask = [0] * (size_u * size_v)
            point = [0, 0, 0]
            for j in range(size_v):
                point[v] = j
                for i in range(size_u):
                    point[u] = i
                    point[d] = layer - 1
                    below = layer > 0 and tuple(point) in cells
                    point[d] = layer
                    above = layer < dims[d] and tuple(point) in cells
                    if below != above:
                        mask[j * size_u + i] = 1 if below else -1
            for j in range(size_v):
                i = 0
                while i < size_u:
                    sign = mask[j * size_u + i]
                    if not sign:
                        i += 1
                        continue
                    w = 1
                    while i + w < size_u and mask[j * size_u + i + w] == sign:
                        w += 1
                    h = 1
                    while j + h < size_v and all(mask[(j + h) * size_u + i + k] == sign for k in range(w)):
                        h += 1
                    for jj in range(j, j + h):
                        for k in range(i, i + w):
                            mask[jj * size_u + k] = 0
                    corner = [0, 0, 0]
                    corner[d], corner[u], corner[v] = layer, i, j
                    du, dv = [0, 0, 0], [0, 0, 0]
                    du[u], dv[v] = w, h
                    a = vertex(corner)
                    b = vertex([corner[n] + du[n] for n in range(3)])
                    c = vertex([corner[n] + du[n] + dv[n] for n in range(3)])
                    e = vertex([corner[n] + dv[n] for n in range(3)])
                    triangles += [(a, b, c), (a, c, e)] if sign > 0 else [(a, c, b), (a, e, c)]
                    i += w
    return vertices, triangles


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def recipe_map(self):
        # 3 x 2: every channel on top somewhere, one hole
        r = [(0, 0, 0, 0, 0), (1, 1, 1, 1, 1), (2, 2, 2, 2, 2),
             (3, 3, 3, 3, 3), (3, 2, 1, 0, 1), None]
        return colourmatch.RecipeMap(3, 2, r, [(50, 0, 0) if x else None for x in r])

    def test_the_same_built_on_several_cores(self):
        # each part worked out in its own process: the very same project as one process makes
        import random
        rng = random.Random(5)
        recipes = [None if rng.random() < 0.1 else tuple(rng.randrange(4) for _ in range(5)) for _ in range(30 * 20)]
        rmap = colourmatch.RecipeMap(30, 20, recipes, [(50, 0, 0) if r else None for r in recipes])
        one = colourprint.build(rmap, DB, self.tmp / "one.3mf", workers=1)
        several = colourprint.build(rmap, DB, self.tmp / "several.3mf", workers=3)
        with zipfile.ZipFile(one) as a, zipfile.ZipFile(several) as b:
            self.assertEqual(a.namelist(), b.namelist())
            for name in a.namelist():
                self.assertEqual(a.read(name), b.read(name), name)

    def test_one_part_per_filament_and_a_base(self):
        out = colourprint.build(self.recipe_map(), DB, self.tmp / "p.3mf", pixel=1.0, name="Test")
        found = meshes(out)
        self.assertEqual(len(found), 5)       # white, yellow, magenta, cyan and the base
        settings = read(out, "Metadata/model_settings.config")
        extruders = [int(e) for e in re.findall(r'<part id="\d+"[^>]*>.*?key="extruder" value="(\d+)"',
                                                settings, re.S)]
        self.assertEqual(sorted(extruders), [1, 1, 2, 3, 4])   # base and white both white
        names = re.findall(r'<part id="\d+"[^>]*>\s*<metadata key="name" value="([^"]+)"', settings)
        self.assertIn("Base", names[0] if names[0].startswith("Base") else " ".join(names))

    def test_the_stack_and_its_size(self):
        out = colourprint.build(self.recipe_map(), DB, self.tmp / "p.3mf", pixel=1.0)
        found = meshes(out)
        zs = [v[2] for verts, _ in found.values() for v in verts]
        xs = [v[0] for verts, _ in found.values() for v in verts]
        ys = [v[1] for verts, _ in found.values() for v in verts]
        self.assertAlmostEqual(min(zs), 0)
        self.assertAlmostEqual(max(zs), 15 * 0.08, places=5)  # 10 base + 5 colour layers
        self.assertAlmostEqual(max(xs) - min(xs), 3)
        self.assertAlmostEqual(max(ys) - min(ys), 2)
        # every pixel but the hole is printed, all the way up
        total = sum(volume(v, t) for v, t in found.values())
        self.assertAlmostEqual(total, 5 * 1.0 * 15 * 0.08, places=4)

    def test_the_top_layer_is_the_recipes_first(self):
        out = colourprint.build(self.recipe_map(), DB, self.tmp / "p.3mf", pixel=1.0)
        settings = read(out, "Metadata/model_settings.config")
        parts = re.findall(r'<part id="(\d+)"[^>]*>\s*<metadata key="name" value="([^"]+)"', settings)
        by_name = {name.split(" ")[0]: pid for pid, name in parts}
        found = meshes(out)
        every = [v for verts, _ in found.values() for v in verts]
        left, front = min(v[0] for v in every), min(v[1] for v in every)
        found = {k: ([(x - left, y - front, z) for x, y, z in verts], tris) for k, (verts, tris) in found.items()}
        # pixel (3,2,1,0,1) at x 1..2, y: row 1 of 2 from the top of the picture -> y 0..1
        # its top layer is Cyan (3): cyan reaches the top there
        cyan = found[by_name["Cyan"]][0]
        top = 15 * 0.08
        self.assertTrue(any(abs(z - top) < 1e-6 and 1 <= x <= 2 and 0 <= y <= 1 for x, y, z in cyan))
        # the picture's first row is at the back: the white pixel (0,0) has white on top at y 1..2
        white = found[by_name["White"]][0]
        self.assertTrue(any(abs(z - top) < 1e-6 and x <= 1 and y >= 1 for x, y, z in white))

    def test_settings_for_thin_layers(self):
        out = colourprint.build(self.recipe_map(), DB, self.tmp / "p.3mf", pixel=1.0)
        settings = json.loads(read(out, "Metadata/project_settings.config"))
        self.assertEqual(settings["layer_height"], "0.08")
        self.assertEqual(settings["initial_layer_print_height"], "0.2")
        self.assertEqual(settings["filament_colour"], [c.hex for c in DB.channels])
        self.assertEqual(settings["filament_type"], ["PLA"] * 4)
        # the base prints in 0.2 mm layers up to where the colours start, so they line up
        ranges = read(out, "Metadata/layer_config_ranges.xml")
        self.assertRegex(ranges, r'<range min_z="0" max_z="0.8">')
        self.assertIn('<option opt_key="layer_height">0.2</option>', ranges)

    def test_holes_are_left_out(self):
        rmap = colourmatch.RecipeMap(2, 1, [(1,) * 5, None], [(80, 0, 80), None])
        out = colourprint.build(rmap, DB, self.tmp / "p.3mf", pixel=1.0)
        found = meshes(out)
        xs = [v[0] for verts, _ in found.values() for v in verts]
        self.assertAlmostEqual(max(xs) - min(xs), 1)
        self.assertEqual(len(found), 2)      # yellow and the base: nothing else is used

    def test_built_for_the_order_filaments_are_loaded(self):
        rybw = colordb.load(colordb.find("rybw", "BambuLab"))            # White, Yellow, Red, Blue
        heads = colourprint.heads_for(rybw, ["white", "red", "yellow", "blue"])
        self.assertEqual(heads, [1, 3, 2, 4])                            # yellow on 3, red on 2
        rmap = colourmatch.RecipeMap(2, 1, [(1,) * 5, (2,) * 5], [(80, 0, 80), (50, 60, 40)])
        out = colourprint.build(rmap, rybw, self.tmp / "p.3mf", pixel=1.0, heads=heads)
        settings = json.loads(read(out, "Metadata/project_settings.config"))
        by_head = [c.hex for c in rybw.channels]
        self.assertEqual(settings["filament_colour"], [by_head[0], by_head[2], by_head[1], by_head[3]])
        model = read(out, "Metadata/model_settings.config")
        parts = dict(re.findall(r'<metadata key="name" value="(\w+)[^"]*"/>\s*<metadata key="extruder" value="(\d)"',
                                model))
        self.assertEqual((parts["Yellow"], parts["Red"], parts["Base"]), ("3", "2", "1"))

    def test_loaded_colours_must_cover_the_palette(self):
        rybw = colordb.load(colordb.find("rybw", "BambuLab"))
        with self.assertRaises(colourprint.ColourPrintError) as e:
            colourprint.heads_for(rybw, ["white", "red", "yellow", "cyan"])
        self.assertIn("Blue", str(e.exception))
        with self.assertRaises(colourprint.ColourPrintError):
            colourprint.heads_for(rybw, ["white", "red"])                # too few
        # names as people write them
        self.assertEqual(colourprint.heads_for(rybw, [" White", "RED ", "yellow", "Blue"]), [1, 3, 2, 4])

    def test_needs_a_filament_per_colour(self):
        colourprint.check_printer(TARGET, DB)
        one = dataclasses.replace(TARGET, toolheads=1, label="Single")
        with self.assertRaises(colourprint.ColourPrintError) as e:
            colourprint.check_printer(one, DB)
        self.assertIn("4", str(e.exception))
        self.assertIn("Single", str(e.exception))

    def test_converts_for_a_four_toolhead_printer(self):
        lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        src = colourprint.build(self.recipe_map(), DB, self.tmp / "p.3mf", pixel=1.0)
        plan = analyse(src, TARGET, lib)
        self.assertEqual([f.index for f in plan.filaments if f.used], [1, 2, 3, 4])
        out = self.tmp / "out.3mf"
        convert(src, out, TARGET, lib)
        settings = json.loads(read(out, "Metadata/project_settings.config"))
        self.assertEqual([c.upper() for c in settings["filament_colour"][:4]], [c.hex for c in DB.channels])
        self.assertEqual(settings["layer_height"], "0.08")
        self.assertEqual(len(meshes(out)), 5)
        self.assertIn("layer_config_ranges.xml", " ".join(zipfile.ZipFile(out).namelist()))


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor")
        self.target = TARGET
        saved = cli._library
        cli._library = lambda target, profiles: (self.target, lib)
        self.addCleanup(setattr, cli, "_library", saved)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_a_picture_to_a_printable_project(self):
        image = png(self.tmp / "pic.png", quadrants())
        out = self.tmp / "done.3mf"
        code, text, err = self.run_cli("colourprint", str(image), "--db", "cmyw", "--width-mm", "8",
                                       "--pixel-mm", "1", "-o", str(out))
        self.assertEqual(code, 0, err)
        self.assertTrue(out.exists())
        self.assertIn("White", text)       # what to load where
        xs = [v[0] for verts, _ in meshes(out).values() for v in verts]
        self.assertAlmostEqual(max(xs) - min(xs), 8)

    def test_default_name_beside_the_picture(self):
        image = png(self.tmp / "pic.png", [[RED, GREEN], [GREEN, CLEAR]])
        code, _, err = self.run_cli("colourprint", str(image), "--db", "rybw", "--brand", "Elegoo",
                                    "--width-mm", "2", "--pixel-mm", "1", "--dither")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.tmp / "pic - colour print - T.3mf").exists())

    def test_loaded_order_on_the_command_line(self):
        image = png(self.tmp / "pic.png", quadrants())
        out = self.tmp / "loaded.3mf"
        code, text, err = self.run_cli("colourprint", str(image), "--db", "rybw", "--width-mm", "4",
                                       "--pixel-mm", "1", "--loaded", "white,red,yellow,blue", "-o", str(out))
        self.assertEqual(code, 0, err)
        self.assertIn("toolhead 2: Red", text)
        self.assertIn("toolhead 3: Yellow", text)
        code, _, err = self.run_cli("colourprint", str(image), "--db", "rybw", "--loaded", "white,red,green,blue",
                                    "--width-mm", "4", "--pixel-mm", "1")
        self.assertEqual(code, 2)
        self.assertIn("Yellow", err)

    def test_refused_without_enough_filaments(self):
        self.target = dataclasses.replace(TARGET, toolheads=1, label="Single")
        image = png(self.tmp / "pic.png", quadrants())
        code, _, err = self.run_cli("colourprint", str(image), "--width-mm", "4", "--pixel-mm", "1")
        self.assertEqual(code, 2)
        self.assertIn("4 filaments", err)

    def test_mistakes_are_explained(self):
        image = png(self.tmp / "pic.png", quadrants())
        code, _, err = self.run_cli("colourprint", str(image), "--db", "cmyw", "--brand", "Nobody")
        self.assertEqual(code, 2)
        self.assertIn("BambuLab", err)
        code, _, err = self.run_cli("colourprint", str(self.tmp / "missing.png"))
        self.assertEqual(code, 2)
        self.assertIn("missing.png", err)


if __name__ == "__main__":
    unittest.main()
