# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer's own screen, read-only, below its camera: temperatures, the filament in
each slot and the print under way, as the printer reports them over the network.

Status reads a Flashforge /detail reply; Panel draws it on a canvas in the layout of the
Creator 5 Pro's home screen (toolhead tiles, bed and chamber, filament colours, the job),
in PlateShift's own drawing: nothing of the printer maker's artwork is copied."""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, field

STATES = {
    "ready": "Ready", "busy": "Busy", "printing": "Printing", "pausing": "Pausing", "paused": "Paused",
    "completed": "Finished", "cancel": "Cancelled", "canceled": "Cancelled", "cancelled": "Cancelled",
    "error": "Error", "heating": "Heating", "preparing": "Preparing", "calibrate_doing": "Calibrating",
}
CLEARABLE = {"completed", "cancel", "canceled", "cancelled"}   # waiting for OK on the printer's screen
BUSY = {"printing", "pausing", "paused", "heating", "preparing", "busy", "calibrate_doing"}

# the printer screen's colours
BACK, HEAD, TILE, TEXT, SOFT, ACCENT, WARN, BAR = (
    "#123844", "#0d2a33", "#1f5868", "#ffffff", "#a9d6e3", "#5fd3f3", "#ffb454", "#0b2229")
WIDTH = 320


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def degrees(value) -> str:
    value = _number(value)
    return "– °C" if value is None else f"{round(value)} °C"


def duration(seconds) -> str:
    seconds = _number(seconds)
    if seconds is None:
        return ""
    minutes = int(max(seconds, 0)) // 60
    return f"{minutes // 60}h {minutes % 60}min"


@dataclass
class Temp:
    current: int | None
    target: int | None

    @classmethod
    def of(cls, current, target) -> "Temp":
        c, t = _number(current), _number(target)
        return cls(None if c is None else round(c), None if t is None else round(t))


@dataclass
class Filament:
    colour: str = ""
    material: str = ""
    loaded: bool = True


@dataclass
class Status:
    model: str = ""
    state: str = ""
    busy: bool = False
    clearable: bool = False
    job: str = ""
    percent: int | None = None
    remaining: int | None = None
    layer: int | None = None
    layers: int | None = None
    nozzles: list[Temp] = field(default_factory=list)
    bed: Temp | None = None
    chamber: Temp | None = None
    slots: list[Filament] = field(default_factory=list)
    active_slot: int = 0
    light: bool | None = None
    door_open: bool | None = None
    speed: int | None = None

    @classmethod
    def from_detail(cls, d: dict) -> "Status":
        raw = str(d.get("status") or "").strip().lower()
        s = cls(model=str(d.get("model") or ""),
                state=STATES.get(raw, raw.replace("_", " ").capitalize()),
                busy=raw in BUSY, clearable=raw in CLEARABLE)
        temps, targets = d.get("nozzleTemps"), d.get("nozzleTargetTemps")
        if isinstance(temps, list) and temps:
            targets = targets if isinstance(targets, list) else []
            s.nozzles = [Temp.of(t, targets[i] if i < len(targets) else None) for i, t in enumerate(temps)]
        elif "rightTemp" in d or "leftTemp" in d:
            side = "right" if "rightTemp" in d else "left"
            s.nozzles = [Temp.of(d.get(f"{side}Temp"), d.get(f"{side}TargetTemp"))]
        if "platTemp" in d:
            s.bed = Temp.of(d.get("platTemp"), d.get("platTargetTemp"))
        if "chamberTemp" in d:
            s.chamber = Temp.of(d.get("chamberTemp"), d.get("chamberTargetTemp"))
        station = d.get("matlStationInfo") or {}
        for info in (station.get("slotInfos") or []) if isinstance(station, dict) else []:
            if isinstance(info, dict):
                s.slots.append(Filament(str(info.get("materialColor") or ""), str(info.get("materialName") or ""),
                                        bool(info.get("hasFilament", True))))
        if isinstance(station, dict):
            s.active_slot = int(_number(station.get("currentSlot")) or 0)
        if d.get("lightStatus") is not None:
            s.light = str(d["lightStatus"]).lower() == "open"
        if d.get("doorStatus") is not None:
            s.door_open = str(d["doorStatus"]).lower() == "open"
        speed = _number(d.get("printSpeedAdjust"))
        s.speed = None if speed is None else round(speed)
        if s.busy:
            name = str(d.get("printFileName") or "")
            for ending in (".gcode", ".gx", ".3mf"):
                if name.lower().endswith(ending):
                    name = name[:-len(ending)]
            s.job = name
            progress = _number(d.get("printProgress"))
            if progress is not None:
                s.percent = round(progress * 100 if progress <= 1 else progress)
            total, done = _number(d.get("estimatedTime")), _number(d.get("printDuration")) or 0
            if total is not None:
                s.remaining = int(max(total - done, 0))
            layer, layers = _number(d.get("printLayer")), _number(d.get("targetPrintLayer"))
            s.layer = None if layer is None else int(layer)
            s.layers = None if not layers else int(layers)
        return s


class Panel:
    """the printer's screen, drawn read-only; .frame is what gets packed. The one thing
    it does is what OK does on the printer after a print finishes or is cancelled
    (on_clear, which asks first)"""

    def __init__(self, parent, on_clear=None):
        self.frame = tk.Frame(parent, bg=BACK, highlightthickness=0)
        self.canvas = tk.Canvas(self.frame, width=WIDTH, height=60, bg=BACK, highlightthickness=0)
        self.canvas.pack()
        self.on_clear = on_clear
        self.clear_button = tk.Button(self.frame, text="Clear and set to Ready…", command=self._clear,
                                      bg=TILE, fg=TEXT, activebackground=ACCENT, activeforeground=HEAD,
                                      relief="flat", padx=10, pady=4, cursor="hand2")
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        self.big = tkfont.Font(family=family, size=12, weight="bold")
        self.bold = tkfont.Font(family=family, size=9, weight="bold")
        self.small = tkfont.Font(family=family, size=8)

    # --- drawing helpers ----------------------------------------------------

    def _text(self, x, y, text, font=None, fill=TEXT, anchor="nw"):
        self.canvas.create_text(x, y, text=text, font=font or self.small, fill=fill, anchor=anchor)

    def _fit(self, text: str, font, width: int) -> str:
        if font.measure(text) <= width:
            return text
        while text and font.measure(text + "…") > width:
            text = text[:-1]
        return text + "…"

    def _tile(self, x, y, w, h):
        self.canvas.create_rectangle(x, y, x + w, y + h, fill=TILE, outline=BACK)

    def _header(self, model: str, state: str, colour: str = SOFT) -> int:
        c = self.canvas
        c.delete("all")
        c.create_rectangle(0, 0, WIDTH, 26, fill=HEAD, outline=HEAD)
        self._text(8, 13, model or "Printer", self.bold, anchor="w")
        if state:
            self._text(WIDTH - 8, 13, state, self.bold, colour, anchor="e")
        return 30

    # --- what's shown -------------------------------------------------------

    def _clear(self):
        if self.on_clear is not None:
            self.on_clear()

    def _clearing(self, shown: bool):
        if shown and self.on_clear is not None:
            if not self.clear_button.winfo_manager():
                self.clear_button.pack(fill="x", padx=2, pady=(0, 4))
        else:
            self.clear_button.pack_forget()

    def offline(self, message: str, model: str = ""):
        self._clearing(False)
        y = self._header(model, "Offline", WARN)
        self._text(WIDTH // 2, y + 14, self._fit(message, self.small, WIDTH - 16), self.small, SOFT, anchor="n")
        self.canvas.configure(height=y + 40)

    def show(self, s: Status):
        state_colour = ACCENT if s.busy else WARN if s.state == "Error" else SOFT
        y = self._header(s.model, s.state, state_colour)
        if s.busy:
            y = self._job(s, y)
        y = self._temperatures(s, y)
        if s.slots:
            y = self._filaments(s, y)
        notes = []
        if s.light is not None:
            notes.append(f"Light {'on' if s.light else 'off'}")
        if s.door_open is not None:
            notes.append(f"Door {'open' if s.door_open else 'closed'}")
        if s.busy and s.speed is not None:
            notes.append(f"Speed {s.speed}%")
        if notes:
            self._text(WIDTH // 2, y + 2, "  ·  ".join(notes), self.small, SOFT, anchor="n")
            y += 18
        self.canvas.configure(height=y + 2)
        self._clearing(s.clearable)

    def _job(self, s: Status, y: int) -> int:
        self._tile(2, y, WIDTH - 4, 62)
        self._text(10, y + 5, self._fit(s.job or "Print", self.bold, WIDTH - 20), self.bold)
        line = y + 24
        if s.remaining is not None:
            self._text(10, line, f"Remaining: {duration(s.remaining)}", self.small, SOFT)
        if s.percent is not None:
            self._text(WIDTH - 10, line, f"{s.percent}%", self.bold, anchor="ne")
        bar = y + 42
        self.canvas.create_rectangle(10, bar, WIDTH - 10, bar + 5, fill=BAR, outline=BAR)
        if s.percent:
            right = 10 + (WIDTH - 20) * min(max(s.percent, 0), 100) / 100
            self.canvas.create_rectangle(10, bar, right, bar + 5, fill=ACCENT, outline=ACCENT)
        if s.layer is not None and s.layers:
            self._text(WIDTH - 10, bar + 8, f"Layer {s.layer} / {s.layers}", self.small, SOFT, anchor="ne")
        return y + 66

    def _temperatures(self, s: Status, y: int) -> int:
        tiles = [(f"T{i}" if len(s.nozzles) > 1 else "Nozzle", t) for i, t in enumerate(s.nozzles, start=1)]
        if s.bed is not None:
            tiles.append(("Bed", s.bed))
        if s.chamber is not None:
            tiles.append(("Chamber", s.chamber))
        columns, h = 3, 44
        w = (WIDTH - 4) / columns
        for i, (label, t) in enumerate(tiles):
            x, top = 2 + (i % columns) * w, y + (i // columns) * h
            self._tile(x, top, w, h)
            heating = bool(t.target)
            self._text(x + 6, top + 4, label, self.bold, ACCENT if heating else SOFT)
            self._text(x + w - 6, top + 5, degrees(t.target if t.target is not None else 0), self.small, SOFT,
                       anchor="ne")
            self._text(x + w / 2, top + 21, degrees(t.current), self.big, TEXT, anchor="n")
        rows = (len(tiles) + columns - 1) // columns
        return y + rows * h + 4

    def _filaments(self, s: Status, y: int) -> int:
        self._tile(2, y, WIDTH - 4, 48)
        step = (WIDTH - 4) / len(s.slots)
        for i, f in enumerate(s.slots, start=1):
            cx, cy, r = 2 + step * (i - 0.5), y + 16, 10
            if i == s.active_slot:
                self.canvas.create_oval(cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3, outline=ACCENT, width=2)
            if f.loaded and f.colour:
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=f.colour, outline=SOFT)
            else:
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=SOFT, dash=(2, 2))
            self._text(cx, y + 30, f.material if f.loaded else "Empty", self.small, SOFT, anchor="n")
        return y + 52
