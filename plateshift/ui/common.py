# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the whole window shares: colours, fonts, settings on disk, screen scaling and small helpers."""

from __future__ import annotations

import json
import os
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .. import (
    changes,
    pipeline,
)
from ..convert import (
    _family,
)
from ..price import cost_lines

OK_COLOUR = "#1a7f37"
FAIL_COLOUR = "#b42318"
WARN_COLOUR = "#9a6700"
MUTED = "#555555"
# the website's colours, used sparingly
BRAND_BLUE = "#2f81f7"
BRAND_DARK = "#0d1118"
BRAND_TEXT = "#e8edf5"
BRAND_MUTED = "#93a0b4"
DONT_OPEN = "Don't open"
PRIMARY = "#0b5cad"        # the one main button on a screen (white text on it: 6.6:1)
PRIMARY_DARK = "#08417a"
DROP_BACK = "#f6f9fd"      # the empty Convert tab's drop zone
DROP_EDGE = "#9fb7d6"
WARN_BACK = "#fff8e6"      # a warning box, as under the printer when its profiles are missing
WARN_EDGE = "#e8c766"
WARN_TEXT = "#6b4a00"
CARD_BACK = "#f3f8fd"      # the last run, on the Convert tab
CARD_EDGE = "#b7d3ee"

# each system's own fonts; mac tk draws the same point size noticeably smaller
if sys.platform == "win32":
    _UI, _MONO, _BUMP = "Segoe UI", "Consolas", 0
elif sys.platform == "darwin":
    _UI, _MONO, _BUMP = "Helvetica Neue", "Menlo", 3
else:
    _UI, _MONO, _BUMP = "DejaVu Sans", "DejaVu Sans Mono", 0


def ui_font(size: int, *style: str) -> tuple:
    return (_UI, size + _BUMP, *style)


def mono_font(size: int) -> tuple:
    return (_MONO, size + _BUMP)



def _settings_file() -> Path:
    if os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "PlateShift" / "settings.json"
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "plateshift" / "settings.json"


def load_settings() -> dict:
    path = _settings_file()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        settings = json.loads(text)
        if isinstance(settings, dict):
            return settings
    except ValueError:
        pass
    # damaged (half written by an older plateshift, or edited by hand): kept aside to put
    # right, rather than saved over with nothing in it
    try:
        _replace(path, path.with_name(path.name + ".damaged"))
    except OSError:
        pass
    return {}


def save_settings(settings: dict) -> None:
    """written beside the old file and then swapped in, so a full disk or a crash part way
    leaves the old settings as they were: never half a file"""
    try:
        path = _settings_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        try:
            part.write_text(json.dumps(settings, indent=2), encoding="utf-8")
            _replace(part, path)
        finally:
            if part.exists():
                part.unlink()
    except OSError:
        pass


def _replace(new: Path, old: Path, tries: int = 5) -> None:
    """os.replace, a few times over: on windows a virus scanner, or another plateshift
    reading the file, can hold it for a moment"""
    for attempt in range(tries):
        try:
            os.replace(new, old)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.05)


def make_dpi_aware() -> bool:
    """windows stretches a window that doesn't say it handles the screen's scale, which
    blurs it on a 150% screen. says it does, as idle does; only heard before the first window"""
    if sys.platform != "win32":
        return False
    import ctypes
    try:
        ctypes.OleDLL("shcore").SetProcessDpiAwareness(1)   # the main screen's scale
    except (AttributeError, OSError):   # older than windows 8.1, or told already
        return False
    return True


def screen_scale(root) -> float:
    """how much bigger than at 100% (96 dpi) to draw what's sized in pixels. windows only:
    tk on a mac counts in points, and linux keeps tk's own scaling"""
    if sys.platform != "win32":
        return 1.0
    try:
        return max(1.0, round(root.winfo_fpixels("1i") / 96, 2))
    except tk.TclError:
        return 1.0


def monitor_box(root) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of the screen the window is on, less the taskbar.
    a screen to the left of the main one has negative x. elsewhere than windows, the
    main screen as tk knows it"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.MonitorFromWindow.restype = wintypes.HMONITOR
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()   # tk's frame, not its inside
            monitor = user32.MonitorFromWindow(hwnd, 2)   # MONITOR_DEFAULTTONEAREST
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(MonitorInfo)
            if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                work = info.rcWork
                return work.left, work.top, work.right, work.bottom
        except (AttributeError, OSError, ValueError):
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def camera_zoom(scale: float) -> int:
    """a camera frame is shown pixel for pixel, sharp, and doubled from 200% up"""
    return max(1, int(scale))


