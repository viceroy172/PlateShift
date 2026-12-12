from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import inputs  # noqa: E402


class ExpandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def touch(self, name: str, data: bytes = b"x") -> Path:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_projects_pass_straight_through(self):
        a = self.touch("a.3mf")
        self.assertEqual(inputs.expand([a]), ([a], []))

    def test_a_folder_gives_its_projects_but_not_converted_copies(self):
        b = self.touch("in/b.3mf")
        a = self.touch("in/A.3mf")
        self.touch("in/A - C5P.3mf")
        self.touch("in/notes.txt")
        found, notes = inputs.expand([self.tmp / "in"], ["C5P"])
        self.assertEqual(found, [a, b])
        self.assertEqual(notes, ["in: left out 1 file(s) PlateShift made"])

    def test_a_zip_is_unpacked_beside_itself(self):
        archive = self.tmp / "Bundle.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("models/Cat.3mf", b"cat")
            z.writestr("Dog.3mf", b"dog")
            z.writestr("readme.txt", b"hi")
            z.writestr("__MACOSX/._Dog.3mf", b"junk")
            z.writestr("../../escape.3mf", b"bad")
        found, notes = inputs.expand([archive])
        folder = self.tmp / "Bundle"
        self.assertEqual(sorted(p.name for p in found), ["Cat.3mf", "Dog.3mf", "escape.3mf"])
        self.assertTrue(all(p.parent == folder for p in found))
        self.assertEqual((folder / "Cat.3mf").read_bytes(), b"cat")
        self.assertFalse((self.tmp.parent / "escape.3mf").exists())
        self.assertEqual(notes, [])
        # again: the same files, not copies
        again, _ = inputs.expand([archive])
        self.assertEqual(sorted(again), sorted(found))

    def test_bad_inputs_are_explained(self):
        empty = self.tmp / "empty.zip"
        with zipfile.ZipFile(empty, "w") as z:
            z.writestr("a.txt", b"")
        broken = self.touch("broken.zip", b"not a zip")
        other = self.touch("model.stl")
        found, notes = inputs.expand([empty, broken, other])
        self.assertEqual(found, [])
        self.assertEqual(notes[0], "empty.zip has no .3mf projects in it.")
        self.assertTrue(notes[1].startswith("broken.zip can't be opened as a zip"))
        self.assertEqual(notes[2], "model.stl: not a .3mf project, folder or zip")

    def test_the_same_project_twice_is_converted_once(self):
        a = self.touch("a.3mf")
        found, _ = inputs.expand([a, self.tmp, a], ["C5P"])
        self.assertEqual(found, [a])


if __name__ == "__main__":
    unittest.main()
