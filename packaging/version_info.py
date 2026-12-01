# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write the windows file details (name, version) for PyInstaller's --version-file.

code signing wants the product name and version in the exe, the same in every build.
usage: python packaging/version_info.py build/version_info.txt"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import __version__  # noqa: E402

TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'PlateShift contributors'),
      StringStruct('FileDescription', 'PlateShift'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'PlateShift'),
      StringStruct('LegalCopyright', 'AGPL-3.0-or-later'),
      StringStruct('OriginalFilename', 'PlateShift.exe'),
      StringStruct('ProductName', 'PlateShift'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def main(out: str) -> None:
    parts = [int(p) for p in __version__.split(".") if p.isdigit()][:4]
    numbers = tuple(parts + [0] * (4 - len(parts)))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(TEMPLATE.format(numbers=numbers, version=__version__), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "build/version_info.txt")
