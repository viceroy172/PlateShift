# SPDX-License-Identifier: AGPL-3.0-or-later
"""What to convert, from what was dropped or named: .3mf projects as they are, every
project in a folder, and the projects in a .zip (a MakerWorld "download all", or
several sent together). A zip's projects are unpacked into a folder beside it named
after it, as unzipping it would, so the converted copies land there too."""

from __future__ import annotations

import zipfile
from pathlib import Path, PurePosixPath

from .integration import is_converted

MAX_PROJECT = 2 * 1024 ** 3   # bigger than any real project: a zip claiming more is refused


class InputError(Exception):
    pass


def _unpack(archive: Path) -> list[Path]:
    try:
        zin = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as exc:
        raise InputError(f"{archive.name} can't be opened as a zip ({exc}).") from None
    with zin:
        members = [i for i in zin.infolist()
                   if not i.is_dir() and i.filename.lower().endswith(".3mf")
                   and not PurePosixPath(i.filename).name.startswith(".")
                   and "__MACOSX" not in i.filename]
        if not members:
            raise InputError(f"{archive.name} has no .3mf projects in it.")
        folder = archive.with_suffix("")
        n = 2
        while folder.exists() and not folder.is_dir():
            folder = archive.with_name(f"{archive.stem} ({n})")
            n += 1
        folder.mkdir(exist_ok=True)
        found = []
        for info in members:
            if info.file_size > MAX_PROJECT:
                raise InputError(f"{info.filename} in {archive.name} is too big to be a project.")
            # only the name: nothing in a zip may write outside its folder
            name = PurePosixPath(info.filename.replace("\\", "/")).name
            target = folder / name
            if not target.exists() or target.stat().st_size != info.file_size:
                with zin.open(info) as src, open(target, "wb") as dst:
                    while chunk := src.read(1 << 20):
                        dst.write(chunk)
            found.append(target)
        return found


def expand(paths, suffixes=()) -> tuple[list[Path], list[str]]:
    """(projects to convert, notes about what was skipped). suffixes: the printers'
    output suffixes, so a folder's converted copies aren't converted again"""
    found, notes, seen = [], [], set()

    def add(p: Path):
        key = p.resolve()
        if key not in seen:
            seen.add(key)
            found.append(p)

    for path in map(Path, paths):
        if path.is_dir():
            projects = sorted((p for p in path.iterdir() if p.is_file() and p.suffix.lower() == ".3mf"),
                              key=lambda p: p.name.lower())
            fresh = [p for p in projects if not is_converted(p, suffixes)]
            if len(fresh) < len(projects):
                notes.append(f"{path.name}: left out {len(projects) - len(fresh)} file(s) PlateShift made")
            if not fresh:
                notes.append(f"{path.name}: no .3mf projects to convert")
            for p in fresh:
                add(p)
        elif path.suffix.lower() == ".zip":
            try:
                for p in _unpack(path):
                    add(p)
            except InputError as exc:
                notes.append(str(exc))
        elif path.suffix.lower() == ".3mf":
            add(path)
        else:
            notes.append(f"{path.name}: not a .3mf project, folder or zip")
    return found, notes
