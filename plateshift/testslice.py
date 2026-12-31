# SPDX-License-Identifier: AGPL-3.0-or-later
"""Slice a converted project with Flash Studio's command line to prove it works."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import thumbnails
from .slicers import outside_env


@dataclass
class SliceResult:
    ok: bool
    plates: int = 0
    seconds: int = 0
    grams: float = 0.0
    error: str = ""
    gcode: list = field(default_factory=list)   # the g-code files kept, one per plate
    grams_each: list[float] = field(default_factory=list)   # per filament, all plates together

    def line(self) -> str:
        if not self.ok:
            return f"Test slice failed: {self.error}"
        h, m = divmod(self.seconds // 60, 60)
        time = f"{h} h {m} min" if h else f"{m} min"
        plates = f", {self.plates} plates" if self.plates > 1 else ""
        return f"Test slice OK: {time}, {self.grams:.0f} g{plates}"


_TIME = re.compile(r"^; estimated printing time \(normal mode\) = (.+)$")
_GRAMS = re.compile(r"^; total filament used \[g\] = ([\d.]+)")
_EACH = re.compile(r"^; filament used \[g\] = (.+)$")


def stamp(project: Path) -> tuple[int, int] | None:
    """the project file's size and time: when they've changed since a slice, its g-code is
    out of date (the project was opened in the slicer, changed and saved). None if it's gone"""
    try:
        info = Path(project).stat()
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _seconds(text: str) -> int:
    total = 0
    for value, unit in re.findall(r"(\d+)([dhms])", text):
        total += int(value) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return total


def run(slicer, project: Path, timeout: int = 900, keep: Path | None = None, stop=None) -> SliceResult:
    """slicer: a slicers.Slicer, or the path of a slicer's program. keep: a folder to
    keep the g-code in (plate_1.gcode…), for sending to a printer. stop: a
    threading.Event; set, the slicer is ended at once ("stopped"). never raises"""
    try:
        return _run(slicer, project, timeout, keep, stop)
    except Exception as exc:
        return SliceResult(False, error=f"{type(exc).__name__}: {exc}")


def _run(slicer, project: Path, timeout: int, keep: Path | None = None, stop=None) -> SliceResult:
    command = slicer.command if hasattr(slicer, "command") else (lambda *a: [str(slicer), *a])
    # flatpak apps can't see the system /tmp, so on linux work under ~/.cache
    base = None
    if sys.platform != "win32":
        base = Path.home() / ".cache" / "plateshift"
        base.mkdir(parents=True, exist_ok=True)
    # a slicer child process can still hold its log open after a timeout
    with tempfile.TemporaryDirectory(prefix="plateshift-", dir=base, ignore_cleanup_errors=True) as out:
        how: dict = {"cwd": out, "env": outside_env()}   # cwd: the slicer drops a log file wherever it's started
        if sys.platform == "win32":
            how["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            how["start_new_session"] = True   # a group of its own: stopping ends its helpers too
        try:
            proc = subprocess.Popen(command("--slice", "0", "--outputdir", out, str(Path(project).resolve())),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                    **how)
        except OSError as exc:
            return SliceResult(False, error=str(exc))
        end = time.monotonic() + timeout
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.25)   # asked again, nothing is lost
                break
            except subprocess.TimeoutExpired:
                stopped = stop is not None and stop.is_set()
                if stopped or time.monotonic() > end:
                    _end(proc)
                    return SliceResult(False, error="stopped" if stopped else f"gave up after {timeout // 60} minutes")
        files = sorted(Path(out).glob("*.gcode"))
        if _crashed(proc.returncode):
            return SliceResult(False, error=f"{getattr(slicer, 'label', 'the slicer')} crashed while slicing it")
        if proc.returncode != 0 or not files:
            # orca writes the reason for refusing a plate to this log, not its output
            log = Path(out) / "00000.log"
            reason = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
            return SliceResult(False, error=_why(reason + "\n" + stdout + stderr))
        result = SliceResult(True, plates=len(files))
        if keep is not None:
            keep = Path(keep)
            keep.mkdir(parents=True, exist_ok=True)
            for f in files:
                target = keep / f.name
                shutil.copyfile(f, target)
                # the printer's screen shows these; the cli slicers leave them out
                thumbnails.add(target, project)
                result.gcode.append(target)
        for f in files:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if (m := _TIME.match(line)):
                        result.seconds += _seconds(m.group(1))
                    elif (m := _GRAMS.match(line)):
                        result.grams += float(m.group(1))
                    elif (m := _EACH.match(line)):
                        _add(result.grams_each, m.group(1))
        return result


def _crashed(code: int) -> bool:
    """whether a program was ended by a fault (an access violation, say) and didn't stop by itself"""
    if sys.platform == "win32":
        return 0xC0000000 <= code & 0xFFFFFFFF < 0xD0000000   # orca's own error codes are small negatives
    return -code in (signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL, signal.SIGFPE)


def _end(proc: subprocess.Popen) -> None:
    """end the slicer and whatever it started (its own helper processes)"""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=10)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def _running(pid: int) -> bool:
    """whether a process is still there"""
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)   # query, and wait on it
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102   # timed out waiting: still running
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _add(totals: list[float], text: str) -> None:
    for i, part in enumerate(text.split(",")):
        try:
            grams = float(part)
        except ValueError:
            continue
        if i >= len(totals):
            totals.extend([0.0] * (i + 1 - len(totals)))
        totals[i] += grams


# lines with "error" in them that aren't the reason a slice failed
_NOISE = ("opengl", "glfw", "glad", "placeable", "lost branch", "ff_crash_trace", "found slicing or export error",
          "cli::run found error")
# errors it carries on after: only the reason when there's no other
_GRUMBLES = ("voronoi",)
# reasons orca gives without calling them errors
_REFUSALS = ("cannot be printed",)


def _why(log: str) -> str:
    lines = [text.strip() for text in log.splitlines() if text.strip()]
    grumble = ""
    for i, line in enumerate(lines):
        lower = line.lower()
        if any(w in lower for w in ("error", "conflict", *_REFUSALS)) and not any(n in lower for n in _NOISE):
            text = re.sub(r"^(\[[^\]]*\]\s*\[[^\]]*\]\s*)?\[\w+\]\s*", "", line)
            if any(g in lower for g in _GRUMBLES):
                grumble = grumble or text[:300]
                continue
            if text.endswith(":") and i + 1 < len(lines):
                text += " " + lines[i + 1]
            return text[:300]
    return grumble or (lines[-1][:300] if lines else "no output")
