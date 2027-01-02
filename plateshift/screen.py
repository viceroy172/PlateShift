# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer's own screen, read-only, below its camera: temperatures, the filament in
each slot and the print under way, as the printer reports them over the network.

Status reads a Flashforge /detail reply; Panel draws it on a canvas in the layout of the
Creator 5 Pro's home screen (toolhead tiles, bed and chamber, filament colours, the job),
in PlateShift's own drawing: nothing of the printer maker's artwork is copied."""

from __future__ import annotations

import functools
import datetime
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, field

STATES = {
    "ready": "Ready", "busy": "Busy", "printing": "Printing", "pausing": "Pausing", "paused": "Paused",
    "completed": "Finished", "cancel": "Cancelled", "canceled": "Cancelled", "cancelled": "Cancelled",
    "error": "Error", "heating": "Heating", "preparing": "Preparing", "calibrate_doing": "Calibrating",
    "resuming": "Resuming", "stopping": "Stopping",
}
# the printer's error codes, as Flashforge's wiki lists them for the Creator 5 series
ERRORS = {
    "E0002": "MCU communication lost", "E0005": "Printer is not ready. Check the wiring",
    "E0012": "X-axis signal not triggered", "E0013": "Y-axis signal not triggered",
    "E0014": "Z-axis signal not triggered", "E0021": "Camera not recognised",
    **{f"E00{50 + t}": f"T{t} pickup failed" for t in range(1, 5)},
    **{f"E00{62 + t}": f"Extruder {t} heating error" for t in range(1, 5)},
    "E0077": "Chamber heating error", "E0123": "Bed heating error", "E0125": "Heater board MCU communication lost",
    **{f"E0{126 + t}": f"T{t} not in dock. Cannot pick up extruder" for t in range(1, 5)},
    **{f"E0{130 + t}": f"T{t} already in dock. Cannot release extruder" for t in range(1, 5)},
    **{f"E0{134 + t}": f"T{t} release failed" for t in range(1, 5)},
    "E0139": "Extruder mount sensor not triggered", "E0140": "Extruder dock sensor not triggered",
    "E0141": "Extruder mount sensor still triggered", "E0142": "Extruder dock sensor still triggered",
    "E0143": "State error after extruder pickup", "E0144": "State error after extruder release",
    "E0145": "Lock motor current abnormal", "E0146": "Unlock sensor not triggered",
    "E0147": "Build plate not removed", "E0148": "Levelling values out of range. Clean the platform",
    "E0149": "Sensor not triggered at max travel", "E0150": "Homing timeout",
    "E0151": "Eddy current probe triggered before move", "E0152": "Levelling measurements out of range",
    "E0153": "Nozzle offset measurements out of range", "E0155": "X-axis limit still triggered",
    "E0156": "Y-axis limit still triggered", "E0157": "Z-axis limit still triggered", "E0159": "Homing error",
    "E0160": "Cannot release extruder. Homing failed", "E0161": "Bed eddy current position abnormal",
    "E0162": "Paused. Filament runout", "E0163": "Paused. Clog detected",
    "E0165": "Extruder not installed, can't print", "E0166": "Print file error",
    "E0167": "The platform is not installed", "E0168": "Platform not installed",
    "E0169": "Printer model mismatch", "E0170": "Lost communication with main MCU",
    "E0171": "Lost communication with extruder MCU", "E0172": "Lost communication with heater MCU",
    "E0173": "Lost communication with level MCU", "E0174": "Copying the log failed",
    "E0175": "Internal error: more than 4 colours in the file", "E0176": "The G-code moves out of range",
    "E0999": "Unknown error",
}
# the ones about the file, not the printer: fixed by slicing again. Their message still has to be
# closed on the printer: the clear command leaves errors alone (tried on a Creator 5 Pro)
REMOTE = {"E0166", "E0169", "E0174", "E0175", "E0176"}
CLEARABLE = {"completed", "cancel", "canceled", "cancelled"}   # waiting for OK on the printer's screen
BUSY = {"printing", "pausing", "paused", "resuming", "stopping", "heating", "preparing", "busy", "calibrate_doing"}

# the printer screen's colours
BACK, HEAD, TILE, TEXT, SOFT, ACCENT, WARN, BAR, ERROR = (
    "#123844", "#0d2a33", "#1f5868", "#ffffff", "#a9d6e3", "#5fd3f3", "#ffb454", "#0b2229", "#a8323a")
WIDTH = 320
THUMB = 64   # the job's picture, at most this many pixels across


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


def finish_time(remaining, now: datetime.datetime | None = None) -> str:
    """when a print with this much time left will be done: 21:47, or tomorrow 02:30"""
    remaining = _number(remaining)
    if remaining is None:
        return ""
    now = now or datetime.datetime.now()
    done = now + datetime.timedelta(seconds=remaining)
    days = (done.date() - now.date()).days
    clock = done.strftime("%H:%M")
    return clock if days == 0 else f"tomorrow {clock}" if days == 1 else done.strftime("%a %H:%M")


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
    error: str = ""          # E0162 and so on
    error_text: str = ""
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
    z_offset: float | None = None
    grams_left: int | None = None
    thumb_url: str = ""
    part_fan: int | None = None
    side_fan: int | None = None
    chamber_fan: int | None = None
    internal_fan: bool | None = None
    external_fan: bool | None = None
    raw: str = ""

    @property
    def needs_someone(self) -> bool:
        """an error only someone at the printer can put right"""
        return bool(self.error) and self.error not in REMOTE

    @property
    def finishing(self) -> bool:
        """printing, so the countdown is running (paused or heating, it's frozen)"""
        return self.raw == "printing" and self.remaining is not None

    @classmethod
    def from_detail(cls, d: dict) -> "Status":
        raw = str(d.get("status") or "").strip().lower()
        s = cls(model=str(d.get("model") or ""),
                state=STATES.get(raw, raw.replace("_", " ").capitalize()),
                busy=raw in BUSY, clearable=raw in CLEARABLE, raw=raw)
        code = str(d.get("errorCode") or "").strip().upper()
        digits = code[1:] if code.startswith("E") else code
        if digits.isdigit() and int(digits):
            s.error = f"E{int(digits):04d}"
            s.error_text = ERRORS.get(s.error, "Error")
            s.clearable = False
        elif d.get("errorMessage"):   # said in words, with no code (OpenCreator)
            s.error, s.error_text, s.clearable = "Error", str(d["errorMessage"]), False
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
        z = _number(d.get("zAxisCompensation"))
        s.z_offset = None if z is None else round(z, 3)
        for name, key in (("part_fan", "coolingFanSpeed"), ("chamber_fan", "chamberFanSpeed")):
            value = _number(d.get(key))
            setattr(s, name, None if value is None else round(value))
        for name, key in (("internal_fan", "internalFanStatus"), ("external_fan", "externalFanStatus")):
            if d.get(key) is not None:
                setattr(s, name, str(d[key]).lower() == "open")
        if s.busy:
            name = str(d.get("printFileName") or "")
            for ending in (".gcode", ".gx", ".3mf"):
                if name.lower().endswith(ending):
                    name = name[:-len(ending)]
            s.job = name
            progress = _number(d.get("printProgress"))
            if progress is not None:
                s.percent = round(progress * 100 if progress <= 1 else progress)
            left = _number(d.get("estimatedTime"))   # already the time left, counting down
            if left is not None:
                s.remaining = int(max(left, 0))
            weight = sum(_number(d.get(k)) or 0 for k in ("estimatedLeftWeight", "estimatedRightWeight"))
            s.grams_left = round(weight) if weight > 0 else None
            s.thumb_url = str(d.get("printFileThumbUrl") or "")
            layer, layers = _number(d.get("printLayer")), _number(d.get("targetPrintLayer"))
            s.layer = None if layer is None else int(layer)
            s.layers = None if not layers else int(layers)
        return s


# a Creality K1's state numbers on its port 9999 (from what printers send; there's no
# published list): 1 printing, 4 stopped, 5 paused, 8 heating up again to resume, 0/7/9
# getting going while a file is set. 7 is also what it says while a cancelled print stops
_K1_STATES = {1: "printing", 4: "cancel", 5: "paused", 7: "preparing", 8: "resuming", 9: "preparing"}


def _k1_status(cls, d: dict, host: str) -> "Status":
    """a Creality K1's status messages, read into the same form as a Flashforge's"""
    name = str(d.get("printFileName") or "")
    progress = _number(d.get("printProgress"))
    state = int(_number(d.get("state")) or 0)
    raw = "ready"
    if name:
        if progress is not None and progress >= 100:
            raw = "completed"
        else:
            raw = _K1_STATES.get(state, "preparing" if state == 0 else "ready")
            if state == 7 and progress:
                raw = "stopping"
    s = cls(model=str(d.get("model") or "Creality"), state=STATES.get(raw, raw.capitalize()),
            busy=raw in BUSY, raw=raw)
    raw_err = d.get("err")
    err: dict = raw_err if isinstance(raw_err, dict) else {}
    code = int(_number(err.get("errcode")) or 0)
    if code:
        s.error, s.error_text = f"Error {code}", str(err.get("value") or "The printer reports a problem")
    s.nozzles = [Temp.of(d.get("nozzleTemp"), d.get("targetNozzleTemp"))]
    s.bed = Temp.of(d.get("bedTemp0"), d.get("targetBedTemp0"))
    if "boxTemp" in d:
        s.chamber = Temp.of(d.get("boxTemp"), d.get("targetBoxTemp"))
    if d.get("lightSw") is not None:
        s.light = bool(_number(d.get("lightSw")))
    for attr, key in (("speed", "curFeedratePct"), ("part_fan", "modelFanPct"), ("side_fan", "auxiliaryFanPct"),
                      ("chamber_fan", "caseFanPct")):
        value = _number(d.get(key))
        setattr(s, attr, None if value is None else round(value))
    if s.busy:
        job = name.replace("\\", "/").rsplit("/", 1)[-1]
        for ending in (".gcode", ".gco"):
            if job.lower().endswith(ending):
                job = job[:-len(ending)]
        s.job = job
        s.percent = None if progress is None else round(progress)
        left = _number(d.get("printLeftTime"))
        s.remaining = None if left is None else int(max(left, 0))
        layer, layers = _number(d.get("layer")), _number(d.get("TotalLayer"))
        s.layer = None if layer is None else int(layer)
        s.layers = None if not layers else int(layers)
        s.thumb_url = f"http://{host}/downloads/original/current_print_image.png"
    return s


Status.from_k1 = classmethod(_k1_status)  # type: ignore[attr-defined]


class Panel:
    """the printer's screen; .frame is what gets packed. Its buttons are what OK does on
    the printer after a print finishes or is cancelled (on_clear), the light, and pause,
    resume and cancel (on_action, with "light_on", "pause" and so on); whoever handles
    them asks first where it matters"""

    def __init__(self, parent, on_clear=None, on_action=None, scale: float = 1.0):
        # laid out in pixels at 100%; drawn `scale` times bigger (windows at 150%: 1.5)
        self.k = scale
        self.frame = tk.Frame(parent, bg=BACK, highlightthickness=0)
        self.canvas = tk.Canvas(self.frame, width=self._px(WIDTH), height=self._px(60), bg=BACK,
                                highlightthickness=0)
        self.canvas.pack()
        self.on_clear = on_clear
        self.clear_button = tk.Button(self.frame, text="Clear and set to Ready…", command=self._clear,
                                      bg=TILE, fg=TEXT, activebackground=ACCENT, activeforeground=HEAD,
                                      relief="flat", padx=self._px(10), pady=self._px(4), cursor="hand2")
        self.on_action = on_action
        row = self.controls = tk.Frame(self.frame, bg=BACK)
        self.buttons = {}
        for name, text in (("light", "Light"), ("pause", "Pause…"), ("resume", "Resume…"), ("cancel", "Cancel…")):
            self.buttons[name] = tk.Button(row, text=text, command=functools.partial(self._act, name), bg=TILE, fg=TEXT,
                                           activebackground=ACCENT, activeforeground=HEAD, relief="flat",
                                           padx=self._px(8), pady=self._px(3), cursor="hand2")
        self.buttons["cancel"].configure(bg=ERROR)
        self.light_on: bool | None = None
        self.thumb: tk.PhotoImage | None = None   # the job's picture, from the printer
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        # sizes in pixels (negative), like the layout: point sizes grow on a high-resolution
        # screen while the tiles don't, and the text would overlap
        self.big = tkfont.Font(family=family, size=-self._px(16), weight="bold")
        self.bold = tkfont.Font(family=family, size=-self._px(12), weight="bold")
        self.small = tkfont.Font(family=family, size=-self._px(11))

    def _px(self, size: float) -> int:
        return round(size * self.k)

    def _scaled(self, height: float) -> None:
        """drawn at 100%: everything moved out to this screen's scale, and the height set"""
        if self.k != 1:
            self.canvas.scale("all", 0, 0, self.k, self.k)
        self.canvas.configure(height=self._px(height))

    # --- drawing helpers ----------------------------------------------------

    def _text(self, x, y, text, font=None, fill=TEXT, anchor="nw"):
        self.canvas.create_text(x, y, text=text, font=font or self.small, fill=fill, anchor=anchor)

    def _fit(self, text: str, font, width: float) -> str:
        width = width * self.k   # the font is already this screen's size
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

    def set_thumbnail(self, png: bytes | None):
        """the job's picture (a PNG from the printer), shrunk to fit the job box"""
        self.thumb = None
        if not png:
            return
        try:
            image = tk.PhotoImage(data=png)
        except tk.TclError:
            return   # not a picture Tk can read: shown without one
        step = max(1, -(-max(image.width(), image.height()) // self._px(THUMB)))
        self.thumb = image.subsample(step) if step > 1 else image

    def _act(self, name: str):
        if self.on_action is None:
            return
        if name == "light":
            name = "light_off" if self.light_on else "light_on"
        self.on_action(name)

    def _controls(self, s: Status | None):
        wanted = set()
        if s is not None and self.on_action is not None:
            if s.light is not None:
                wanted.add("light")
            if s.raw == "printing":
                wanted |= {"pause", "cancel"}
            elif s.raw in ("paused", "pausing"):
                wanted |= {"resume", "cancel"}
            elif s.busy and s.raw != "stopping":
                wanted.add("cancel")
        self.light_on = s.light if s is not None else None
        self.buttons["light"].configure(text="Light off" if self.light_on else "Light on")
        for name, button in self.buttons.items():
            button.pack_forget()
        for name in ("light", "pause", "resume", "cancel"):
            if name in wanted:
                self.buttons[name].pack(side="left", padx=(0, 4))
        if wanted and not self.controls.winfo_manager():
            if self.clear_button.winfo_manager():
                self.controls.pack(fill="x", padx=2, pady=(0, 4), before=self.clear_button)
            else:
                self.controls.pack(fill="x", padx=2, pady=(0, 4))
        elif not wanted:
            self.controls.pack_forget()

    def offline(self, message: str, model: str = ""):
        self._clearing(False)
        self._controls(None)
        y = self._header(model, "Offline", WARN)
        self._text(WIDTH // 2, y + 14, self._fit(message, self.small, WIDTH - 16), self.small, SOFT, anchor="n")
        self._scaled(y + 40)

    def show(self, s: Status):
        state_colour = ACCENT if s.busy else WARN if s.state == "Error" else SOFT
        y = self._header(s.model, s.state, state_colour)
        if s.error:
            y = self._error(s, y)
        if s.busy:
            y = self._job(s, y)
        y = self._temperatures(s, y)
        if s.slots:
            y = self._filaments(s, y)
        lines = []
        if s.busy:
            lines.append([f"Speed {s.speed}%" if s.speed is not None else "",
                          f"Z {s.z_offset:+.2f} mm" if s.z_offset is not None else ""])
        lines.append([f"Part fan {s.part_fan}%" if s.part_fan is not None else "",
                      f"Side fan {s.side_fan}%" if s.side_fan is not None else "",
                      f"Chamber fan {s.chamber_fan}%" if s.chamber_fan is not None else ""])
        lines.append([f"Internal fan {'on' if s.internal_fan else 'off'}" if s.internal_fan is not None else "",
                      f"External fan {'on' if s.external_fan else 'off'}" if s.external_fan is not None else ""])
        lines.append([f"Light {'on' if s.light else 'off'}" if s.light is not None else "",
                      f"Door {'open' if s.door_open else 'closed'}" if s.door_open is not None else ""])
        for bits in lines:
            text = "  ·  ".join(b for b in bits if b)
            if text:
                self._text(WIDTH // 2, y + 2, text, self.small, SOFT, anchor="n")
                y += 16
        self._scaled(y + 2)
        self.clear_button.configure(text="Clear the message…" if s.error else "Clear and set to Ready…")
        self._clearing(s.clearable)
        self._controls(s)

    def _error(self, s: Status, y: int) -> int:
        self.canvas.create_rectangle(2, y, WIDTH - 2, y + 46, fill=ERROR, outline=ERROR)
        self._text(10, y + 5, self._fit(f"{s.error} · {s.error_text}", self.bold, WIDTH - 20), self.bold)
        self._text(10, y + 25, "Needs someone at the printer" if s.needs_someone
                   else "Slice it again, then press OK on the printer", self.small, TEXT)
        return y + 50

    def _job(self, s: Status, y: int) -> int:
        height = 80
        self._tile(2, y, WIDTH - 4, height)
        left = 10
        if self.thumb is not None:
            self.canvas.create_image(10 + THUMB // 2, y + 6 + THUMB // 2, image=self.thumb)
            left = 18 + THUMB
        self._text(left, y + 5, self._fit(s.job or "Print", self.bold, WIDTH - left - 10), self.bold)
        line = y + 23
        if s.remaining is not None:
            self._text(left, line, f"Remaining: {duration(s.remaining)}", self.small, SOFT)
        if s.percent is not None:
            self._text(WIDTH - 10, line, f"{s.percent}%", self.bold, anchor="ne")
        line += 15
        extra = []
        if s.finishing:
            extra.append(f"Done at {finish_time(s.remaining)}")
        if s.grams_left is not None:
            extra.append(f"{s.grams_left} g left")
        if extra:
            self._text(left, line, "  ·  ".join(extra), self.small, SOFT)
        bar = y + 56
        self.canvas.create_rectangle(left, bar, WIDTH - 10, bar + 5, fill=BAR, outline=BAR)
        if s.percent:
            right = left + (WIDTH - 10 - left) * min(max(s.percent, 0), 100) / 100
            self.canvas.create_rectangle(left, bar, right, bar + 5, fill=ACCENT, outline=ACCENT)
        if s.layer is not None and s.layers:
            self._text(WIDTH - 10, bar + 8, f"Layer {s.layer} / {s.layers}", self.small, SOFT, anchor="ne")
        return y + height + 4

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
                self.canvas.create_oval(cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3, outline=ACCENT,
                                        width=self._px(2))
            if f.loaded and f.colour:
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=f.colour, outline=SOFT)
            else:
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=SOFT, dash=(2, 2))
            self._text(cx, y + 30, f.material if f.loaded else "Empty", self.small, SOFT, anchor="n")
        return y + 52
