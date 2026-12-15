# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Convert tab's colour panel: each colour's toolhead and filament, prices and spool colours."""

from __future__ import annotations

import base64
import math
import tkinter as tk
from pathlib import Path
from tkinter import colorchooser, ttk

from .. import (
    pipeline,
    typeahead,
)
from ..convert import (
    analyse,
    lead_colour,
    mix_slicer,
    needed,
    plan_for_plates,
    plate_names,
    plate_previews,
    split_keeps_colours,
    suggest,
    swap_layout,
)
from ..price import money, parse_price, regional_currency
from .common import (
    BRAND_BLUE,
    FAIL_COLOUR,
    MUTED,
    WARN_COLOUR,
    _display,
    _material,
    _preset_cost,
    save_settings,
    tooltip,
    ui_font,
)


class Colours:
    """The Convert tab's colour panel: each colour's toolhead and filament, prices and spool colours. Mixed into App."""

    # --- single file: show the colour and filament choices -----------------

    def prepare(self, source: Path):
        target = self.target()
        self.set_busy(True)
        # its colours come up on the convert tab, however the file came: dropped, opened
        # with plateshift or downloaded, maybe while the log of the last one is open
        self.show_tab("convert")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.set_status(f"Reading {source.name}…")

        def work():
            located, lib = self.library(target)
            return (source, located, analyse(source, located, lib), plate_previews(source),
                    plate_names(source))

        def failed(exc):  # anything at all: the window must never stay busy
            self.write(f"✗ {source.name}: not converted", "fail")
            self.write(f"  {pipeline.explain(exc)}\n")
            self.after_prepare(source, None, None, [], [])

        self.background(work, done=lambda result: self.after_prepare(*result), failed=failed)

    def after_prepare(self, source, target, plan, pictures=(), names=()):
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.set_busy(False)
        if plan is None:
            # why is in the log: shown, above the status bar
            self.show_tab("log")
            self.status.configure(text=f"✗ {source.name} can't be converted (see above)", fg=FAIL_COLOUR,
                                  font=ui_font(10, "bold"))
            return
        self.show_plan(source, target, plan, pictures, names)

    def show_plan(self, source: Path, target, plan, pictures=(), names=()):
        self.plan = self.whole_plan = plan   # plan: what's shown, for the ticked plates
        self.plan_source = source
        self.plan_target = target
        for child in self.plan_frame.winfo_children():
            child.destroy()
        self.plan_frame.pack(fill="both", expand=True)
        self.root.after_idle(self.fit_window)

        word = target.slot_word
        heads = [str(i) for i in range(1, target.toolheads + 1)]
        box = self.plan_box = ttk.LabelFrame(self.plan_frame, text=f" {source.name} ", padding=10)
        box.pack(fill="x")
        self.plate_labels = list(names) or ["Plate 1"]
        self.plate_vars = [tk.BooleanVar(value=True) for _ in self.plate_labels]
        self.split_plates = tk.BooleanVar(value=False)
        side = ttk.Frame(box)
        side.pack(side="left", anchor="n", padx=(0, 12))
        self.show_thumbnail(side, source, pictures)
        self.show_plate_choice(side)

        self.colours_frame = ttk.Frame(box)
        self.colours_frame.pack(side="left", fill="y", anchor="n")
        self.show_colours()

        ttk.Separator(box, orient="vertical").pack(side="left", fill="y", padx=14)

        self.heads_frame = ttk.Frame(box)
        self.heads_frame.pack(side="left", fill="both", expand=True, anchor="n")
        # the preset boxes take whatever room there is, so a narrow window (or the
        # mac's bigger fonts) doesn't push them off the edge
        self.heads_frame.columnconfigure(2, weight=1)
        options = sorted(plan.candidates, key=lambda p: (not p.get("_user"), p["name"].lower()))
        self.preset_names = {_display(p): p["name"] for p in options}
        self.head_vars: dict[int, tk.StringVar] = {}
        self.cogs: dict[int, tk.Label] = {}
        self.preset_costs = {p["name"]: _preset_cost(p) for p in plan.candidates}
        self.head_user_set: set[int] = set()
        self.head_colours: dict[int, str] = {}
        # filaments the user picked for each toolhead of this printer before
        self.usual = dict(self.settings.get("filaments_by_printer", {}).get(target.key, {}))
        self.head_usual: set[int] = set()
        self.preset_types = {p["name"]: _material(p) for p in plan.candidates}
        self.refresh_heads()
        self.finish_plan(source, target, plan)

    def show_colours(self):
        """the project's colours and the toolhead each goes to"""
        plan, target, left = self.plan, self.plan_target, self.colours_frame
        for child in left.winfo_children():
            child.destroy()
        word = target.slot_word
        heads = [str(i) for i in range(1, target.toolheads + 1)]
        ttk.Label(left, text="Project colours", font=ui_font(9, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 4))
        total = sum(f.usage for f in plan.filaments) or 1
        elsewhere = {f.index for f in self.whole_plan.filaments if f.used}
        self.merge_vars = []
        for row, (f, t) in enumerate(zip(plan.filaments, plan.merge), start=1):
            tk.Label(left, width=2, bg=f.colour, relief="solid", bd=1).grid(row=row, column=0, padx=(0, 6), pady=1)
            name = (f.name or "(unnamed)").split("@")[0].strip()
            ttk.Label(left, text=f"{f.index}. {name} ({f.type})").grid(row=row, column=1, sticky="w")
            # share of the painting; colours used whole (an object, a part, a height) say so
            if f.used:
                use = f"{100 * f.usage / total:.0f}%" if f.usage else "used"
            else:   # printed only on plates that aren't ticked
                use = "other plates" if f.index in elsewhere else "unused"
            ttk.Label(left, text=use, foreground=MUTED, width=11, anchor="e").grid(row=row, column=2)
            var = tk.StringVar(value=str(t))
            if f.mix:
                # mixed by the slicer from the colours it's made of, wherever they go
                made_of = " + ".join(str(n) for n, _ in f.mix)
                text = f"mix of {made_of}" if mix_slicer(target) else f"→ {t}"
                ttk.Label(left, text=text, foreground=MUTED).grid(row=row, column=3, sticky="w", padx=(8, 0))
                self.merge_vars.append(var)
                continue
            combo = ttk.Combobox(left, textvariable=var, values=heads, width=4, state="readonly")
            combo.grid(row=row, column=3, padx=(8, 0))
            typeahead.attach(combo)
            if target.toolheads == 1:
                combo.configure(state="disabled")
            var.trace_add("write", lambda *_: self.refresh_heads())
            self.merge_vars.append(var)
        ttk.Label(left, text=f"→ {word.lower()}", foreground=MUTED).grid(row=0, column=3, sticky="w", padx=(8, 0))

    def finish_plan(self, source: Path, target, plan):
        self.pause_swap = tk.BooleanVar(value=False)
        self.swap_frame = ttk.Frame(self.plan_frame)
        self.split_offer = None
        self.swap_frame.pack(fill="x")
        self.check_swaps(source, target, plan)

        buttons = ttk.Frame(self.plan_frame, padding=(0, 6, 0, 0))
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Convert", command=self.convert_plan).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.close_plan).pack(side="right", padx=6)
        note = target.note or ("Colours sharing a toolhead print in that toolhead's filament."
                               if target.toolheads > 1 else "")
        self.plan_note = ttk.Label(buttons, text=note, foreground=MUTED, wraplength=self.px(520))
        self.plan_note.pack(side="left")
        check = (f"Check the {target.slot_word.lower()}s and their filaments, then Convert."
                 if target.toolheads > 1 else "Check the filament, then Convert.")
        self.status.configure(text=check, fg=MUTED, font=ui_font(9))

    def check_swaps(self, source: Path, target, plan):
        """in the background: can every colour be kept by pausing to swap spools?
        if so, offer it (off by default; it needs someone at the printer)"""
        used = len(needed(plan.filaments))
        if used <= target.toolheads:
            return

        plates = len(getattr(self, "plate_vars", []))

        def work():
            return (swap_layout(source, target, plan),
                    plates > 1 and split_keeps_colours(source, target, plan))

        def done(found):
            layout, split = found
            if layout:
                self.offer_swaps(plan, layout, used)
            if split:
                self.offer_split(plan)

        self.background(work, done=done)

    def offer_split(self, plan):
        """every plate fits the printer on its own: a file per plate keeps every colour"""
        if getattr(self, "whole_plan", None) is not plan or not self.swap_frame.winfo_exists():
            return  # another file or printer since
        target = self.plan_target
        self.split_offer_text = (f"Every plate prints {target.toolheads} colours or fewer on its own, "
                                 "so one file per plate keeps every colour instead of merging them.")
        row = ttk.Frame(self.swap_frame)
        row.pack(anchor="w", fill="x", pady=(6, 0))

        def use():
            self.split_plates.set(True)
            self.split_offer.configure(state="disabled", text="One file per plate ✓")
        self.split_offer = ttk.Button(row, text="Use one file per plate", command=use)
        self.split_offer.pack(side="left")
        ttk.Label(row, text=self.split_offer_text, foreground=MUTED, wraplength=self.px(600), justify="left"
                  ).pack(side="left", padx=(8, 0))

    def offer_swaps(self, plan, layout: list[int], used: int):
        if getattr(self, "whole_plan", None) is not plan or not self.swap_frame.winfo_exists():
            return  # another file or printer since
        word = self.plan_target.slot_word.lower()

        plain_note = self.plan_note.cget("text")

        def toggled():
            if self.pause_swap.get():
                self.merge_before_swap = self.current_merge()
                chosen = layout
                self.plan_note.configure(text=f"Colours sharing a {word} are swapped at a pause where "
                                              "they never print at the same height.")
            else:
                chosen = getattr(self, "merge_before_swap", None) or self.plan.merge
                self.plan_note.configure(text=plain_note)
            for var, head in zip(self.merge_vars, chosen):
                var.set(str(head))

        ttk.Checkbutton(self.swap_frame, variable=self.pause_swap, command=toggled,
                        text=f"Pause to swap filament instead of merging colours (keeps all {used} colours)"
                        ).pack(anchor="w", pady=(6, 0))
        ttk.Label(self.swap_frame, foreground=MUTED, wraplength=self.px(760), justify="left",
                  text=f"Some colours never print at the same height, so they can share a {word}: the "
                       f"print pauses where the next colour starts, you change the spool and carry on."
                  ).pack(anchor="w", padx=(22, 0))

    def show_thumbnail(self, box, source: Path, pictures):
        """the plate picture the project carries, so you can see it's the right file"""
        images = []
        for data in pictures:
            if data is None:   # a plate with nothing on it
                continue
            try:
                images.append(tk.PhotoImage(data=base64.b64encode(data).decode("ascii")))
            except tk.TclError:
                continue
        self.plate_images = images  # tk drops images nobody holds
        if not images:
            return
        first = images[0]
        small = first.subsample(max(1, math.ceil(max(first.width(), first.height()) / self.px(110))))
        self.plate_images = images + [small]
        frame = ttk.Frame(box)
        frame.pack(anchor="n")
        pic = tk.Label(frame, image=small, cursor="hand2", bd=1, relief="solid", bg="#ffffff")
        pic.pack()
        pic.bind("<Button-1>", lambda e: self.show_plates(source, images))
        more = f"Plate 1 of {len(images)}\nclick to enlarge" if len(images) > 1 else "click to enlarge"
        ttk.Label(frame, text=more, foreground=MUTED, font=ui_font(8), justify="center").pack(pady=(3, 0))

    def show_plates(self, source: Path, images):
        # only ever one: clicking again brings it forward, another file's replaces it
        old = getattr(self, "plates_window", None)
        if old is not None and old.winfo_exists():
            if getattr(self, "plates_source", None) == source:
                old.deiconify()
                old.lift()
                old.focus_set()
                return
            old.destroy()
        self.plates_source = source
        win = self.popup()
        win.title(source.name)
        win.transient(self.root)
        shown = [0]
        pic = tk.Label(win, image=images[0], bg="#ffffff")
        pic.pack(padx=12, pady=(12, 6))
        bar = ttk.Frame(win, padding=(12, 0, 12, 12))
        bar.pack(fill="x")
        caption = ttk.Label(bar, foreground=MUTED)

        labels = getattr(self, "plate_labels", [])
        ticks = getattr(self, "plate_vars", [])
        # one tick per picture only when each plate has its picture
        tick = ttk.Checkbutton(bar, text="Convert this plate") if len(ticks) == len(images) > 1 else None

        def go(step: int):
            shown[0] = (shown[0] + step) % len(images)
            pic.configure(image=images[shown[0]])
            name = labels[shown[0]].partition(": ")[2] if shown[0] < len(labels) else ""
            caption.configure(text=f"Plate {shown[0] + 1} of {len(images)}" + (f": {name}" if name else ""))
            if tick is not None:
                tick.configure(variable=ticks[shown[0]])
        if len(images) > 1:
            ttk.Button(bar, text="<", width=3, command=lambda: go(-1)).pack(side="left")
            caption.pack(side="left", padx=10)
            ttk.Button(bar, text=">", width=3, command=lambda: go(1)).pack(side="left")
            if tick is not None:
                tick.pack(side="left", padx=(14, 0))
            go(0)
            win.bind("<Left>", lambda e: go(-1))
            win.bind("<Right>", lambda e: go(1))
        ttk.Button(bar, text="Close", command=win.destroy).pack(side="right")
        win.bind("<Escape>", lambda e: win.destroy())
        self.plates_window = win

    def show_plate_choice(self, side):
        """a tick per plate, and whether each plate gets its own file"""
        if len(self.plate_vars) < 2:
            return
        frame = ttk.Frame(side)
        frame.pack(anchor="w", pady=(8, 0))
        ttk.Label(frame, text="Plates", font=ui_font(9, "bold")).grid(row=0, column=0, columnspan=4, sticky="w")
        for i, var in enumerate(self.plate_vars):
            row, col = divmod(i, 4)
            ttk.Checkbutton(frame, text=str(i + 1), variable=var, width=3).grid(row=row + 1, column=col, sticky="w")
            var.trace_add("write", lambda *_: self.plates_changed())
        rows = (len(self.plate_vars) + 3) // 4
        ttk.Checkbutton(frame, text="One file per plate", variable=self.split_plates).grid(
            row=rows + 1, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.plates_note = ttk.Label(frame, foreground=MUTED, font=ui_font(8))
        self.plates_note.grid(row=rows + 2, column=0, columnspan=4, sticky="w")
        self.plates_changed()

    def chosen_plates(self) -> list[int]:
        return [i + 1 for i, v in enumerate(getattr(self, "plate_vars", [])) if v.get()]

    def plates_changed(self):
        chosen, total = len(self.chosen_plates()), len(self.plate_vars)
        text = "all plates" if chosen == total else f"{chosen} of {total} plates" if chosen else "no plates ticked"
        self.plates_note.configure(text=text, foreground=WARN_COLOUR if not chosen else MUTED)
        # ticking a few plates in a row only works the colours out once
        if getattr(self, "replan_job", None):
            self.root.after_cancel(self.replan_job)
        self.replan_job = self.root.after(300, self.replan_plates)

    def replan_plates(self):
        """with more colours than toolheads, the ticked plates may need fewer: show
        the colours just those plates print. a layout chosen by hand, or swapping at
        pauses, stays as it is"""
        self.replan_job = None
        whole = getattr(self, "whole_plan", None)
        if whole is None or self.plan is None or not getattr(self, "merge_vars", None):
            return
        if sum(f.used for f in whole.filaments) <= self.plan_target.toolheads:
            return
        if self.pause_swap.get() or self.current_merge() != self.plan.merge:
            return
        chosen = self.chosen_plates()
        if not chosen or len(chosen) == len(self.plate_vars):
            self.apply_plan(whole)
            return
        source, target = self.plan_source, self.plan_target
        token = self.replan_token = object()

        def done(new):
            if self.replan_token is token and self.whole_plan is whole and self.plan is not None:
                self.apply_plan(new)

        self.background(lambda: plan_for_plates(source, target, whole, chosen), done=done)

    def apply_plan(self, plan):
        if plan is self.plan or self.current_merge() != self.plan.merge:
            return   # the same, or changed by hand while it was worked out
        self.plan = plan
        self.show_colours()
        self.refresh_heads()
        # swapping at pauses only matters while there are too many colours
        if sum(f.used for f in plan.filaments) <= self.plan_target.toolheads:
            self.swap_frame.pack_forget()
        elif not self.swap_frame.winfo_ismapped():
            self.swap_frame.pack(fill="x", after=self.plan_box)

    def current_merge(self) -> list[int]:
        return [int(v.get()) for v in self.merge_vars]

    def refresh_heads(self):
        plan, merge = self.plan, self.current_merge()
        word = self.plan_target.slot_word
        for child in self.heads_frame.winfo_children():
            child.destroy()
        ttk.Label(self.heads_frame, text=f"{word} presets", font=ui_font(9, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        ttk.Label(self.heads_frame, text="click a colour to change it", foreground=MUTED).grid(
            row=0, column=2, sticky="e")
        by_name = {v: k for k, v in self.preset_names.items()}
        row = 0
        for t in sorted(set(merge)):
            row += 1
            colour = self.head_colours.get(t, lead_colour(plan, merge, t))
            swatch = tk.Label(self.heads_frame, width=2, bg=colour, cursor="hand2",
                              relief="raised" if t in self.head_colours else "solid", bd=1)
            swatch.grid(row=row, column=0, padx=(0, 6), pady=1)
            swatch.bind("<Button-1>", lambda e, t=t: self.colour_menu(t, e.widget))
            ttk.Label(self.heads_frame, text=f"{word} {t}").grid(row=row, column=1, sticky="w")
            var = self.head_vars.get(t)
            if var is None:
                var = self.head_vars[t] = tk.StringVar()
                var.trace_add("write", lambda *_, t=t: self._quiet or self.head_user_set.add(t))
                var.trace_add("write", lambda *_, t=t: self.update_cog(t))
            note = ""
            if t not in self.head_user_set:
                name, note = suggest(plan, merge, t)
                # the filament last picked for this toolhead, when it's the same material
                usual = self.usual.get(str(t))
                if (usual and usual != name and usual in by_name
                        and self.preset_types.get(usual) == self.preset_types.get(name)):
                    name, note = usual, ""
                    self.head_usual.add(t)
                else:
                    self.head_usual.discard(t)
                self._quiet = True
                var.set(by_name.get(name, ""))
                self._quiet = False
            presets = ttk.Combobox(self.heads_frame, textvariable=var, values=list(self.preset_names),
                                   width=30, state="readonly")
            presets.grid(row=row, column=2, sticky="we", padx=(8, 0), pady=1)
            typeahead.attach(presets)
            cog = tk.Label(self.heads_frame, text="⚙", cursor="hand2", font=ui_font(12),
                           **({"bg": self.bg} if self.bg else {}))
            cog.grid(row=row, column=3, padx=(4, 0))
            cog.bind("<Button-1>", lambda e, t=t: self.price_dialog(t))
            self.cogs[t] = cog
            self.update_cog(t)
            if note:  # e.g. no TPU preset, so PLA was used
                row += 1
                ttk.Label(self.heads_frame, text=f"⚠ {note}", foreground=WARN_COLOUR).grid(
                    row=row, column=2, sticky="w", padx=(8, 0))

    # --- filament prices ---------------------------------------------------

    def head_preset(self, t: int) -> str | None:
        return self.preset_names.get(self.head_vars[t].get())

    def price_of(self, preset: str | None) -> tuple[float | None, bool]:
        """(price per kg, whether it's yours rather than the preset's)"""
        if preset in self.prices:
            return self.prices[preset], True
        return self.preset_costs.get(preset or ""), False

    def update_cog(self, t: int):
        cog = self.cogs.get(t)
        if cog is None or not cog.winfo_exists():
            return
        price, yours = self.price_of(self.head_preset(t))
        cog.configure(fg=BRAND_BLUE if yours else MUTED)
        where = "your price" if yours else "from the filament preset"
        cog.tooltip = (f"{money(price, self.currency_symbol())}/kg, {where}. Click to change it."
                       if price else "No price. Click to set one.")
        tooltip(cog)

    def currency_symbol(self) -> str:
        return self.settings.get("currency") or regional_currency()

    def price_dialog(self, t: int):
        """change the price of the filament on toolhead t, for every project"""
        preset = self.head_preset(t)
        if not preset:
            return
        # one at a time: the same cog again brings it forward, another cog swaps it
        old = getattr(self, "price_window", None)
        if old is not None and old.winfo_exists():
            if getattr(self, "price_head", None) == t:
                old.deiconify()
                old.lift()
                old.focus_set()
                return
            old.destroy()
        self.price_head = t
        win = self.popup()
        win.title("Filament price")
        win.resizable(False, False)
        win.transient(self.root)
        self.price_window = win
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=preset, font=ui_font(10, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        own = self.preset_costs.get(preset)
        currency = tk.StringVar(value=self.currency_symbol())
        ttk.Label(box, foreground=MUTED, text=(f"The preset's price: {money(own, currency.get())} per kg" if own
                                               else "The preset has no price.")).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(2, 10))
        ttk.Label(box, text="Price per kg").grid(row=2, column=0, sticky="w")
        current, yours = self.price_of(preset)
        value = tk.StringVar(value=f"{current:g}" if current else "")
        entry = ttk.Entry(box, textvariable=value, width=10, justify="right")
        entry.grid(row=2, column=1, sticky="w", padx=(8, 0))
        entry.focus_set()
        entry.select_range(0, "end")
        ttk.Label(box, text="Currency").grid(row=3, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(box, textvariable=currency, width=6, justify="center").grid(
            row=3, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
        problem = ttk.Label(box, foreground=FAIL_COLOUR)
        problem.grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Label(box, foreground=MUTED, font=ui_font(8), wraplength=self.px(300), justify="left",
                  text="PlateShift only reads the price from your slicer's filament profile. A price "
                       "changed here is used by PlateShift and saved in converted files, but the "
                       "profile itself isn't changed.").grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))

        def done(price: float | None, reset: bool = False):
            if reset:
                self.prices.pop(preset, None)
            elif price is not None:
                self.prices[preset] = price
            symbol = currency.get().strip()
            if symbol:
                self.settings["currency"] = symbol
            self.settings["filament_prices"] = dict(sorted(self.prices.items()))
            save_settings(self.settings)
            for other in self.cogs:
                self.update_cog(other)
            win.destroy()

        def ok(_event=None):
            text = value.get().strip()
            if not text:
                return done(None, reset=True)
            price = parse_price(text)
            if price is None:
                problem.configure(text="That isn't a price; type a number like 350.")
                return
            done(price)
        buttons = ttk.Frame(box)
        buttons.grid(row=6, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="OK", command=ok).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right", padx=6)
        if yours:
            ttk.Button(buttons, text="Use the preset's price", command=lambda: done(None, reset=True)).pack(
                side="right")
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())

    # --- toolhead colours --------------------------------------------------

    def _swatch_image(self, colour: str) -> tk.PhotoImage:
        w, h = self.px(18), self.px(12)
        img = tk.PhotoImage(width=w, height=h)
        img.put("#666666", to=(0, 0, w, h))
        img.put(colour, to=(1, 1, w - 1, h - 1))
        self._menu_images.append(img)  # tk drops images nobody holds
        return img

    def colour_menu(self, t: int, widget):
        original = lead_colour(self.plan, self.current_merge(), t)
        current = self.head_colours.get(t, original)
        self._menu_images = []
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label=f"  Designer's colour  {original}", image=self._swatch_image(original),
                         compound="left", command=lambda: self.set_head_colour(t, None))
        recent = [c for c in self.settings.get("recent_colours", []) if c != original]
        if recent:
            menu.add_separator()
            for c in recent:
                menu.add_command(label=f"  {c}", image=self._swatch_image(c), compound="left",
                                 command=lambda c=c: self.set_head_colour(t, c))
        menu.add_separator()
        menu.add_command(label="  Choose…", command=lambda: self.pick_colour(t, current))
        menu.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height())

    def pick_colour(self, t: int, current: str):
        word = self.plan_target.slot_word.lower()
        _, chosen = colorchooser.askcolor(color=current, parent=self.root, title=f"Colour for {word} {t}")
        if chosen:
            self.set_head_colour(t, chosen.upper())

    def set_head_colour(self, t: int, colour: str | None):
        original = lead_colour(self.plan, self.current_merge(), t)
        if colour is None or colour == original:
            self.head_colours.pop(t, None)
        else:
            self.head_colours[t] = colour
            recent = [colour] + [c for c in self.settings.get("recent_colours", []) if c != colour]
            self.settings["recent_colours"] = recent[:10]
            save_settings(self.settings)
        self.refresh_heads()