class _Told(pipeline.Events):
    """a run, told in the window: the log, the status line and the progress bar, all
    through app.later, as the run is on another thread"""

    def __init__(self, app):
        self.app = app
        self.steps = 0

    def converting(self, source, number, total):
        self.app.set_status(f"Converting {number} of {total}: {source.name}…")

    def converted(self, result):
        lines = result.report.lines() + [f"  {changes.summary(result.changes)}"]
        self.app.write(f"✓ {lines[0]}", "ok")
        self.app.write("\n".join(lines[1:]))

    def failed(self, result):
        self.app.write(f"✗ {result.source.name}: not converted", "fail")
        self.app.write(f"  {result.error}\n")

    def slicing(self, result, slicer):
        self.app.set_status(f"Test slicing {result.output.name} in {slicer.label}…")

    def sliced(self, result):
        s, report = result.slice, result.report
        self.app.write(f"  {'✓' if s.ok else '✗'} {s.line()}", "ok" if s.ok else "fail")
        for line in cost_lines(s.grams_each, report.slots, report.prices, result.currency, report.slot_word):
            self.app.write(f"  {line}")

    def done(self, result):
        self.app.write("")

    def step(self):
        self.steps += 1
        n = self.steps
        self.app.later(lambda: self.app.progress.configure(value=n))


def _model_name(target) -> str:
    """the printer's name without its brand: Flashforge AD5X -> AD5X"""
    prefix = target.vendor + " "
    return target.label[len(prefix):] if target.label.startswith(prefix) else target.label


AUTO_PROCESS = "Automatic (closest to the project's layer height)"


def _material(profile: dict) -> str:
    """the material family of a filament preset"""
    kind = profile.get("filament_type")
    kind = kind[0] if isinstance(kind, list) and kind else kind
    return _family(str(kind or "").upper())  # silk pla counts as pla, as when converting


def _ignore(problem: Exception) -> None:
    """for background work that may fail quietly: tidying up, a picture that won't come"""


def _display(profile: dict) -> str:
    return f"{profile['name']}  (yours, {profile['_user']})" if profile.get("_user") else profile["name"]


def _preset_cost(preset: dict) -> float | None:
    """a filament preset's own price per kg (orca's filament_cost), if it has one"""
    value = preset.get("filament_cost")
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        cost = float(value)
    except (TypeError, ValueError):
        return None
    return cost if cost > 0 else None


def tooltip(widget) -> None:
    """show widget.tooltip while the mouse is over it"""
    if getattr(widget, "_tip_bound", False):
        return
    widget._tip_bound = True
    tip: list = []

    def show(_event):
        text = getattr(widget, "tooltip", "")
        if not text or tip:
            return
        win = tk.Toplevel(widget)
        win.wm_overrideredirect(True)
        win.wm_geometry(f"+{widget.winfo_rootx() + 16}+{widget.winfo_rooty() + widget.winfo_height() + 2}")
        tk.Label(win, text=text, bg="#ffffe1", relief="solid", bd=1, padx=6, pady=2, font=ui_font(9)).pack()
        tip.append(win)

    def hide(_event):
        while tip:
            tip.pop().destroy()
    widget.bind("<Enter>", show, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<Button-1>", hide, add="+")


def _blue_progress(style: ttk.Style) -> str:
    """a progress bar style in the website's blue. native windows and mac bars
    ignore colours, so borrow clam's bar element, which takes them"""
    name = "Blue.Horizontal.TProgressbar"
    try:
        if "blue.pbar" not in style.element_names():
            style.element_create("blue.pbar", "from", "clam")
        style.layout(name, [("Horizontal.Progressbar.trough", {"sticky": "nswe", "children": [
            ("blue.pbar", {"side": "left", "sticky": "ns"})]})])
        style.configure(name, background=BRAND_BLUE, troughcolor="#e6e9ee", bordercolor="#c9ced6",
                        lightcolor=BRAND_BLUE, darkcolor=BRAND_BLUE)
        return name
    except tk.TclError:
        return "Horizontal.TProgressbar"
