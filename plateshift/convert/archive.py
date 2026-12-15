# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading a 3MF project: the zip, its settings and its model files."""

from __future__ import annotations

import json
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from xml.etree import ElementTree as ET

from .. import prusa, units
from .common import MAX_ENTRY_BYTES, MAX_TOTAL_BYTES, PROJECT_SETTINGS, ConversionError

# anything a damaged or unusual file can make the parsing code raise
_PARSE_ERRORS = (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError,
                 ET.ParseError, UnicodeDecodeError, zipfile.BadZipFile, zlib.error,
                 OverflowError, EOFError)


@contextmanager
def _plain_errors(name: str):
    """turn whatever a bad file causes into one ConversionError with a readable message"""
    try:
        yield
    except ConversionError:
        raise
    except OSError as exc:
        raise ConversionError(f"{name}: {exc.strerror or exc}") from exc
    except _PARSE_ERRORS as exc:
        detail = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        raise ConversionError(
            f"{name} couldn't be converted; it looks damaged or unusual "
            f"({type(exc).__name__}: {detail}).") from exc



def _open(source: Path) -> zipfile.ZipFile:
    try:
        zin = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ConversionError(f"{source.name} is not a readable 3MF file ({exc}).") from None
    total = 0
    for info in zin.infolist():
        total += info.file_size
        if info.file_size > MAX_ENTRY_BYTES or total > MAX_TOTAL_BYTES:
            zin.close()
            raise ConversionError(f"{source.name} unpacks to an implausible size; not converting it.")
    if prusa.is_prusa(zin.namelist()):
        # a prusaslicer project (printables): read the bambu-style copy of it instead
        try:
            path, notes = prusa.translated(source, zin)
        except (OSError, ValueError, KeyError, ET.ParseError, zipfile.BadZipFile) as exc:
            raise ConversionError(f"{source.name} is a PrusaSlicer project PlateShift couldn't read ({exc}).") \
                from None
        finally:
            zin.close()
        zin = zipfile.ZipFile(path)
        zin.plateshift_notes = notes  # type: ignore[attr-defined]
    return zin


def _read_project(zin: zipfile.ZipFile, name: str) -> dict:
    if PROJECT_SETTINGS not in set(zin.namelist()):
        raise ConversionError(
            f"{name} has no slicer project settings, so it is a bare model. "
            "Open it in your slicer directly; there is nothing to convert.")
    try:
        settings = json.loads(zin.read(PROJECT_SETTINGS).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ConversionError(f"The project settings in {name} are damaged ({exc}).") from None
    if not isinstance(settings, dict):
        raise ConversionError(f"The project settings in {name} aren't in the expected form.")
    return settings


def _model_entries(zin: zipfile.ZipFile) -> list[str]:
    return [n for n in zin.namelist() if n.startswith("3D/") and n.endswith(".model")]


def _read_models(zin: zipfile.ZipFile) -> dict[str, str]:
    """the project's model files, in millimetres (see units)"""
    return {n: units.to_millimetres(zin.read(n).decode("utf-8", "replace"))[0] for n in _model_entries(zin)}
