# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scratch files: the g-code kept from test slices, so sending it to the printer needn't
slice again, and the copies made for sending. They live in one folder per run of
PlateShift, removed when it closes; folders left by a run that didn't close properly,
or by versions before 0.16.2 (a folder per slice and per send, never removed), are
swept away the next time it starts, once they're a day old: a PlateShift that's open
keeps its folders newer than that while it's used."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

PREFIXES = ("plateshift-session-", "plateshift-gcode-", "plateshift-send-")
MAX_AGE = 86400   # seconds


def new_session(folder: Path | None = None) -> Path:
    return Path(tempfile.mkdtemp(prefix=PREFIXES[0], dir=folder))


def make(session: Path, kind: str) -> Path:
    """a new folder in the session: for one slice's g-code, or one file to send"""
    session.mkdir(parents=True, exist_ok=True)   # swept by another PlateShift? made again
    return Path(tempfile.mkdtemp(prefix=f"{kind}-", dir=session))


def remove(path: Path | None) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)


def _newest(path: Path) -> float:
    """when anything in it last changed"""
    newest = path.stat().st_mtime
    for p in path.rglob("*"):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def sweep(folder: Path | None = None, max_age: float = MAX_AGE) -> int:
    """remove PlateShift's scratch folders older than max_age; how many went. never raises"""
    folder = Path(folder or tempfile.gettempdir())
    gone, cutoff = 0, time.time() - max_age
    try:
        candidates = [p for p in folder.iterdir() if p.name.startswith(PREFIXES) and p.is_dir()]
    except OSError:
        return 0
    for path in candidates:
        try:
            if _newest(path) >= cutoff:
                continue
            shutil.rmtree(path)
            gone += 1
        except OSError:
            shutil.rmtree(path, ignore_errors=True)   # a file still open: the rest goes
    return gone
