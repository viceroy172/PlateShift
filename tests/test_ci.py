from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
PYINSTALLER = "6.22.3"     # the version the released apps are built with
BUILDS = {"windows.yml": "dist/PlateShift.exe", "linux.yml": "PlateShift-x86_64.AppImage",
          "macos.yml": "PlateShift-mac.zip"}


def read(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


class WorkflowTests(unittest.TestCase):
    def test_lint_and_type_checks_run_on_every_push(self):
        text = read("tests.yml")
        self.assertRegex(text, r"pip install[^\n]*ruff==\d+\.\d+\.\d+")
        self.assertRegex(text, r"pip install[^\n]*mypy==\d+\.\d+\.\d+")
        self.assertRegex(text, r"ruff check --isolated --select E4,E7,E9,F plateshift tests tools packaging")
        self.assertRegex(text, r"mypy\b")
        # mypy reads its settings (which modules, how strict) from pyproject
        self.assertIn("[tool.mypy]", (ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_every_app_is_built_with_the_same_pyinstaller(self):
        for name in BUILDS:
            text = read(name)
            installs = re.findall(r"pip install[^\n]*pyinstaller[^\n]*", text, re.IGNORECASE)
            self.assertTrue(installs, name)
            for line in installs:
                self.assertIn(f"pyinstaller=={PYINSTALLER}", line, name)
        self.assertIn(f"pyinstaller=={PYINSTALLER}", (ROOT / "build_exe.bat").read_text(encoding="utf-8"))

    def test_every_app_comes_with_proof_of_where_it_was_built(self):
        # anyone can check a download was built by these workflows from this source
        for name, subject in BUILDS.items():
            text = read(name)
            self.assertIn("uses: actions/attest-build-provenance@", text, name)
            self.assertIn(f"subject-path: {subject}", text, name)
            self.assertIn("id-token: write", text, name)
            self.assertIn("attestations: write", text, name)


if __name__ == "__main__":
    unittest.main()
