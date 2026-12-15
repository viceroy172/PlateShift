# SPDX-License-Identifier: AGPL-3.0-or-later
"""Colour prints from a picture, in the window: four filaments in thin layers over a white base."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from .. import calibration, colordb, colourmatch, colourprint, sendprint
from ..convert import default_output, unique_output
from ..jpeg import ppm
from .common import FAIL_COLOUR, MUTED, OK_COLOUR, WARN_COLOUR, ui_font

PICTURES = (".png", ".gif", ".jpg", ".jpeg")
BRANDS = {"BambuLab": "Bambu Lab"}
PREVIEW = 220             # each preview's longest side, before scaling for the screen
PREVIEW_PIXELS = 160      # matched at most this many pixels across for the preview: quick


def colour_sets(settings: dict) -> dict[str, Path]:
    """the colours a print can be matched to, by name: your own (calibrated) first, then the
    measured brands that come with PlateShift"""
    sets: dict[str, Path] = {}
    for mine in settings.get("my_colours") or []:
        path = Path(mine.get("path", ""))
        if mine.get("name") and path.is_file():
            sets[mine["name"]] = path
    for material, brand, kind, path in colordb.bundled():
        sets[f"{kind} · {BRANDS.get(brand, brand)} {material}"] = path
    return sets


class Pictures:
    """The colour print dialog. Mixed into App."""

    def colour_print(self, picture: Path | None = None):
        old = getattr(self, "colour_print_window", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        win = self.colour_print_window = self.popup()
        win.title("Colour print from a picture")
        win.transient(self.root)
        target = self.target()
        sets = colour_sets(self.settings)
        p = self.cprint = {"picture": None, "preview": None, "token": None, "sets": list(sets), "db": None,
                           "heads": None, "loaded": None}
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", anchor="n")
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True, padx=(self.px(22), 0))

        def heading(text: str, first: bool = False):
            ttk.Label(left, text=text, font=ui_font(10, "bold")).pack(anchor="w", pady=(0 if first else self.px(12), 2))

        heading("Picture", first=True)
        row = ttk.Frame(left)
        row.pack(fill="x")
        name = ttk.Label(row, text="No picture yet", width=32)
        name.pack(side="left")
        ttk.Button(row, text="Choose…", command=lambda: choose()).pack(side="left", padx=(8, 0))

        heading("Colours")
        p["set"] = tk.StringVar(value=p["sets"][0] if p["sets"] else "")
        ttk.Combobox(left, textvariable=p["set"], values=p["sets"], state="readonly", width=36).pack(anchor="w")
        about = ttk.Label(left, foreground=MUTED, wraplength=self.px(330), justify="left")
        about.pack(anchor="w", pady=(self.px(4), 0))

        heading("Size")
        grid = ttk.Frame(left)
        grid.pack(anchor="w")
        p["width"] = tk.StringVar(value=str(self.settings.get("colour_print_width", 100)))
        p["pixel"] = tk.StringVar(value="")
        ttk.Label(grid, text="Width").grid(row=0, column=0, sticky="w")
        ttk.Entry(grid, textvariable=p["width"], width=7).grid(row=0, column=1, padx=6)
        ttk.Label(grid, text="mm").grid(row=0, column=2, sticky="w")
        ttk.Label(grid, text="Pixel size").grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(grid, textvariable=p["pixel"], width=7).grid(row=1, column=1, padx=6, pady=(4, 0))
        ttk.Label(grid, text="mm").grid(row=1, column=2, sticky="w", pady=(4, 0))
        p["size"] = ttk.Label(left, text="", foreground=MUTED)
        p["size"].pack(anchor="w", pady=(self.px(4), 0))
        p["dither"] = tk.BooleanVar(value=bool(self.settings.get("colour_print_dither", False)))
        ttk.Checkbutton(left, variable=p["dither"],
                        text="Mix neighbouring colours (smoother shades, best for photos)").pack(
            anchor="w", pady=(self.px(8), 0))

        heading("Load")
        p["load"] = tk.Label(left, text="", justify="left", anchor="w", font=ui_font(9),
                             **({"bg": self.bg} if self.bg else {}))
        p["load"].pack(anchor="w")
        p["note"] = tk.Label(left, text="", justify="left", anchor="w", wraplength=self.px(330), font=ui_font(9),
                             **({"bg": self.bg} if self.bg else {}))
        p["note"].pack(anchor="w", pady=(self.px(6), 0))

        boxes = ttk.Frame(right)
        boxes.pack(anchor="n")
        views = []
        for column, title in enumerate(("Picture", "How it should print")):
            ttk.Label(boxes, text=title, font=ui_font(10, "bold")).grid(row=0, column=column, sticky="w",
                                                                        padx=(0 if column == 0 else self.px(12), 0))
            # an empty picture to begin with: a label's size counts characters until it shows one
            blank = tk.PhotoImage(width=self.px(PREVIEW), height=self.px(PREVIEW))
            p.setdefault("blanks", []).append(blank)
            view = tk.Label(boxes, bg="#eeeeee", image=blank, relief="solid", borderwidth=1)
            view.grid(row=1, column=column, padx=(0 if column == 0 else self.px(12), 0), pady=(4, 0))
            views.append(view)
        ttk.Label(right, foreground=MUTED, wraplength=self.px(2 * PREVIEW + 12), justify="left",
                  text="Each pixel is a stack of thin layers of the four filaments over a white base, matched to "
                       "the nearest colour they print. Printed face up, the top of the picture at the back. "
                       "See-through parts of a PNG are left out.").pack(anchor="w", pady=(self.px(10), 0))

        ttk.Separator(win).pack(fill="x")
        bar = ttk.Frame(win, padding=(16, 10))
        bar.pack(fill="x")
        ttk.Label(bar, text="Then open in").pack(side="left")
        opener = ttk.Combobox(bar, textvariable=self.open_choice, values=list(self.opener.cget("values")),
                              state="readonly", width=18)
        opener.pack(side="left", padx=(8, 0))
        ttk.Checkbutton(bar, text="Test slice", variable=self.check).pack(side="left", padx=(14, 0))
        p["make"] = self.primary_button(bar, "Make colour print", lambda: make())
        p["make"].pack(side="right")
        ttk.Button(bar, text="Cancel", command=win.destroy).pack(side="right", padx=(0, 6))
        win.bind("<Escape>", lambda e: win.destroy())

        def numbers() -> tuple[float, float] | None:
            try:
                width, pixel = float(p["width"].get()), float(p["pixel"].get())
            except ValueError:
                return None
            return (width, pixel) if width > 0 and pixel > 0 else None

        def choose():
            path = filedialog.askopenfilename(parent=win, title="The picture to print",
                                              filetypes=[("Pictures", "*.png *.gif *.jpg *.jpeg"),
                                                         ("All files", "*.*")])
            if path:
                open_picture(Path(path))

        def open_picture(path: Path):
            p["picture"] = Path(path)
            name.configure(text=p["picture"].name)
            refresh()

        loaded_sets: dict[str, colordb.ColorDB] = {}

        def refresh(*_):
            """everything quick, now; the preview in the background"""
            if p.get("quiet"):
                return
            label = p["set"].get()
            db = loaded_sets.get(label)
            if db is None and label in sets:
                try:
                    db = loaded_sets[label] = colordb.load(sets[label])
                except colordb.ColorDBError as exc:
                    about.configure(text=f"✗ {exc}")
            if db is not None and db is not p["db"]:
                p["quiet"] = True          # another set: its own pixel size
                p["pixel"].set(f"{db.line_width:g}")
                p["quiet"] = False
            p["db"] = db
            ok = db is not None
            notes: list[tuple[str, str]] = []
            if db is not None:
                mine = label in [m.get("name") for m in self.settings.get("my_colours") or []]
                about.configure(text="Measured from your own calibration card: right for those filaments, in "
                                     "those toolheads." if mine else
                                "Colours come out right with this brand's filament: it's what they were "
                                "measured with.")
                try:
                    colourprint.check_printer(target, db)
                except colourprint.ColourPrintError as exc:
                    notes.append((f"✗ {exc}", FAIL_COLOUR))
                    ok = False
                heads = None
                if ok and p["loaded"]:
                    try:
                        heads = colourprint.heads_for(db, p["loaded"])
                    except colourprint.ColourPrintError as exc:
                        notes.append((f"{exc} Load them as listed, then print.", WARN_COLOUR))
                p["heads"] = heads
                order = heads or list(range(1, len(db.channels) + 1))
                word = target.slot_word
                lines = []
                for head, n in sorted(zip(order, range(len(db.channels)), strict=True)):
                    channel = db.channels[n]
                    extra = " (and the base)" if n == db.base_channel else ""
                    lines.append(f"{word} {head}: {channel.colour} {channel.material}{extra}".rstrip())
                p["load"].configure(text="\n".join(lines))
                if ok and not notes:
                    notes.append((f"✓ The {target.label} holds all {len(db.channels)} filaments"
                                  + (", as loaded" if heads else ""), OK_COLOUR))
            sized = numbers()
            if p["picture"] is None:
                p["size"].configure(text="")
                ok = False
            elif sized is None:
                p["size"].configure(text="✗ Give the width and pixel size in mm")
                ok = False
            elif "dims" in p and p.get("dims_of") == p["picture"]:
                show_size(*sized)
            text = "\n".join(t for t, _ in notes)
            colour = FAIL_COLOUR if any(c == FAIL_COLOUR for _, c in notes) else (
                WARN_COLOUR if any(c == WARN_COLOUR for _, c in notes) else OK_COLOUR)
            p["note"].configure(text=text, fg=colour)
            p["make"].configure(state="normal" if ok and db is not None else "disabled")
            if p["picture"] is not None and db is not None and sized is not None:
                preview(db, *sized)

        def show_size(width: float, pixel: float):
            w, h = p["dims"]
            try:
                across, down = colourmatch.size_for(w, h, width, pixel)
            except ValueError as exc:
                p["size"].configure(text=f"✗ {exc}")
                p["make"].configure(state="disabled")
                return
            thick = 0.0
            if p["db"] is not None:
                db = p["db"]
                thick = (db.base_layers + db.colour_layers) * db.layer_height
            p["size"].configure(text=f"× {width * h / w:.0f} mm high, {thick:.1f} mm thick · "
                                     f"{across} × {down} pixels")

        def preview(db, width: float, pixel: float):
            token = p["token"] = object()
            path, dither = p["picture"], p["dither"].get()
            p["preview"] = None

            def work():
                w, h, _get = colourmatch._reader(path)
                across, down = colourmatch.size_for(w, h, width, pixel)
                small = min(across, PREVIEW_PIXELS)
                picture = colourmatch.load(path, width=small, height=max(1, round(small * down / across)))
                return (w, h), picture, colourmatch.match(picture, db, dither=dither)

            def done(found):
                if p["token"] is not token or not win.winfo_exists():
                    return
                dims, picture, matched = found
                p["dims"], p["dims_of"] = dims, path
                sized = numbers()
                if sized is not None:
                    show_size(*sized)
                p["images"] = [show(views[0], picture.width, picture.height, picture.pixels),
                               show(views[1], matched.width, matched.height, matched.preview())]
                p["preview"] = matched

            def failed(exc):
                if p["token"] is token and win.winfo_exists():
                    p["note"].configure(text=f"✗ {exc}", fg=FAIL_COLOUR)
                    p["make"].configure(state="disabled")
            self.background(work, done=done, failed=failed)

        def show(view, w: int, h: int, pixels) -> tk.PhotoImage:
            rgb = bytes(v for px in pixels for v in (px if px is not None else (238, 238, 238)))
            image = tk.PhotoImage(data=ppm(w, h, rgb), format="PPM")
            zoom = max(1, self.px(PREVIEW) // max(w, h))
            if zoom > 1:
                image = image.zoom(zoom)
            view.configure(image=image)
            return image

        def make():
            db, sized, path = p["db"], numbers(), p["picture"]
            if db is None or sized is None or path is None:
                return
            if self.busy:
                p["note"].configure(text="PlateShift is converting something else: make this once it's done.",
                                    fg=WARN_COLOUR)
                return
            width, pixel = sized
            heads, dither = p["heads"], p["dither"].get()
            self.settings["colour_print_width"] = width
            self.settings["colour_print_dither"] = dither
            named = path.with_name(f"{path.stem} - colour print.3mf")
            output = unique_output(default_output(named, target))
            win.destroy()          # out of the way: the main window shows how it's going
            self.set_busy(True)
            self.show_tab("log")
            self.write(f"{path.name}: a colour print in {db.name}, {width:g} mm wide")
            self.progress.configure(mode="indeterminate")
            self.progress.start(15)

            def step(text: str):
                self.later(lambda: self.set_status(text))
            step("Making the colour print: matching the picture's colours…")

            def work():
                picture = colourmatch.load_for_print(path, width, pixel)
                recipes = colourmatch.match(picture, db, dither=dither)
                step(f"Making the colour print: building the model, {picture.width} × {picture.height} "
                     "pixels…")
                return colourprint.build(recipes, db, self.scratch("colour") / named.name, pixel,
                                         name=path.stem, heads=heads)

            def settle():
                self.progress.stop()
                self.progress.configure(mode="determinate", value=0)
                self.set_busy(False)

            def done(source):
                settle()
                self.run([source], outputs={source: output}, target=target, as_made=True)

            def failed(exc):
                settle()
                self.write(f"✗ The colour print couldn't be made: {exc}\n", "fail")
                self.set_status(f"✗ The colour print couldn't be made: {exc}", FAIL_COLOUR)
            self.background(work, done=done, failed=failed)

        def read_loaded():
            entry = (self.settings.get("printer_hosts") or {}).get(target.key) or {}
            if sendprint.kind_for(target.vendor, target.key) != "flashforge" or not (
                    entry.get("host") and entry.get("serial") and entry.get("check_code")):
                return
            conn = sendprint.Connection("flashforge", entry["host"], entry["serial"], entry["check_code"])

            def fill(slots):
                if not win.winfo_exists():
                    return
                names = [""] * target.toolheads
                for slot in slots:
                    if slot.loaded and 1 <= slot.slot <= len(names):
                        names[slot.slot - 1] = calibration.colour_name(slot.colour)
                p["loaded"] = names
                refresh()
            self.background(lambda: sendprint.flashforge_slots(sendprint.flashforge_detail(conn)), done=fill,
                            failed=lambda exc: None)

        for var in (p["set"], p["width"], p["pixel"], p["dither"]):
            var.trace_add("write", refresh)
        p["open_picture"] = open_picture
        if picture is not None:
            open_picture(Path(picture))
        else:
            refresh()
        read_loaded()
        win.after_idle(lambda: self.centre(win))
