# SPDX-License-Identifier: AGPL-3.0-or-later
"""Calibrating colour prints for your own filaments: make the card, then read a photo of it."""

from __future__ import annotations

import json
import re
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from .. import calibration, sendprint
from ..colordb import DEFAULT_HEX
from ..colour import lab_to_srgb
from ..jpeg import ppm
from .common import FAIL_COLOUR, MUTED, OK_COLOUR, PRIMARY, WARN_COLOUR, _settings_file, save_settings, ui_font

COLOUR_NAMES = calibration.COLOUR_NAMES
PHOTO_BOX = (520, 390)    # where the photo is shown, before scaling for the screen
LOUPE = 21                # photo pixels across the magnified view
RING = 10                 # a corner ring's radius on screen


name_for = calibration.colour_name


def _hex(lab) -> str:
    r, g, b = lab_to_srgb(lab)
    return f"#{r:02x}{g:02x}{b:02x}"


def _mix(card: calibration.Card, recipe) -> str:
    """roughly what a stack looks like from above, for the card's preview: the top layer counts most"""
    weights = [0.5 ** (i + 1) for i in range(len(recipe))]
    total = sum(weights)
    rgb = [0.0, 0.0, 0.0]
    for w, channel in zip(weights, recipe, strict=True):
        colour = card.channels[channel].hex.lstrip("#")
        for k in range(3):
            rgb[k] += int(colour[2 * k:2 * k + 2], 16) * w / total
    return "#" + "".join(f"{round(c):02x}" for c in rgb)


