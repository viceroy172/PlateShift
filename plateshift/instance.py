# SPDX-License-Identifier: AGPL-3.0-or-later
"""One PlateShift window at a time.

The first to start holds a lock on a file in the settings folder; the operating system
lets go of it when that window closes, even if it crashes. A second start (Open with on
a 3MF, or the program started again) can't take the lock, so it leaves a request naming
its files in a folder the open window looks in every half second, and ends. If nobody
collects the request (the window was just closing), the second start opens its own
window after all. No network and no sockets: only files."""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import BinaryIO

HANDOVER_WAIT = 5.0   # seconds a second start waits for the open window to collect its files


def _allow_foreground() -> None:
    """windows only lets the program you just started bring a window to the front; this
    passes that on to the open plateshift"""
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(-1)   # any process
        except (AttributeError, OSError):
            pass


class Instance:
    def __init__(self, base: Path):
        self.base = Path(base)
        self.folder = self.base / "handover"
        self._lock: BinaryIO | None = None   # the lock file, held open while this is the window

    def claim(self) -> bool:
        """True if this is the only window: the lock is held until release()"""
        if self._lock is not None:
            return True
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            fh = open(self.base / "window.lock", "a+b")
        except OSError:
            return True   # can't tell: carry on as a window, as before there was a lock
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._lock = fh
        # requests left by starts whose window has gone (a crash): not for this one
        for old in self._requests():
            old.unlink(missing_ok=True)
        try:
            self.folder.mkdir(exist_ok=True)
        except OSError:
            pass
        return True

    def release(self) -> None:
        fh, self._lock = self._lock, None
        if fh is not None:
            fh.close()   # closing the file lets go of the lock

    def hand_over(self, files) -> Path | None:
        """leave the files for the open window (none: just come forward). written whole and
        then named, so the window never reads half a request. None if it couldn't be left"""
        _allow_foreground()
        # named in the order they're made: the clock alone can't tell two apart within its tick
        name = f"request-{time.time_ns():020d}-{time.perf_counter_ns():020d}-{uuid.uuid4().hex[:8]}.json"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            part = self.folder / (name + ".part")
            part.write_text(json.dumps({"files": [str(Path(f)) for f in files]}), encoding="utf-8")
            os.replace(part, self.folder / name)
        except OSError:
            return None
        return self.folder / name

    def delivered(self, request: Path, wait: float | None = None) -> bool:
        """whether the open window collected the request; if it didn't in time it's taken
        back, so a window opening later doesn't act on it"""
        end = time.monotonic() + (HANDOVER_WAIT if wait is None else wait)
        while time.monotonic() < end:
            if not request.exists():
                return True
            time.sleep(0.05)
        try:
            request.unlink()
        except FileNotFoundError:
            return True   # collected just now
        except OSError:
            pass
        return False

    def take(self) -> list[list[Path]]:
        """the files handed over since last asked, oldest first; each request only once"""
        if self._lock is None:
            return []
        found = []
        for path in self._requests():
            try:
                files = json.loads(path.read_text(encoding="utf-8"))["files"]
                found.append([Path(f) for f in files if isinstance(f, str)])
            except (OSError, ValueError, KeyError, TypeError):
                pass   # damaged: dropped
            path.unlink(missing_ok=True)
        return found

    def _requests(self) -> list[Path]:
        try:
            return sorted(self.folder.glob("request-*.json"))
        except OSError:
            return []
