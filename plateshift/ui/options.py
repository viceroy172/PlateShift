# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Options tab, new versions, problem reports and adding printers."""

from __future__ import annotations

import sys
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk

from .. import (
    REPO_URL,
    __version__,
    bugreport,
    camera,
    catalogue,
    integration,
    sendprint,
    typeahead,
    updates,
)
from ..convert import (
    default_output,
    process_choices,
    unique_output,
)
from ..printers import TARGETS
from ..slicers import CAN_TEST, test_slicer
from ..slicers import show_in_folder as reveal
from .common import (
    AUTO_PROCESS,
    BRAND_BLUE,
    BRAND_DARK,
    BRAND_MUTED,
    BRAND_TEXT,
    MUTED,
    OK_COLOUR,
    WARN_COLOUR,
    _display,
    _ignore,
    _model_name,
    monitor_box,
    mono_font,
    save_settings,
    ui_font,
)


class Options:
    """The Options tab, new versions, problem reports and adding printers. Mixed into App."""

    # --- options: open with, the downloads folder ---------------------------

    def options(self):
        self.show_tab("options")

    def build_options(self):
        """the options tab, made afresh each time it's opened: the camera address is the
        chosen printer's"""
        for child in self.options_page.winfo_children():
            child.destroy()
        win = self.root
        box = ttk.Frame(self.options_page, padding=16)
        box.pack(fill="both", expand=True)
        cam = self.build_printers(box)
        ttk.Separator(box).pack(fill="x", pady=12)
        self.build_colour_options(box)
        ttk.Separator(box).pack(fill="x", pady=12)

        ttk.Label(box, text="Open 3MF files with PlateShift", font=ui_font(10, "bold")).pack(anchor="w")
        state = ttk.Label(box, foreground=MUTED, wraplength=self.px(440), justify="left")
        state.pack(anchor="w", pady=(2, 6))
        row = ttk.Frame(box)
        row.pack(anchor="w")

        def refresh():
            if sys.platform == "darwin":
                state.configure(text="On a Mac, PlateShift is already in Finder's Open With menu for 3MF files.")
                return
            on = integration.has_open_with()
            state.configure(text=("PlateShift is in the Open with list for 3MF files. Your default app for them "
                                  "hasn't changed." if on else
                                  "Adds PlateShift to the Open with list when you right-click a 3MF file. "
                                  "Your default app for 3MF files doesn't change."))
            add.configure(state="disabled" if on else "normal")
            remove.configure(state="normal" if on else "disabled")

        def change(fn):
            try:
                fn()
            except OSError as exc:
                messagebox.showerror("PlateShift options", f"That didn't work: {exc}", parent=win)
            refresh()
        add = ttk.Button(row, text="Add to Open with", command=lambda: change(integration.add_open_with))
        remove = ttk.Button(row, text="Remove", command=lambda: change(integration.remove_open_with))
        if sys.platform != "darwin":
            add.pack(side="left")
            remove.pack(side="left", padx=(6, 0))
        refresh()

        ttk.Separator(box).pack(fill="x", pady=12)
        ttk.Label(box, text="New downloads", font=ui_font(10, "bold")).pack(anchor="w")
        watch = tk.BooleanVar(value=bool(self.settings.get("watch_downloads")))
        ttk.Checkbutton(box, variable=watch, text="Open new 3MF downloads in PlateShift while it's open").pack(
            anchor="w", pady=(4, 0))
        ttk.Label(box, foreground=MUTED, wraplength=self.px(440), justify="left",
                  text=f"Watches {integration.downloads_folder()}. When a 3MF file finishes downloading, "
                       "for example from MakerWorld, Printables or Creality Cloud, PlateShift comes forward with it ready to "
                       "convert.").pack(
            anchor="w", pady=(2, 0))

        def watch_changed(*_):
            self.settings["watch_downloads"] = watch.get()
            save_settings(self.settings)
            self.start_watching() if watch.get() else self.stop_watching()
        watch.trace_add("write", watch_changed)
        ttk.Separator(box).pack(fill="x", pady=12)
        ttk.Label(box, text="Load sheet", font=ui_font(10, "bold")).pack(anchor="w")
        sheet = tk.BooleanVar(value=bool(self.settings.get("load_sheet", True)))
        ttk.Checkbutton(box, variable=sheet, text="Save a load sheet beside each converted file").pack(
            anchor="w", pady=(4, 0))
        ttk.Label(box, foreground=MUTED, wraplength=self.px(440), justify="left",
                  text="A short text file saying which filament to load in each toolhead or slot, "
                       "when to swap spools, and after a test slice how much each one uses. "
                       "Only for prints with more than one filament.").pack(anchor="w", pady=(2, 0))

        def sheet_changed(*_):
            self.settings["load_sheet"] = sheet.get()
            save_settings(self.settings)
        sheet.trace_add("write", sheet_changed)
        ttk.Separator(box).pack(fill="x", pady=12)
        ttk.Label(box, text="New versions", font=ui_font(10, "bold")).pack(anchor="w")
        check = tk.BooleanVar(value=bool(self.settings.get("check_updates")))
        ttk.Checkbutton(box, variable=check, text="Check once a day for a new version of PlateShift").pack(
            anchor="w", pady=(4, 0))
        ttk.Label(box, foreground=MUTED, wraplength=self.px(440), justify="left",
                  text="Off unless you switch it on. When it's on, PlateShift asks GitHub for the number of the "
                       "newest PlateShift release, and nothing else. It never downloads or installs anything: "
                       "a new version is shown at the top of the window, with a link to it.").pack(
            anchor="w", pady=(2, 0))
        row = ttk.Frame(box)
        row.pack(anchor="w", pady=(4, 0))
        ttk.Button(row, text="Check now", command=lambda: self.check_for_updates(now=True)).pack(side="left")
        self.update_status = ttk.Label(row, foreground=MUTED)
        self.update_status.pack(side="left", padx=(8, 0))

        def check_changed(*_):
            self.settings["check_updates"] = check.get()
            save_settings(self.settings)
            self.check_for_updates()
        check.trace_add("write", check_changed)
        self.options_vars = {"watch": watch, "sheet": sheet, "camera": cam,
                             "notify": self.notify_var, "updates": check, "update_status": self.update_status,
                             "check_now": lambda: self.check_for_updates(now=True)}  # for tests

    def printers_listed(self) -> list:
        """the printers the Printers section lists: the one chosen, those with an address saved,
        and those you added"""
        hosts = self.settings.get("printer_hosts") or {}
        mine = {t.key for t in self.my_printers()}
        chosen = self.target()
        return [t for t in self.targets if t.key == chosen.key or (hosts.get(t.key) or {}).get("host")
                or t.key in mine]

    def build_printers(self, box) -> tk.BooleanVar:
        """everything about each printer in one place: its profiles, its address for sending and
        its camera. returns the chosen printer's camera switch"""
        head = ttk.Frame(box)
        head.pack(fill="x")
        ttk.Label(head, text="Printers", font=ui_font(10, "bold")).pack(side="left")
        ttk.Label(head, foreground=MUTED, text="Its profiles, its address for sending, its camera.").pack(
            side="left", padx=(10, 0))
        table = ttk.Frame(box)
        table.pack(fill="x", pady=(6, 0))
        for column, title in enumerate(("Printer", "Profiles", "Network", "Camera", "")):
            ttk.Label(table, text=title, foreground=MUTED).grid(row=0, column=column, sticky="w", padx=(0, 18))
        ttk.Separator(table).grid(row=1, column=0, columnspan=5, sticky="we", pady=(2, 4))
        hosts = self.settings.get("printer_hosts") or {}
        hidden = set(self.settings.get("camera_hidden") or [])
        cams_on = bool(self.settings.get("show_camera", True))
        mine = {t.key for t in self.my_printers()}
        chosen_cam = tk.BooleanVar(value=False)
        self.printer_rows = {}
        for row, target in enumerate(self.printers_listed(), start=2):
            cells: dict = {}
            ttk.Label(table, text=target.label).grid(row=row, column=0, sticky="w", padx=(0, 18), pady=3)
            profiles = cells["profiles"] = ttk.Label(table, text="checking…", foreground=MUTED)
            profiles.grid(row=row, column=1, sticky="w", padx=(0, 18))
            self.background(lambda t=target: self.library(t),
                            done=lambda _, label=profiles: label.winfo_exists() and label.configure(
                                text="✓ found", foreground=OK_COLOUR),
                            failed=lambda exc, label=profiles: label.winfo_exists() and label.configure(
                                text="⚠ not found" if isinstance(exc, FileNotFoundError) else "✓ found",
                                foreground=WARN_COLOUR if isinstance(exc, FileNotFoundError) else OK_COLOUR))
            host = (hosts.get(target.key) or {}).get("host", "")
            networked = bool(sendprint.kind_for(target.vendor, target.key) or camera.kind_for(target))
            if not networked:
                status = "sending not offered"
            elif not host:
                status = "no address yet"
            else:
                heard = (target.key, host) in getattr(self, "heard", {})
                status = f"{host} · " + ("answering" if heard else "not answered yet")
            cells["network"] = ttk.Label(table, text=status, foreground=MUTED if not host else "")
            cells["network"].grid(row=row, column=2, sticky="w", padx=(0, 18))
            if camera.kind_for(target):
                var = cells["camera"] = tk.BooleanVar(value=cams_on and target.key not in hidden)
                ttk.Checkbutton(table, variable=var, text="Show").grid(row=row, column=3, sticky="w", padx=(0, 18))
                var.trace_add("write", lambda *_, t=target, v=var: self.camera_switched(t, v.get()))
                if target.key == self.target().key:
                    chosen_cam = var
            else:
                ttk.Label(table, text="—", foreground=MUTED).grid(row=row, column=3, sticky="w", padx=(0, 18))
            actions = ttk.Frame(table)
            actions.grid(row=row, column=4, sticky="e")
            if networked:
                cells["edit"] = ttk.Button(actions, text="Edit…", command=lambda t=target: self.edit_printer(t))
                cells["edit"].pack(side="left")
            if target.key in mine:
                cells["remove"] = ttk.Button(actions, text="Remove", command=lambda t=target: self.remove_printer(t))
                cells["remove"].pack(side="left", padx=(6, 0))
            self.printer_rows[target.key] = cells
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="Add printer…", command=self.printer_wizard).pack(side="left")
        ttk.Label(row, foreground=MUTED, text="Edit… holds the address, serial number and check code Send uses.").pack(
            side="left", padx=(10, 0))
        self.notify_var = told = tk.BooleanVar(value=bool(self.settings.get("notify_prints", True)))
        ttk.Checkbutton(box, variable=told, text="Tell me when a print finishes, is cancelled or stops with an "
                                                 "error").pack(anchor="w", pady=(8, 0))

        def told_changed(*_):
            self.settings["notify_prints"] = told.get()
            save_settings(self.settings)
        told.trace_add("write", told_changed)
        return chosen_cam

    def build_colour_options(self, box):
        """colour prints: your own colours, calibrated for the filaments you have"""
        ttk.Label(box, text="Colour prints", font=ui_font(10, "bold")).pack(anchor="w")
        mine = self.settings.get("my_colours") or []
        ttk.Label(box, foreground=MUTED, wraplength=self.px(560), justify="left",
                  text=("Your colours: " + "; ".join(f"{e.get('name')} ({e.get('made', '')})" for e in mine))
                  if mine else "The bundled colours were measured with particular brands. Calibrate for the "
                               "filaments you have: print a card, photograph it, and PlateShift measures it.").pack(
            anchor="w", pady=(2, 6))
        row = ttk.Frame(box)
        row.pack(anchor="w")
        ttk.Button(row, text="Make a colour print…", command=self.colour_print).pack(side="left")
        ttk.Button(row, text="Calibrate colours…", command=self.calibrate).pack(side="left", padx=(6, 0))

    def camera_switched(self, target, on: bool):
        hidden = [k for k in self.settings.get("camera_hidden") or [] if k != target.key]
        if not on:
            hidden.append(target.key)
        self.settings["camera_hidden"] = hidden
        self.settings["show_camera"] = True    # now said printer by printer
        save_settings(self.settings)
        self.camera_tick()

    # --- a new version ---------------------------------------------------------

    def check_for_updates(self, now: bool = False):
        """ask GitHub for the newest release, in the background: once a day when switched
        on, or now when asked from Options. nothing is sent while it's off"""
        if not now:
            # looked at again every hour, for a window left open for days; it only asks
            # once a day has passed
            if getattr(self, "update_job", None):
                self.root.after_cancel(self.update_job)
            self.update_job = self.root.after(3600 * 1000, self.check_for_updates)
        if not (now or updates.due(self.settings)):
            return
        if self.update_status is not None and self.update_status.winfo_exists():
            self.update_status.configure(text="Asking GitHub…")
        self.settings["update_checked"] = time.time()
        save_settings(self.settings)

        self.background(updates.latest, done=self.update_answer)

    def update_answer(self, found):
        if found and updates.newer(found[0]):
            version, self.update_page = found
            self.update_note.configure(text=f"PlateShift {version} is out: see what's new and download it")
            if not self.update_note.winfo_manager():
                self.update_note.pack(anchor="w", padx=12, before=self.tabs)
            text = f"PlateShift {version} is out (you have {__version__})."
        else:
            text = (f"You have the newest PlateShift, {__version__}." if found
                    else "GitHub didn't answer; it'll ask again later.")
        if self.update_status is not None and self.update_status.winfo_exists():
            self.update_status.configure(text=text)

    def start_watching(self, folder: Path | None = None):
        self.watcher = integration.DownloadWatcher(folder or integration.downloads_folder(),
                                                   [t.suffix for t in self.targets])
        self.root.after(2000, self.watch_tick)

    def stop_watching(self):
        self.watcher = None

    def watch_instance(self, one) -> None:
        """files that starting plateshift again handed over (open with on a 3MF, or the
        program started twice): they open here, and the window comes forward"""
        self.instance = one
        self.handed_over: list[list[Path]] = []
        self.root.after(500, self.handover_tick)

    def handover_tick(self):
        one = getattr(self, "instance", None)
        if one is None:
            return
        for files in one.take():
            self.bring_forward()
            if files:
                self.handed_over.append(files)
        if self.handed_over and not self.busy:
            self.handle_files(self.handed_over.pop(0))   # one at a time; busy, the rest wait
        self.root.after(500, self.handover_tick)

    def watch_tick(self):
        watcher = self.watcher
        if watcher is None:
            return
        for path in watcher.check():
            self.write(f"New download: {path.name}")
            self.bring_forward()
            if not self.busy:
                self.handle_files([path])
                break  # one at a time; the next check offers the rest
            watcher.done.discard(path)   # busy: offer it again later
        if self.watcher is watcher:
            self.root.after(2000, self.watch_tick)

    def popup(self, size: tuple[int, int] | None = None) -> tk.Toplevel:
        """a new window, shown centred on the main one once it's been filled in
        (hidden till then, so it doesn't flash up in the corner first)"""
        win = tk.Toplevel(self.root)
        win.withdraw()
        if size:
            win.geometry("{}x{}".format(*size))
        win.after_idle(lambda: self.centre(win, size))
        return win

    def centre(self, win: tk.Toplevel, size: tuple[int, int] | None = None):
        if not win.winfo_exists():
            return
        win.update_idletasks()
        # its own size, or as big as its contents
        w, h = size or (win.winfo_reqwidth(), win.winfo_reqheight())
        root = self.root
        # winfo_x is the outside of the frame, which is what geometry places
        x = root.winfo_x() + (root.winfo_width() - w) // 2
        y = root.winfo_y() + (root.winfo_height() - h) // 2
        # keep it on the screen the window is on, title bar and all
        left, top, right, bottom = monitor_box(root)
        x = max(left, min(x, right - w - 16))
        y = max(top, min(y, bottom - h - 80))
        win.geometry(f"+{x}+{y}")
        win.deiconify()

    def bring_forward(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    # --- problem reports ---------------------------------------------------

    def report_problem(self):
        """zip the last run's files with the log, then open a new GitHub issue to attach it to"""
        files = [f for f in getattr(self, "last_run", []) if Path(f).is_file()]
        log = self.log.get("1.0", "end")
        # what the report is of: its own "saved" lines in the log don't count
        what_for = (tuple(map(str, files)),
                    tuple(line for line in log.splitlines()
                          if line.strip() and not line.startswith("Problem report saved:")))
        made = getattr(self, "last_report", None)
        if made and made[0] == what_for and made[1].exists():
            # nothing new since: one report is enough
            if messagebox.askyesno("Report a problem",
                                   f"You've already made a report for this: {made[1].name}\n\n"
                                   "Show it again and open the GitHub issue page?", parent=self.root):
                reveal(made[1])
                webbrowser.open(made[2])
            return
        what = (f"the {len(files)} project file{'s' if len(files) != 1 else ''} from the last conversion, "
                if files else "")
        if not messagebox.askokcancel(
                "Report a problem",
                f"PlateShift will make a zip with {what}the log, version details and your PlateShift "
                "settings, so the problem can be looked into.\n\nNothing is sent anywhere. Your browser then "
                "opens a new GitHub issue, and you choose whether to attach the zip.", parent=self.root):
            return
        about = bugreport.details(self.target().label, {s.label: str(s.exe) for s in self.slicers.values()})
        folder = Path(files[0]).parent if files else Path.home()
        try:
            # printer addresses and check codes stay private
            shared = {k: v for k, v in self.settings.items() if k != "printer_hosts"}
            path = bugreport.make(folder, files, log, about, shared)
        except OSError as exc:
            messagebox.showerror("Report a problem", f"Couldn't make the zip: {exc}", parent=self.root)
            return
        link = bugreport.issue_url("Problem: ", about)
        self.last_report = (what_for, Path(path), link)
        self.write(f"Problem report saved: {path}\n")
        reveal(path)
        webbrowser.open(link)

    # --- adding printers ---------------------------------------------------

    def printer_wizard(self):
        """pick a printer from the profiles your slicers have installed"""
        if getattr(self, "wizard_window", None) is not None and self.wizard_window.winfo_exists():
            self.wizard_window.lift()
            return
        win = self.wizard_window = self.popup()
        win.title("Add a printer")
        win.resizable(False, False)
        win.transient(self.root)
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        ttk.Label(box, wraplength=self.px(440), justify="left",
                  text="Choose a printer your slicers have profiles for. It's added to the brand and model "
                       "boxes, and PlateShift converts for it with those profiles.").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        found = catalogue.vendors()
        ttk.Label(box, text="Brand").grid(row=1, column=0, sticky="w")
        brand = tk.StringVar()
        brands = ttk.Combobox(box, textvariable=brand, values=list(found), state="readonly", width=30)
        brands.grid(row=1, column=1, sticky="w", padx=(8, 0))
        typeahead.attach(brands)
        ttk.Label(box, text="Printer").grid(row=2, column=0, sticky="w", pady=(6, 0))
        model = tk.StringVar()
        models = ttk.Combobox(box, textvariable=model, state="readonly", width=40)
        models.grid(row=2, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
        typeahead.attach(models)
        about = ttk.Label(box, foreground=MUTED, wraplength=self.px(440), justify="left")
        about.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=(4, 0))
        slots_label = ttk.Label(box, text="Colours at once")
        slots = tk.StringVar(value="1")
        slots_box = ttk.Spinbox(box, from_=1, to=16, textvariable=slots, width=5)
        slots_hint = ttk.Label(box, foreground=MUTED, wraplength=self.px(440), justify="left",
                               text="More than 1 if a colour unit (AMS, CFS, MMU…) feeds its nozzle.")
        listed: dict[str, catalogue.Machine] = {}
        if not found:
            about.configure(text="No printer profiles found. Install OrcaSlicer, Flash Studio or Creality Print.")

        def brand_picked(*_):
            win.configure(cursor="watch")
            win.update_idletasks()
            try:
                listed.clear()
                listed.update({m.label: m for m in catalogue.machines(brand.get(), found[brand.get()])})
            finally:
                win.configure(cursor="")
            models.configure(values=list(listed))
            model.set(next(iter(listed), ""))

        listed_already = ttk.Label(box, foreground=BRAND_BLUE, wraplength=self.px(440), justify="left")
        add_button: list = []   # made below, with the other buttons

        def chosen():
            """(the printer as it would be added, the one PlateShift lists already or None)"""
            machine = listed.get(model.get())
            if machine is None:
                return None, None
            try:
                colours = int(slots.get()) if machine.nozzles == 1 else machine.nozzles
            except ValueError:
                colours = 1
            target = catalogue.make_target(machine, max(1, min(colours, 16)))
            same = next((t for t in self.targets if t.toolheads == target.toolheads and target.machine in
                         {t.machine, *(m for m, _ in t.alternatives)}), None)
            return target, same

        def show_already(*_):
            # a printer that's in the list already is chosen, not added a second time
            _, same = chosen()
            listed_already.configure(text=f"Already in PlateShift's list as {same.label}: it's chosen, "
                                          "not added again." if same else "")
            if add_button:
                add_button[0].configure(text="Choose" if same else "Add")

        def model_picked(*_):
            machine = listed.get(model.get())
            for w in (slots_label, slots_box, slots_hint):
                w.grid_remove()
            if machine is None:
                about.configure(text="")
                show_already()
                return
            heads = f"{machine.nozzles} toolheads" if machine.nozzles > 1 else "one nozzle"
            about.configure(text=f"{heads} · {machine.nozzle} mm · profiles from {machine.slicer}")
            if machine.nozzles == 1:
                slots_label.grid(row=4, column=0, sticky="w", pady=(8, 0))
                slots_box.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
                slots_hint.grid(row=5, column=1, sticky="w", padx=(8, 0))
            show_already()
        brand.trace_add("write", brand_picked)
        model.trace_add("write", model_picked)
        slots.trace_add("write", show_already)
        listed_already.grid(row=6, column=1, sticky="w", padx=(8, 0), pady=(8, 0))

        def add():
            target, same = chosen()
            if target is None:
                return
            if same is None:
                saved = self.settings.setdefault("my_printers", [])
                saved[:] = [d for d in saved if d.get("key") != target.key] + [catalogue.to_dict(target)]
                save_settings(self.settings)
                self.targets = list(TARGETS) + self.my_printers()
                same = target
            win.destroy()
            self.printer.set(same.label)
            self.show_printer()

        mine = self.my_printers()
        if mine:
            ttk.Separator(box).grid(row=7, column=0, columnspan=3, sticky="we", pady=12)
            ttk.Label(box, text="Printers you added", font=ui_font(9, "bold")).grid(row=8, column=0, columnspan=3,
                                                                                    sticky="w")
            for i, t in enumerate(mine):
                ttk.Label(box, text=t.label).grid(row=9 + i, column=0, columnspan=2, sticky="w", pady=1)
                ttk.Button(box, text="Remove", command=lambda t=t: self.remove_printer(t)).grid(
                    row=9 + i, column=2, sticky="e", pady=1)
        buttons = ttk.Frame(box)
        buttons.grid(row=50, column=0, columnspan=3, sticky="e", pady=(14, 0))
        add_button.append(ttk.Button(buttons, text="Add", command=add))
        add_button[0].pack(side="right")
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())
        show_already()
        self.wizard = {"brand": brand, "model": model, "slots": slots, "add": add,  # for tests
                       "button": add_button[0], "already": listed_already}

    def remove_printer(self, target):
        saved = self.settings.get("my_printers", [])
        saved[:] = [d for d in saved if d.get("key") != target.key]
        save_settings(self.settings)
        self.targets = list(TARGETS) + self.my_printers()
        if self.printer.get() == target.label:
            self.printer.set(self.targets[0].label)
        self.show_printer()
        if getattr(self, "wizard_window", None) is not None and self.wizard_window.winfo_exists():
            self.wizard_window.destroy()
            self.printer_wizard()

    def licences(self):
        """PlateShift's licence and those of what the app carries with it"""
        if getattr(self, "licences_window", None) is not None and self.licences_window.winfo_exists():
            self.licences_window.lift()
            return
        from ..licence_texts import LICENCES
        win = self.licences_window = self.popup((820, 560))
        win.title("PlateShift licences")
        win.minsize(self.px(560), self.px(360))
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)
        box.rowconfigure(0, weight=1)
        names = tk.Listbox(box, width=16, exportselection=False, activestyle="none", font=ui_font(10))
        for name, _, _ in LICENCES:
            names.insert("end", name)
        names.grid(row=0, column=0, sticky="ns", padx=(0, 10))
        right = ttk.Frame(box)
        right.grid(row=0, column=1, sticky="nsew")
        summary = ttk.Label(right, font=ui_font(9, "bold"), wraplength=self.px(600), justify="left")
        summary.pack(anchor="w", pady=(0, 6))
        text = tk.Text(right, wrap="word", font=mono_font(9), relief="solid", bd=1, padx=8, pady=6)
        scroll = ttk.Scrollbar(right, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        notice = (f"PlateShift {__version__}\nCopyright (C) 2026 PlateShift contributors\n{REPO_URL}\n\n"
                  "This program is free software: you can redistribute it and/or modify it under the terms "
                  "of the GNU Affero General Public License as published by the Free Software Foundation, "
                  "either version 3 of the License, or (at your option) any later version.\n\n"
                  "This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; "
                  "without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. "
                  "See the GNU Affero General Public License below for more details.\n\n"
                  "The source code of this version is at the address above.\n\n" + "─" * 40 + "\n\n")

        def show(_event=None):
            picked = names.curselection()
            index = picked[0] if picked else 0
            name, about, body = LICENCES[index]
            summary.configure(text=f"{name}: {about}")
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("1.0", (notice if index == 0 else "") + body)
            text.configure(state="disabled")
            text.yview_moveto(0)
        names.bind("<<ListboxSelect>>", show)
        names.selection_set(0)
        show()
        ttk.Button(box, text="Close", command=win.destroy).grid(row=1, column=1, sticky="e", pady=(10, 0))
        win.bind("<Escape>", lambda e: win.destroy())

    def slicer_for_testing(self, target):
        """the slicer you'll open the file in, when it can slice from the command line
        and has the printer; else the first of the printer's slicers that can"""
        chosen = self.chosen_slicer() if hasattr(self, "open_choice") else None
        if chosen is not None and chosen.label in CAN_TEST and chosen.label in target.slicers:
            return chosen
        return test_slicer(self.slicers, target)

    def update_tester(self):
        # the test slice needs a slicer with this printer's profiles
        target = self.target()
        self.tester = self.slicer_for_testing(target)
        if self.tester:
            text = f"Test slice and price with {self.tester.label} afterwards"
            state = "disabled" if self.busy else "normal"
        else:
            needs = " or ".join(n for n in target.slicers if n in CAN_TEST)
            text = f"Test slice (needs {needs})" if needs else "Test slice (not possible with Creality Print)"
            state = "disabled"
        # the colour panel's, and the one by the drop zone for files dropped together
        for box in (self.checker, getattr(self, "batch_checker", None)):
            if box is not None:
                box.configure(text=text, state=state)

    def chosen_process(self) -> str | None:
        """the print profile picked for this printer; None for automatic"""
        return self.process_names.get(self.process_choice.get())

    def update_keeper(self):
        if hasattr(self, "keeper"):
            # the designer's settings always go over an automatic choice
            self.keeper.configure(state="normal" if self.chosen_process() and not self.busy else "disabled")

    def update_processes(self):
        """fill the print profile list for the printer, loading its profiles in the background"""
        target = self.target()
        quiet, self._quiet = self._quiet, True
        self.process_names = {}
        self.process_picker.configure(values=[AUTO_PROCESS])
        self.process_choice.set(AUTO_PROCESS)
        self._quiet = quiet
        self.update_keeper()

        def load():
            located, lib = self.library(target)
            return process_choices(lib, located)

        # no profiles: automatic is all there is, and converting says why
        self.background(load, done=lambda choices: self.show_processes(target, choices), failed=_ignore)

    def show_processes(self, target, choices: list[dict]):
        if target.key != self.target().key:
            return  # the printer changed while loading
        self.process_names = {_display(p): p["name"] for p in choices}
        self.process_picker.configure(values=[AUTO_PROCESS, *self.process_names])
        saved = self.settings.get("process_by_printer", {}).get(target.key)
        shown = next((text for text, name in self.process_names.items() if name == saved), AUTO_PROCESS)
        quiet, self._quiet = self._quiet, True
        self.process_choice.set(shown)
        self._quiet = quiet
        self.update_keeper()

    def show_printer(self):
        """set the brand and model boxes to the chosen printer"""
        target = self.target()
        self._syncing = True
        try:
            self.brand_picker.configure(values=self.brands())
            self.brand.set(target.vendor)
            self.picker.configure(values=[_model_name(t) for t in self.targets if t.vendor == target.vendor])
            self.model.set(_model_name(target))
        finally:
            self._syncing = False

    def brand_changed(self):
        if self._syncing:
            return
        models = [t for t in self.targets if t.vendor == self.brand.get()]
        if not models:
            return
        leaving = self.target()  # so coming back to its brand returns to it
        self.settings.setdefault("printer_by_brand", {})[leaving.vendor] = leaving.label
        # the model last used for this brand, else its first
        last = self.settings.get("printer_by_brand", {}).get(self.brand.get()) or self.settings.get("printer")
        self.printer.set(next((t.label for t in models if t.label == last), models[0].label))

    def model_changed(self):
        if self._syncing:
            return
        target = next((t for t in self.targets if t.vendor == self.brand.get() and _model_name(t) == self.model.get()),
                      None)
        if target and target.label != self.printer.get():
            self.printer.set(target.label)

    def printer_changed(self):
        self.show_printer()
        if hasattr(self, "cam_panel"):
            self.camera_tick()
        if hasattr(self, "options_vars") and self.tabs.select() == str(self.options_page):
            self.build_options()   # the camera address is this printer's
        self.update_slicer_choices()
        self.update_tester()
        self.update_processes()
        self.check_profiles()
        self.update_last_card()
        # a panel built for the old printer has the wrong toolheads and presets
        if getattr(self, "plan", None) is not None and not self.busy:
            source = self.plan_source
            self.close_plan()
            self.prepare(source)

    def close_plan(self):
        for child in self.plan_frame.winfo_children():
            child.destroy()
        self.plan_frame.pack_forget()
        self.plan = self.whole_plan = None
        self.forget_texts()
        self.show_drop_zone(True)

    def convert_plan(self):
        plan, source = self.plan, self.plan_source
        merge = self.current_merge()
        # only presets the user picked are passed; the rest are chosen for the
        # final layout by convert, the same way the panel suggested them
        overrides = {}
        target = self.plan_target
        usual = self.settings.setdefault("filaments_by_printer", {}).setdefault(target.key, {})
        for t in sorted(set(merge)):
            chosen = self.preset_names.get(self.head_vars[t].get())
            if chosen and (t in self.head_user_set or t in self.head_usual):
                overrides[t] = chosen
            if chosen and t in self.head_user_set:
                usual[str(t)] = chosen  # offered first next time
        save_settings(self.settings)
        colours = {t: c for t, c in self.head_colours.items() if t in set(merge)}
        plates = self.chosen_plates()
        if not plates:
            messagebox.showinfo("No plates ticked", "Tick at least one plate to convert.", parent=self.root)
            return
        texts = self.changed_texts()
        if texts is None:
            return  # why is under the boxes; the panel stays open
        text_fit = self.chosen_fit()
        split = self.split_plates.get() and len(self.plate_vars) > 1
        output = None
        if not split:  # a file per plate never replaces anything; it keeps both
            output = self.choose_output(default_output(source, target))
            if output is None:
                return  # cancelled; the panel stays open
        pause_swaps = self.pause_swap.get()
        self.close_plan()
        self.run([source], plan=plan, merge=merge, overrides=overrides, colours=colours,
                 target=target, outputs={source: output} if output else None,
                 plates=None if len(plates) == len(self.plate_vars) and not split else plates, split=split,
                 pause_swaps=pause_swaps, texts=texts, text_fit=text_fit)

    def choose_output(self, output: Path) -> Path | None:
        """ask before replacing a file that's already there"""
        if not output.exists():
            return output
        spare = unique_output(output)
        answer = messagebox.askyesnocancel(
            "File already exists",
            f"{output.name} already exists.\n\nYes: replace it\nNo: keep both, saving as {spare.name}\n"
            "Cancel: don't convert", parent=self.root)
        if answer is None:
            return None
        return output if answer else spare

    # --- about ---------------------------------------------------------------

    def about(self):
        self.show_tab("about")

    def build_about(self):
        win = self.about_page
        band = tk.Frame(win, bg=BRAND_DARK, padx=24, pady=16)
        band.pack(fill="x")
        tk.Label(band, image=self.icon(48), bg=BRAND_DARK).pack(side="left")
        names = tk.Frame(band, bg=BRAND_DARK)
        names.pack(side="left", padx=(12, 0))
        tk.Label(names, text="PlateShift", font=ui_font(16, "bold"), fg=BRAND_TEXT, bg=BRAND_DARK).pack(anchor="w")
        tk.Label(names, text=f"Version {__version__}", fg=BRAND_MUTED, bg=BRAND_DARK).pack(anchor="w")
        box = ttk.Frame(win, padding=(24, 16))
        box.pack(fill="both", expand=True)
        ttk.Label(box, wraplength=self.px(560), justify="left",
                  text="Converts 3MF projects from Bambu Studio, MakerWorld, PrusaSlicer, Printables and Creality "
                       "Cloud so they open ready to print on another printer. Everything happens on this computer, and your "
                       "projects are never uploaded. PlateShift asks before it goes online to fetch a missing font"
                       + (", and checks once a day for a new version, as switched on in Options."
                          if self.settings.get("check_updates") else ".")).pack(
            anchor="w")
        link = tk.Label(box, text=REPO_URL, fg="#0b5cad", cursor="hand2", font=ui_font(10, "underline"),
                        **({"bg": self.bg} if self.bg else {}))
        link.pack(anchor="w", pady=(10, 0))
        link.bind("<Button-1>", lambda e: webbrowser.open(REPO_URL))
        ttk.Label(box, wraplength=self.px(560), justify="left", foreground=MUTED,
                  text="Source code, help and new versions are on GitHub. Free software under the GNU AGPL "
                       "v3 or later. Not affiliated with Bambu Lab, MakerWorld, Prusa Research, Printables, "
                       "Flashforge, Creality or Snapmaker.").pack(
            anchor="w", pady=(10, 0))
        buttons = ttk.Frame(box)
        buttons.pack(anchor="w", pady=(14, 0))
        ttk.Button(buttons, text="Report a problem…", command=self.report_problem).pack(side="left")
        ttk.Button(buttons, text="Licences…", command=self.licences).pack(side="left", padx=(6, 0))
