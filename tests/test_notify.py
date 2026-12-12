# SPDX-License-Identifier: AGPL-3.0-or-later
"""Desktop notifications: one short message, by each system's own means."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from plateshift import notify  # noqa: E402


class NotifyTests(unittest.TestCase):
    def test_each_system_has_its_way(self):
        run = []
        for platform, expect in (("win32", "powershell"), ("darwin", "osascript"), ("linux", "notify-send")):
            run.clear()
            notify.show("Print finished", 'Robot "v2" - C5P', platform=platform,
                        runner=lambda cmd, env=None: run.append((cmd, env)))
            self.assertEqual(len(run), 1, platform)
            command, env = run[0]
            self.assertIn(expect, " ".join(command).lower())
            self.assertIn("Print finished", " ".join(command) + str((env or {}).get("PLATESHIFT_TITLE")))

    def test_quotes_cant_break_out(self):
        run = []
        notify.show("A'b", "c\"d'; rm -rf ~", platform="win32", runner=lambda cmd, env=None: run.append((cmd, env)))
        command, env = run[0]
        # on Windows the words reach PowerShell as environment variables, never in the script
        self.assertFalse(any("rm -rf" in part for part in command))
        self.assertEqual((env["PLATESHIFT_TITLE"], env["PLATESHIFT_TEXT"]), ("A'b", "c\"d'; rm -rf ~"))
        notify.show('x"y', 'z" & do shell script "bad', platform="darwin",
                    runner=lambda cmd, env=None: run.append((cmd, env)))
        # on a Mac they go in as arguments, never into the script itself
        command = run[-1][0]
        scripts = [command[i + 1] for i, a in enumerate(command) if a == "-e"]
        self.assertFalse(any("do shell" in part for part in scripts))
        self.assertEqual(command[-2:], ['x"y', 'z" & do shell script "bad'])

    def test_failure_is_quiet(self):
        def boom(cmd, env=None):
            raise OSError("no such program")
        notify.show("t", "x", platform="linux", runner=boom)   # no exception


if __name__ == "__main__":
    unittest.main()
