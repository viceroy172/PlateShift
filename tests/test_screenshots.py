# SPDX-License-Identifier: AGPL-3.0-or-later
"""the screenshot tool must never run on this computer's own settings, presets or slicer"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    import tkinter  # noqa: F401
    HAVE_TK = True
except ImportError:
    HAVE_TK = False


@unittest.skipUnless(HAVE_TK, "needs Tk")
class StandInTests(unittest.TestCase):
    def test_stand_ins_reach_the_modules_that_use_them(self):
        sys.path.insert(0, str(ROOT / "tools"))
        self.addCleanup(sys.path.remove, str(ROOT / "tools"))
        import screenshots

        from plateshift.ui import app, common
        for module, name in ((common, "_settings_file"), (app, "save_settings"), (app, "open_in"),
                             (app, "user_preset_dirs")):
            with self.subTest(name=name):
                saved = [(m, vars(m)[name]) for n, m in list(sys.modules.items())
                         if n.startswith("plateshift.") and name in vars(m)]
                self.addCleanup(lambda saved=saved, name=name: [setattr(m, name, v) for m, v in saved])
                fake = object()
                screenshots.stand_in(name, fake)
                self.assertIs(vars(module)[name], fake)
        with self.assertRaises(AttributeError):
            screenshots.stand_in("no_such_name", None)


if __name__ == "__main__":
    unittest.main()