class Calibrate:
    """Make a calibration card for the filaments loaded, then read a photo of it as your own colours.
    Mixed into App."""

    calibration_layers = 5    # a card of every 5-layer stack (tests make smaller ones)

    def colours_folder(self) -> Path:
        """where your own colours are kept"""
        return _settings_file().parent / "colours"

    def calibrate(self, step: int = 1):
        old = getattr(self, "calibrate_window", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        win = self.calibrate_window = self.popup()
        win.title("Calibrate colours for your filaments")
        win.transient(self.root)
        c = self.calib = {"reading": None, "corners": [], "photo": None, "dragging": None, "token": None}
        bar = tk.Frame(win, bg="#f7f7f7", padx=self.px(18), pady=self.px(10))
        bar.pack(fill="x")
        labels = [tk.Label(bar, text=text, bg="#f7f7f7", font=ui_font(10)) for text in
                  ("① Make the card", "② Read its photo")]
        for label in labels:
            label.pack(side="left", padx=(0, self.px(24)))
        ttk.Separator(win).pack(fill="x")
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        pages = [ttk.Frame(body), ttk.Frame(body)]

        def show(n: int):
            for i, page in enumerate(pages):
                page.pack_forget()
                labels[i].configure(fg=PRIMARY if i == n - 1 else MUTED,
                                    font=ui_font(10, "bold") if i == n - 1 else ui_font(10))
            pages[n - 1].pack(fill="both", expand=True)
            win.after_idle(lambda: self.centre(win))
        c["show"] = show
        self.calibration_card_step(pages[0], win)
        self.calibration_photo_step(pages[1], win)
        show(step)
        win.bind("<Escape>", lambda e: win.destroy())

    # --- step 1: the card ---------------------------------------------------------

    def calibration_card_step(self, page, win):
        c = self.calib
        target = self.target()
        word = target.slot_word
        remembered = self.settings.get("calibration_card") or {}
        before = [ch.get("color", "") for ch in (remembered.get("card") or {}).get("channels", [])]
        names = (before if len(before) == target.toolheads
                 else ["White", "Red", "Yellow", "Blue", "Cyan", "Magenta", "Black", "Green"][:target.toolheads])
        filaments = list(remembered.get("filaments") or []) + [""] * target.toolheads
        left = ttk.Frame(page)
        left.pack(side="left", fill="y", anchor="n")
        right = ttk.Frame(page)
        right.pack(side="left", fill="both", expand=True, padx=(self.px(22), 0))
        head = ttk.Frame(left)
        head.pack(anchor="w")
        ttk.Label(head, text=f"Loaded in the {target.label}", font=ui_font(10, "bold")).pack(side="left")
        again = tk.Label(head, text="Read again", fg=PRIMARY, cursor="hand2", font=ui_font(9, "underline"),
                         **({"bg": self.bg} if self.bg else {}))
        again.bind("<Button-1>", lambda e: read_loaded())
        grid = ttk.Frame(left)
        grid.pack(anchor="w", pady=(self.px(8), 0))
        c["rows"] = []
        c["reported"] = [None] * target.toolheads      # the colour the printer reports, per toolhead

        def reported(i: int) -> str | None:
            """toolhead i's reported colour, while its name still fits it (not changed by hand)"""
            colour = c["reported"][i]
            return colour if colour and name_for(colour) == c["rows"][i][0].get().strip().title() else None
        for i in range(target.toolheads):
            ttk.Label(grid, text=f"{word} {i + 1}").grid(row=i, column=0, sticky="w", pady=2)
            swatch = tk.Label(grid, width=2, relief="solid", borderwidth=1)
            swatch.grid(row=i, column=1, padx=6)
            name = tk.StringVar(value=names[i].title() if i < len(names) else "White")
            box = ttk.Combobox(grid, textvariable=name, values=COLOUR_NAMES, width=10)
            box.grid(row=i, column=2, sticky="w")
            brand = tk.StringVar(value=filaments[i])
            ttk.Entry(grid, textvariable=brand, width=22).grid(row=i, column=3, sticky="w", padx=(8, 0))

            def recolour(*_, name=name, swatch=swatch, i=i):
                try:
                    swatch.configure(bg=reported(i) or DEFAULT_HEX.get(name.get().strip().lower(), "#888888"))
                except tk.TclError:
                    pass
                draw()
            name.trace_add("write", recolour)
            c["rows"].append((name, brand))
            c.setdefault("recolours", []).append(recolour)
        ttk.Label(left, foreground=MUTED, wraplength=self.px(400), justify="left",
                  text="Colours as the printer reports them; change any that's wrong. The filament names are "
                       "only for you, saved with the result. One filament must be white: the card's base, and "
                       "what the photo is measured against.").pack(anchor="w", pady=(self.px(8), 0))
        row = ttk.Frame(left)
        row.pack(anchor="w", pady=(self.px(10), 0))
        ttk.Label(row, text="Material").pack(side="left")
        c["material"] = tk.StringVar(value=(remembered.get("card") or {}).get("material", "PLA"))
        ttk.Combobox(row, textvariable=c["material"], values=["PLA", "PETG"], width=8, state="readonly").pack(
            side="left", padx=(8, 0))
        tk.Label(left, bg="#f6f8fa", fg="#333333", wraplength=self.px(400), justify="left", padx=10, pady=8,
                 relief="solid", borderwidth=1, font=ui_font(9),
                 text="Then: print it; photograph it from straight above in daylight, without flash, the whole "
                      "card in view; come back for step 2. Recalibrate only when you change one of these "
                      "filaments.").pack(anchor="w", fill="x", pady=(self.px(12), 0))
        c["card_status"] = tk.Label(left, text="", wraplength=self.px(400), justify="left", font=ui_font(9),
                                    **({"bg": self.bg} if self.bg else {}))
        c["card_status"].pack(anchor="w", pady=(self.px(8), 0))
        size = self.px(240)
        preview = tk.Canvas(right, width=size, height=size, bg="#ffffff", highlightthickness=1,
                            highlightbackground="#c8c8c8")
        preview.pack(pady=(self.px(4), 0))
        info = ttk.Label(right, foreground=MUTED, justify="center")
        info.pack(pady=(self.px(8), 0))
        buttons = ttk.Frame(page)
        buttons.pack(side="bottom", fill="x", before=left, pady=(self.px(12), 0))
        link = tk.Label(buttons, text="Already printed and photographed? Go to step 2", fg=PRIMARY, cursor="hand2",
                        font=ui_font(9, "underline"), **({"bg": self.bg} if self.bg else {}))
        link.pack(side="left")
        link.bind("<Button-1>", lambda e: c["show"](2))
        if sendprint.offered(target):
            self.primary_button(buttons, "Send to the printer", lambda: send_card()).pack(side="right")
        ttk.Button(buttons, text="Save the card…", command=lambda: save_card()).pack(side="right", padx=(0, 6))

        def card() -> calibration.Card | None:
            try:
                return calibration.make_card([v.get() for v, _ in c["rows"]], c["material"].get(),
                                             layers=self.calibration_layers,
                                             colours=[reported(i) for i in range(len(c["rows"]))])
            except calibration.CalibrationError as exc:
                c["card_status"].configure(text=f"✗ {exc}", fg=FAIL_COLOUR)
                return None

        def draw():
            made = card()
            if made is None:
                return
            c["card_status"].configure(text="")
            preview.delete("all")
            w, h = made.size_px
            k = size / max(w, h)
            for i, recipe in enumerate(made.recipes):
                x0, y0, x1, y1 = made.tile_box(i)
                preview.create_rectangle(x0 * k, y0 * k, x1 * k, y1 * k, fill=_mix(made, recipe), width=0)
            dark = made.channels[made.dark_channel].hex
            half = made.layout.marker / 2
            for x, y in [*made.marker_centres(), made.notch_centre()]:
                preview.create_rectangle((x - half) * k, (y - half) * k, (x + half) * k, (y + half) * k,
                                         fill=dark, width=0)
            mw, mh = made.size_mm
            info.configure(text=f"{len(made.recipes):,} swatches (every {made.layers}-layer stack) · "
                                f"{mw:.0f} × {mh:.0f} mm\nprinted to one side, the prime tower beside it")

        def remember(made: calibration.Card):
            self.settings["calibration_card"] = {"card": made.to_json(), "filaments": [b.get() for _, b in c["rows"]],
                                                 "made": time.strftime("%Y-%m-%d")}
            save_settings(self.settings)

        def make(output: Path, tester=None, then=None):
            made = card()
            if made is None:
                return
            c["card_status"].configure(text="Making the card…", fg=MUTED)

            def work():
                located, lib = self.library(target)
                return calibration.make_card_file(made, located, lib, output, tester=tester,
                                                  keep=lambda: self.scratch("gcode"))

            def done(results):
                if not results or not all(r.converted for r in results):
                    why = next((r.error for r in results if r.error), "it couldn't be made")
                    c["card_status"].configure(text=f"✗ {why}", fg=FAIL_COLOUR)
                    return
                if any(r.slice_failed for r in results):
                    c["card_status"].configure(text=f"✗ The test slice failed: {results[0].slice.error}",
                                               fg=FAIL_COLOUR)
                    return
                remember(made)
                if then is not None:
                    then(results)
                else:
                    c["card_status"].configure(text=f"✓ Saved {output.name}. Print it, photograph it, then step 2.",
                                               fg=OK_COLOUR)

            def failed(exc):
                c["card_status"].configure(text=f"✗ {exc}", fg=FAIL_COLOUR)
            self.background(work, done=done, failed=failed)

        def save_card():
            path = filedialog.asksaveasfilename(parent=win, title="Save the calibration card",
                                                defaultextension=".3mf", filetypes=[("3MF project", "*.3mf")],
                                                initialfile=f"PlateShift calibration card - {target.suffix}.3mf")
            if path:
                make(Path(path))

        def send_card():
            tester = self.slicer_for_testing(target)
            if tester is None:
                c["card_status"].configure(text="✗ Sending needs a slicer that can slice from the command line "
                                                "(Flash Studio or OrcaSlicer). Save the card instead.", fg=FAIL_COLOUR)
                return
            output = self.scratch("card") / f"PlateShift calibration card - {target.suffix}.3mf"

            def sent(results):
                c["card_status"].configure(text="✓ Made and sliced: send it from the window that opened.",
                                           fg=OK_COLOUR)
                self.send_dialog(results)
            make(output, tester=tester, then=sent)

        def read_loaded():
            entry = (self.settings.get("printer_hosts") or {}).get(target.key) or {}
            if sendprint.kind_for(target.vendor, target.key) != "flashforge" or not entry.get("host"):
                return
            again.pack(side="left", padx=(self.px(10), 0))
            conn = sendprint.Connection("flashforge", entry["host"], entry.get("serial", ""),
                                        entry.get("check_code", ""))

            def fill(slots):
                for slot in slots:
                    if slot.loaded and 1 <= slot.slot <= len(c["rows"]):
                        c["reported"][slot.slot - 1] = slot.colour
                        c["rows"][slot.slot - 1][0].set(name_for(slot.colour))
            self.background(lambda: sendprint.flashforge_slots(sendprint.flashforge_detail(conn)), done=fill,
                            failed=lambda exc: None)
        for recolour in c["recolours"]:
            recolour()
        c["card"] = card
        c["save_card"] = save_card
        c["send_card"] = send_card
        read_loaded()

    # --- step 2: the photo --------------------------------------------------------------

    def calibration_photo_step(self, page, win):
        c = self.calib
        left = ttk.Frame(page)
        left.pack(side="left", fill="y", anchor="n")
        right = ttk.Frame(page)
        right.pack(side="left", fill="both", expand=True, padx=(self.px(20), 0))
        head = ttk.Frame(left)
        head.pack(fill="x")
        name = ttk.Label(head, text="No photo yet", font=ui_font(10, "bold"))
        name.pack(side="left")
        ttk.Button(head, text="Choose photo…", command=lambda: choose()).pack(side="right")
        which = ttk.Frame(left)
        which.pack(fill="x", pady=(self.px(4), 0))
        card_label = ttk.Label(which, text="", foreground=MUTED)
        card_label.pack(side="left")
        pick = tk.Label(which, text="Choose the card…", fg=PRIMARY, cursor="hand2", font=ui_font(9, "underline"),
                        **({"bg": self.bg} if self.bg else {}))
        pick.pack(side="left", padx=(self.px(8), 0))
        pick.bind("<Button-1>", lambda e: choose_card())
        bw, bh = self.px(PHOTO_BOX[0]), self.px(PHOTO_BOX[1])
        canvas = tk.Canvas(left, width=bw, height=bh, bg="#7a7a7a", highlightthickness=1,
                           highlightbackground="#c8c8c8", cursor="crosshair")
        canvas.pack(pady=(self.px(6), 0))
        ttk.Label(left, foreground=MUTED, wraplength=bw, justify="left",
                  text="Click the four dark corner marks, round the card from any of them. Drag a ring to move "
                       "it: a magnified view shows while you do. The second mark beside one corner tells "
                       "PlateShift which way up the card is.").pack(anchor="w", pady=(self.px(6), 0))
        ttk.Label(right, text="Measured", font=ui_font(10, "bold")).pack(anchor="w")
        cells = self.px(224)
        grid = tk.Canvas(right, width=cells, height=cells, bg="#ffffff", highlightthickness=0)
        grid.pack(anchor="w", pady=(self.px(6), 0))
        loupe = tk.Label(right, borderwidth=1, relief="solid")
        summary = tk.Label(right, text="", wraplength=self.px(300), justify="left", font=ui_font(9),
                           **({"bg": self.bg} if self.bg else {}))
        summary.pack(anchor="w", pady=(self.px(8), 0))
        ttk.Label(right, text="Call them").pack(anchor="w", pady=(self.px(8), 0))
        remembered = self.settings.get("calibration_card") or {}
        c["card_json"] = remembered.get("card")
        c["name"] = tk.StringVar()

        def describe_card():
            """the card line, and the colours' suggested name, for the card in hand"""
            data = c["card_json"] or {}
            loaded = [ch.get("color", "") for ch in data.get("channels", [])]
            card_label.configure(text=f"Card: {', '.join(loaded)} ({data.get('material', 'PLA')})" if loaded
                                 else "No card chosen")
            c["name"].set(f"My {', '.join(n.lower() for n in loaded)} ({data.get('material', 'PLA')})"
                          if loaded else "My colours")
        describe_card()
        ttk.Entry(right, textvariable=c["name"], width=34).pack(anchor="w")
        ttk.Label(right, foreground=MUTED, wraplength=self.px(300), justify="left",
                  text="Colour prints then offer them first, for these filaments in these toolheads.").pack(
            anchor="w", pady=(self.px(4), 0))
        buttons = ttk.Frame(page)
        buttons.pack(side="bottom", fill="x", before=left, pady=(self.px(12), 0))
        back = tk.Label(buttons, text="Back to step 1", fg=PRIMARY, cursor="hand2", font=ui_font(9, "underline"),
                        **({"bg": self.bg} if self.bg else {}))
        back.pack(side="left")
        back.bind("<Button-1>", lambda e: c["show"](1))
        c["save"] = self.primary_button(buttons, "Save colours", lambda: save())
        c["save"].configure(state="disabled")
        c["save"].pack(side="right")
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right", padx=(0, 6))
        no_card = ("Choose the card this photo is of (Choose the card…, above): its description is saved "
                   "beside the card's 3MF as .card.json. Or make the card in step 1.")
        if not c["card_json"]:
            canvas.create_text(bw / 2, bh / 2, fill="#ffffff", width=bw - 40, font=ui_font(10), text=no_card,
                               tags="hint")

        def card() -> calibration.Card:
            return calibration.Card.from_json(c["card_json"])

        def choose_card(path: Path | None = None):
            if path is None:
                picked = filedialog.askopenfilename(
                    parent=win, title="The calibration card in the photo",
                    filetypes=[("Calibration card", "*.3mf *.card.json"), ("All files", "*.*")])
                if not picked:
                    return
                path = Path(picked)
            path = Path(path)
            described = path if path.name.endswith(".card.json") else Path(str(path) + ".card.json")
            try:
                data = json.loads(described.read_text(encoding="utf-8"))
                calibration.Card.from_json(data)
            except (OSError, ValueError, calibration.CalibrationError):
                summary.configure(text=f"✗ {described.name} isn't beside it: choose the card's .card.json, "
                                       "saved with the card when it was made.", fg=FAIL_COLOUR)
                return
            c["card_json"] = data
            self.settings["calibration_card"] = {"card": data, "filaments": [""] * len(data.get("channels", []))}
            save_settings(self.settings)
            describe_card()
            canvas.delete("hint")
            if c["photo"] is None:
                summary.configure(text="Choose the photo of the card.", fg=MUTED)
            elif len(c["corners"]) == 4:
                measure()
            else:
                summary.configure(text="Click the four dark corner marks.", fg=MUTED)

        def to_screen(x: float, y: float) -> tuple[float, float]:
            return x * c["scale"], y * c["scale"]

        def draw_rings():
            canvas.delete("ring")
            for n, (x, y) in enumerate(c["corners"], start=1):
                sx, sy = to_screen(x, y)
                r = self.px(RING)
                canvas.create_oval(sx - r, sy - r, sx + r, sy + r, outline="#e0115f", width=3, tags="ring")
                canvas.create_text(sx, sy - r - self.px(9), text=str(n), fill="#ffffff", font=ui_font(9, "bold"),
                                   tags="ring")

        def open_photo(path: Path):
            path = Path(path)
            try:
                w, h, get = calibration._load(path)
            except calibration.CalibrationError as exc:
                summary.configure(text=f"✗ {exc}", fg=FAIL_COLOUR)
                return
            scale = min(bw / w, bh / h)
            dw, dh = max(1, int(w * scale)), max(1, int(h * scale))
            rows = bytearray()
            for y in range(dh):
                sy = min(h - 1, int(y / scale))
                for x in range(dw):
                    rows += bytes(get(min(w - 1, int(x / scale)), sy))
            c["image"] = tk.PhotoImage(data=ppm(dw, dh, bytes(rows)), format="PPM")
            c.update(photo=(path, w, h, get), scale=scale, corners=[], reading=None)
            canvas.delete("all")
            canvas.create_image(0, 0, image=c["image"], anchor="nw")
            name.configure(text=path.name)
            grid.delete("all")
            c["save"].configure(state="disabled")
            summary.configure(text="Click the four dark corner marks." if c["card_json"] else no_card,
                              fg=MUTED if c["card_json"] else WARN_COLOUR)

        def choose():
            path = filedialog.askopenfilename(parent=win, title="The photo of the calibration card",
                                              filetypes=[("Photos", "*.jpg *.jpeg *.png"), ("All files", "*.*")])
            if path:
                open_photo(Path(path))

        def click(x: float, y: float):
            """a corner mark at x, y in the photo's own pixels"""
            if c["photo"] is None:
                return
            if not c["card_json"]:
                summary.configure(text=no_card, fg=WARN_COLOUR)
                return
            if len(c["corners"]) < 4:
                c["corners"].append((x, y))
            else:   # all four placed: the nearest one moves
                near = min(range(4), key=lambda i: (c["corners"][i][0] - x) ** 2 + (c["corners"][i][1] - y) ** 2)
                c["corners"][near] = (x, y)
            draw_rings()
            if len(c["corners"]) == 4:
                measure()

        def show_loupe(x: float, y: float):
            _path, w, h, get = c["photo"]
            zoom = self.px(6)
            rows = bytearray()
            half = LOUPE // 2
            for dy in range(-half, half + 1):
                line = bytearray()
                for dx in range(-half, half + 1):
                    px = bytes(get(min(w - 1, max(0, int(x) + dx)), min(h - 1, max(0, int(y) + dy))))
                    if dx == 0 or dy == 0:
                        px = bytes((224, 17, 95)) if abs(dx) + abs(dy) > 1 else px
                    line += px * zoom
                rows += bytes(line) * zoom
            size = LOUPE * zoom
            c["loupe_image"] = tk.PhotoImage(data=ppm(size, size, bytes(rows)), format="PPM")
            loupe.configure(image=c["loupe_image"])
            if not loupe.winfo_manager():
                loupe.pack(anchor="w", pady=(self.px(8), 0), after=grid)

        def press(event):
            if c["photo"] is None:
                return
            r = self.px(RING) + 4
            for i, (x, y) in enumerate(c["corners"]):
                sx, sy = to_screen(x, y)
                if (sx - event.x) ** 2 + (sy - event.y) ** 2 <= r * r:
                    c["dragging"] = i
                    show_loupe(x, y)
                    return
            click(event.x / c["scale"], event.y / c["scale"])

        def drag(event):
            i = c["dragging"]
            if i is None:
                return
            x, y = event.x / c["scale"], event.y / c["scale"]
            c["corners"][i] = (x, y)
            draw_rings()
            show_loupe(x, y)

        def release(_event):
            if c["dragging"] is None:
                return
            c["dragging"] = None
            loupe.pack_forget()
            if len(c["corners"]) == 4:
                measure()
        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)

        def measure():
            path = c["photo"][0]
            corners = list(c["corners"])
            token = c["token"] = object()
            c["reading"] = None
            c["save"].configure(state="disabled")
            summary.configure(text="Reading the swatches…", fg=MUTED)

            def done(reading):
                if c["token"] is not token or not win.winfo_exists():
                    return
                made = card()
                grid.delete("all")
                step = cells / max(made.cols, made.rows)
                for i, lab in enumerate(reading.labs):
                    row, col = divmod(i, made.cols)
                    glare = i in reading.glare
                    grid.create_rectangle(col * step, row * step, (col + 1) * step - 1, (row + 1) * step - 1,
                                          fill=_hex(lab), outline="#e0115f" if glare else "",
                                          width=2 if glare else 0)
                c["reading"] = reading
                if reading.mismatch:
                    summary.configure(text=f"✗ {reading.mismatch}", fg=FAIL_COLOUR)
                    c["save"].configure(state="disabled")
                    return
                summary.configure(text=f"{len(reading.labs):,} swatches read. {reading.summary()}",
                                  fg=WARN_COLOUR if reading.glare else MUTED)
                c["save"].configure(state="normal")

            def failed(exc):
                if c["token"] is token and win.winfo_exists():
                    summary.configure(text=f"✗ {exc}", fg=FAIL_COLOUR)
            self.background(lambda: calibration.measure(path, corners, card()), done=done, failed=failed)

        def save():
            reading = c["reading"]
            if reading is None:
                return
            label = c["name"].get().strip() or "My colours"
            folder = self.colours_folder()
            folder.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w\- ,()]+", "", label).strip() or "My colours"
            path = calibration.save_colordb(card(), reading.labs, folder / f"{safe}.json", label)
            made = card()
            entry = {"name": label, "path": str(path), "loaded": [ch.colour for ch in made.channels],
                     "filaments": list(remembered.get("filaments") or []), "material": made.material,
                     "made": time.strftime("%Y-%m-%d")}
            self.settings["my_colours"] = [entry] + [e for e in self.settings.get("my_colours") or []
                                                     if e.get("path") != str(path)]
            save_settings(self.settings)
            summary.configure(text=f"✓ Saved “{label}”: colour prints offer it for these filaments.", fg=OK_COLOUR)
        c["open_photo"] = open_photo
        c["click"] = click
        c["choose_card"] = choose_card
        c["canvas"] = canvas
        c["summary"] = summary
