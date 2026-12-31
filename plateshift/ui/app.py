# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PlateShift window: start-up, tabs, working off the window's thread, and converting."""

from __future__ import annotations

import queue
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, ttk

from .. import (
    camera,
    catalogue,
    changes,
    dnd,
    inputs,
    instance,
    pipeline,
    scratch,
    screen,
    sendprint,
    typeahead,
    updates,
)
from ..convert import (
    ConvertOptions,
)
from ..icon_data import ICONS
from ..price import money
from ..printers import TARGETS
from ..profiles import ProfileLibrary, default_profile_roots, locate, user_preset_dirs
from ..slicers import Slicer, find_slicers, open_in
from ..slicers import show_in_folder as reveal
from .calibrate import Calibrate
from .pictures import PICTURES, Pictures
from .colours import Colours
from .common import (
    AUTO_PROCESS,
    BRAND_BLUE,
    BRAND_DARK,
    BRAND_MUTED,
    BRAND_TEXT,
    CARD_BACK,
    CARD_EDGE,
    DONT_OPEN,
    DROP_BACK,
    DROP_EDGE,
    FAIL_COLOUR,
    MUTED,
    OK_COLOUR,
    PRIMARY,
    PRIMARY_DARK,
    WARN_BACK,
    WARN_COLOUR,
    WARN_EDGE,
    WARN_TEXT,
    _blue_progress,
    _ignore,
    _settings_file,
    _Told,
    camera_zoom,
    load_settings,
    make_dpi_aware,
    mono_font,
    save_settings,
    screen_scale,
    ui_font,
)
from .options import Options
from .printer import Printer
from .texts import Texts


class App(Colours, Options, Printer, Calibrate, Pictures, Texts):
    def __init__(self, root: tk.Tk, initial_files: list[Path]):
        self.root = root
        self.libraries: dict[str, ProfileLibrary] = {}
        self.last_output: Path | None = None
        self.busy = False
        self._quiet = False
        self._calls: queue.Queue = queue.Queue()
        # kept g-code and copies for sending, in one folder for this run; and away with
        # what earlier runs left behind
        self.session = scratch.new_session()
        self.background(scratch.sweep, failed=_ignore)
        self.settings = load_settings()
        # price per kg of each filament preset, and the currency they're in
        self.prices: dict[str, float] = {}
        for name, value in (self.settings.get("filament_prices") or {}).items():
            if isinstance(value, (int, float)) and value >= 0:
                self.prices[name] = float(value)
        self.settings.pop("open_in", None)  # old single choice, now per printer
        self.slicers: dict[str, Slicer] = {s.label: s for s in find_slicers()}
        self.tester: Slicer | None = None
        root.title("PlateShift")
        # sizes in pixels grow with the screen's scale (windows at 150%: half as big again)
        self.scale = screen_scale(root)
        self.min_floor = (self.px(800), self.px(600))
        root.minsize(*self.min_floor)
        # tk drops images nobody holds, so keep them
        self.icons = {size: tk.PhotoImage(data=data) for size, data in ICONS.items()}
        try:
            root.iconphoto(True, *(self.icons[s] for s in sorted(self.icons, reverse=True)))
        except tk.TclError:
            pass
        # tk's stock linux look is dated; clam is built in and much cleaner.
        # windows and macos keep their native themes
        style = ttk.Style(root)
        self.bg = None
        if sys.platform.startswith("linux") and "clam" in style.theme_names():
            style.theme_use("clam")
            self.bg = style.lookup("TFrame", "background")
            root.configure(bg=self.bg)
        self.progress_style = _blue_progress(style)
        self.header(root)
        # a newer PlateShift, shown only when checking for one is switched on in Options
        self.update_note = tk.Label(root, fg="#0b5cad", cursor="hand2", font=ui_font(10, "underline"),
                                    **({"bg": self.bg} if self.bg else {}))
        self.update_page = updates.REPO_URL + "/releases/latest"
        self.update_note.bind("<Button-1>", lambda e: webbrowser.open(self.update_page))
        self.update_status = None   # the Options tab's line about it, while that's built

        # tabs: converting, and the printer's camera and screen while it's online
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, pady=(6, 0))
        page = self.convert_page = ttk.Frame(self.tabs)
        self.log_page = ttk.Frame(self.tabs)
        self.printer_page = ttk.Frame(self.tabs, padding=12)
        self.options_page = ttk.Frame(self.tabs)
        self.about_page = ttk.Frame(self.tabs)
        for tab, text in ((page, "Convert"), (self.log_page, "Log"), (self.printer_page, "Printer"),
                          (self.options_page, "Options"), (self.about_page, "About")):
            self.tabs.add(tab, text=text)
        self.tabs.hide(self.printer_page)
        self.tabs.bind("<<NotebookTabChanged>>", lambda e: self.tab_changed())

        top = ttk.Frame(page, padding=(12, 12, 12, 4))
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Target printer").grid(row=0, column=0, sticky="w")
        # the built-in printers, then the ones you added
        self.targets = list(TARGETS) + self.my_printers()
        labels = [t.label for t in self.targets]
        saved_printer = self.settings.get("printer")
        # the chosen printer's full label; the brand and model boxes show it in two parts
        self.printer = tk.StringVar(value=saved_printer if saved_printer in labels else labels[0])
        pickers = ttk.Frame(top)
        pickers.grid(row=0, column=1, sticky="w", padx=8)
        self.brand = tk.StringVar()
        self.brand_picker = ttk.Combobox(pickers, textvariable=self.brand, state="readonly", width=12)
        self.brand_picker.pack(side="left")
        typeahead.attach(self.brand_picker)
        self.model = tk.StringVar()
        self.picker = ttk.Combobox(pickers, textvariable=self.model, state="readonly", width=30)
        self.picker.pack(side="left", padx=(6, 0))
        ttk.Button(pickers, text="Add printer…", command=self.printer_wizard).pack(side="left", padx=(6, 0))
        typeahead.attach(self.picker)
        self._syncing = False
        self.show_printer()
        self.brand.trace_add("write", lambda *_: self.brand_changed())
        self.model.trace_add("write", lambda *_: self.model_changed())
        # said as soon as the printer is picked: its profiles aren't on this computer
        self.profile_warning = tk.Frame(top, bg=WARN_BACK, highlightbackground=WARN_EDGE, highlightthickness=1,
                                        padx=self.px(10), pady=self.px(6))
        self.profile_warning.grid(row=1, column=1, sticky="we", padx=8, pady=(8, 0))
        self.profile_text = tk.Label(self.profile_warning, bg=WARN_BACK, fg=WARN_TEXT, justify="left",
                                     anchor="w", font=ui_font(9), wraplength=self.px(520))
        self.profile_text.pack(fill="x")
        fixes = tk.Frame(self.profile_warning, bg=WARN_BACK)
        fixes.pack(fill="x", pady=(self.px(4), 0))
        ttk.Button(fixes, text="Choose the profiles folder…", command=self.choose_profiles).pack(side="left")
        ttk.Button(fixes, text="Check again", command=self.profile_again).pack(side="left", padx=(6, 0))
        self.profile_warning.grid_remove()

        # the colour panel's last row: where it goes once converted, and Convert
        self.actions = ttk.Frame(page, padding=(12, 8, 12, 8))
        ttk.Label(self.actions, text="Then open in").pack(side="left")
        self.open_choice = tk.StringVar(value=DONT_OPEN)
        self.opener = ttk.Combobox(self.actions, textvariable=self.open_choice, state="readonly", width=18)
        self.opener.pack(side="left", padx=(8, 0))
        typeahead.attach(self.opener)
        self._quiet = True
        self.update_slicer_choices()
        self._quiet = False
        self.printer.trace_add("write", lambda *_: self.printer_changed())

        # print profile: automatic, or one of the slicer's or the user's own
        ttk.Label(top, text="Print profile").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.process_choice = tk.StringVar(value=AUTO_PROCESS)
        self.process_names: dict[str, str] = {}   # shown text -> preset name
        self.process_picker = ttk.Combobox(top, textvariable=self.process_choice, state="readonly",
                                           width=48, values=[AUTO_PROCESS])
        self.process_picker.grid(row=2, column=1, sticky="w", padx=8, pady=(8, 0))
        typeahead.attach(self.process_picker)
        self.keep_design = tk.BooleanVar(value=bool(self.settings.get("keep_design", False)))
        self.keeper = ttk.Checkbutton(top, variable=self.keep_design,
                                      text="Keep the designer's layer height, walls, infill, supports…")
        self.keeper.grid(row=3, column=1, sticky="w", padx=8, pady=(4, 0))
        self.keep_speeds = tk.BooleanVar(value=bool(self.settings.get("keep_speeds", False)))
        self.speed_keeper = ttk.Checkbutton(top, variable=self.keep_speeds,
                                            text="Keep the designer's print speeds (no faster than the printer goes)")
        self.speed_keeper.grid(row=4, column=1, sticky="w", padx=8, pady=(4, 0))

        self.check = tk.BooleanVar(value=bool(self.settings.get("test_slice", True)))
        self.checker = ttk.Checkbutton(self.actions, variable=self.check)
        self.checker.pack(side="left", padx=(14, 0))
        self.convert_button = self.primary_button(self.actions, "Convert", self.convert_plan)
        self.convert_button.pack(side="right")
        self.cancel_button = ttk.Button(self.actions, text="Cancel", command=self.close_plan)
        self.cancel_button.pack(side="right", padx=(0, 6))

        # an empty tab: somewhere to drop files, and the one button that matters
        self.drop_zone = tk.Canvas(page, highlightthickness=0, bg=DROP_BACK, height=self.px(240))
        inside = tk.Frame(self.drop_zone, bg=DROP_BACK)
        self.drop_title = tk.Label(inside, text="Drop 3MF projects here", bg=DROP_BACK, font=ui_font(13, "bold"))
        self.drop_title.pack()
        self.hint = tk.Label(inside, bg=DROP_BACK, fg=MUTED, justify="center", font=ui_font(9),
                             wraplength=self.px(460),
                             text="Files, folders or zips from Bambu Studio, MakerWorld, PrusaSlicer, Printables "
                                  "or Creality Cloud. Converted copies are saved next to the originals; open "
                                  "them with File → Open Project.")
        self.hint.pack(pady=(self.px(6), self.px(12)))
        self.button = self.primary_button(inside, "Choose 3MF files…", self.choose)
        self.button.pack()
        picture = tk.Label(inside, text="Or make a colour print from a picture…", bg=DROP_BACK, fg=PRIMARY,
                           cursor="hand2", font=ui_font(9, "underline"))
        picture.pack(pady=(self.px(10), 0))
        picture.bind("<Button-1>", lambda e: self.colour_print())
        self.drop_inside = self.drop_zone.create_window(0, 0, window=inside)
        self.drop_zone.bind("<Configure>", self.draw_drop_zone)
        # the last run, to make again: for another printer or print profile, or just the failed ones
        self.last_files: list[Path] = []
        card = self.last_card = tk.Frame(page, bg=CARD_BACK, highlightbackground=CARD_EDGE, highlightthickness=1,
                                         padx=self.px(14), pady=self.px(10))
        self.last_text = tk.Label(card, bg=CARD_BACK, anchor="w", justify="left", font=ui_font(10, "bold"))
        self.last_text.pack(fill="x")
        self.last_why = tk.Label(card, bg=CARD_BACK, fg="#333333", anchor="w", justify="left", font=ui_font(9),
                                 wraplength=self.px(640))
        self.last_why.pack(fill="x", pady=(self.px(4), self.px(8)))
        row = tk.Frame(card, bg=CARD_BACK)
        row.pack(fill="x")
        self.again_button = self.primary_button(row, "Convert again", self.convert_again)
        self.again_button.pack(side="left")
        self.failed_button = ttk.Button(row, command=self.convert_failed)
        see = tk.Label(row, text="See the results", bg=CARD_BACK, fg=PRIMARY, cursor="hand2",
                       font=ui_font(9, "underline"))
        see.pack(side="right")
        see.bind("<Button-1>", lambda e: self.show_results(*self.last_headline))

        # files dropped together convert straight away, so their test slice is chosen here
        self.batch_row = ttk.Frame(page, padding=(12, 6, 12, 4))
        self.batch_checker = ttk.Checkbutton(self.batch_row, variable=self.check)
        self.batch_checker.pack(side="left")
        self.update_tester()
        self.update_processes()
        self.watcher = None
        if self.settings.get("watch_downloads"):
            root.after(1000, self.start_watching)
        root.after(3000, self.check_for_updates)   # does nothing unless switched on
        if sys.platform == "darwin":
            root.createcommand("tkAboutDialog", self.about)  # the app menu's "About PlateShift"

        self.open_choice.trace_add("write", lambda *_: self.remember(slicer=True))
        self.open_choice.trace_add("write", lambda *_: hasattr(self, "checker") and self.update_tester())
        self.process_choice.trace_add("write", lambda *_: self.remember(process=True))
        self.keep_design.trace_add("write", lambda *_: self.remember())
        self.keep_speeds.trace_add("write", lambda *_: self.remember())
        for var in (self.printer, self.check):
            var.trace_add("write", lambda *_: self.remember())

        self.plan_frame = ttk.Frame(page, padding=(12, 6, 12, 0))
        self.show_drop_zone(True)

        # below the tabs, so a conversion's progress shows whichever tab is open
        status = ttk.Frame(root, padding=(12, 4, 12, 12))
        status.pack(side="bottom", fill="x", before=self.tabs)
        self.progress = ttk.Progressbar(status, mode="determinate", length=160, style=self.progress_style)
        self.progress.pack(side="left")
        self.status = tk.Label(status, text="Ready. Choose files to convert.", anchor="w", fg=MUTED,
                               **({"bg": self.bg} if self.bg else {}))
        self.status.pack(side="left", fill="x", expand=True, padx=10)
        self.show = ttk.Button(status, text="Show in folder", command=self.show_in_folder)
        self.open_button = ttk.Button(status, text="Open", command=self.open_last)
        # while files convert: stop after the step in hand
        self.stop_button = tk.Button(status, text="Stop", command=self.stop_run, fg=FAIL_COLOUR, bg="#fdfdfd",
                                     activeforeground=FAIL_COLOUR, disabledforeground="#888888", relief="solid",
                                     borderwidth=1, cursor="hand2", font=ui_font(9), padx=self.px(14))

        self.log_frame = ttk.Frame(self.log_page, padding=(12, 12, 12, 4))
        self.log_frame.pack(fill="both", expand=True)
        self.log = tk.Text(self.log_frame, wrap="word", height=8, state="disabled", font=mono_font(9))
        self.log.tag_configure("ok", foreground=OK_COLOUR)
        self.log.tag_configure("fail", foreground=FAIL_COLOUR)
        self.log.tag_configure("done", foreground=OK_COLOUR, font=ui_font(10, "bold"))
        scroll = ttk.Scrollbar(self.log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        # the printer tab: its camera, and beside it the printer's own screen
        self.cam_panel = ttk.Frame(self.printer_page)
        self.cam_panel.pack(side="left", anchor="n")
        self.cam_caption = ttk.Label(self.cam_panel, font=ui_font(9, "bold"))
        self.cam_caption.pack(anchor="w")
        self.cam_zoom = camera_zoom(self.scale)
        full_w, full_h = (n * self.cam_zoom for n in camera.FULL)
        self.cam_image = tk.PhotoImage(width=full_w, height=full_h)
        self.cam_view = ttk.Label(self.cam_panel, image=self.cam_image, compound="center",
                                  foreground=MUTED, wraplength=full_w - self.px(40), justify="center")
        self.cam_view.pack(pady=(4, 0))
        self.cam_button = ttk.Button(self.cam_panel, text="Watch in browser", command=self.camera_in_browser)
        # a K1's camera: a browser app window, docked here on Windows
        self.cam_host = tk.Frame(self.cam_panel, width=camera.WIDE_FULL[0] * self.cam_zoom,
                                 height=camera.WIDE_FULL[1] * self.cam_zoom, bg="black")
        self.cam_host.bind("<Configure>", lambda e: self.camera_refit())
        self.cam_app = None
        self.cam_hwnd = None
        self.cam_closed_by_user = None   # (printer, address) whose camera window was closed
        self.cam_stream = None
        self.cam_current = None   # (printer key, address, kind) being shown
        self.cam_after = None
        self.cam_want = None     # (target, kind, address) whose tab is shown
        self.cam_switch = False  # open the printer tab once it's there (after sending)
        # a saved printer that doesn't answer: why, and what to do about it
        self.heard: dict[tuple[str, str], float] = {}   # (printer, address) -> when it last answered
        self.silent_panel = ttk.Frame(self.printer_page, padding=(0, 6, 0, 0))
        self.silent_title = ttk.Label(self.silent_panel, font=ui_font(12, "bold"))
        self.silent_title.pack(anchor="w")
        self.silent_text = ttk.Label(self.silent_panel, wraplength=self.px(560), justify="left")
        self.silent_text.pack(anchor="w", pady=(self.px(8), 0))
        self.silent_causes = ttk.Label(self.silent_panel, justify="left", text=(
            "Most likely:\n• It's switched off or asleep.\n• Its address changed: the router gave it a new one.\n"
            "• This computer is on another network (guest wifi, a VPN)."))
        self.silent_causes.pack(anchor="w", pady=(self.px(10), 0))
        row = ttk.Frame(self.silent_panel)
        row.pack(anchor="w", pady=(self.px(14), 0))
        self.silent_again = self.primary_button(row, "Check again", lambda: self.check_printer_again())
        self.silent_again.pack(side="left")
        self.silent_change = ttk.Button(row, text="Change address…", command=lambda: self.edit_printer(self.target()))
        self.silent_change.pack(side="left", padx=(6, 0))
        ttk.Label(self.silent_panel, foreground=MUTED, wraplength=self.px(560), justify="left",
                  text="The tab stays while an address is saved for this printer. The camera and printer "
                       "screen can be switched off in Options.").pack(anchor="w", pady=(self.px(14), 0))
        # the printer's own screen: temperatures, filaments, the job
        self.screen = screen.Panel(self.printer_page, on_clear=self.screen_clear, on_action=self.screen_action,
                                   scale=self.scale)
        self.screen_conn = None
        self.screen_for = None
        self.screen_after = None
        self.build_about()
        root.after(1500, self.camera_tick)
        root.after(300, self.fit_window)
        root.protocol("WM_DELETE_WINDOW", self.quit)

        if not dnd.enable(root, self.handle_files):
            self.drop_title.configure(text="Choose 3MF projects to convert")
            self.hint.configure(text="Converted copies are saved next to the originals; open them with "
                                     "File → Open Project.")
        self.check_profiles()
        if initial_files:
            root.after(100, lambda: self.handle_files(initial_files))
        self.drain()

    # --- talking to the window from worker threads ----------------------
    # tk must only be touched from its own thread; workers queue calls instead

    def scratch(self, kind: str) -> Path:
        """a new folder for this run's scratch files: "gcode" from a slice, "send" for a copy"""
        return scratch.make(self.session, kind)

    def clear_scratch(self):
        scratch.remove(self.session)

    def later(self, fn):
        self._calls.put(fn)

    def background(self, work, done=None, failed=None) -> threading.Thread:
        """work() on a thread of its own, then done(what it returned) or failed(the exception)
        back on the window's thread. without failed, a problem goes where tk reports its own"""
        def run():
            try:
                result = work()
            except Exception as exc:
                # bound now: python forgets `exc` once this block ends, before the call below runs
                if failed is not None:
                    self.later(lambda problem=exc: failed(problem))
                else:
                    self.later(lambda problem=exc: self.root.report_callback_exception(
                        type(problem), problem, problem.__traceback__))
                return
            if done is not None:
                self.later(lambda: done(result))
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def drain(self):
        """run what the workers queued; one that fails mustn't stop the rest, or the
        camera and the printer's screen would freeze for good"""
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                self.root.report_callback_exception(*sys.exc_info())
        self.root.after(40, self.drain)

    # --- settings and small helpers -------------------------------------

    def px(self, size: float) -> int:
        """a size in pixels at 100%, for this screen"""
        return round(size * self.scale)

    def icon(self, size: int) -> tk.PhotoImage:
        """the logo nearest `size` pixels at 100% on this screen (the bigger one of two as near)"""
        want = size * self.scale
        return self.icons[min(self.icons, key=lambda s: (abs(s - want), -s))]

    def target(self):
        return next((t for t in self.targets if t.label == self.printer.get()), self.targets[0])

    def brands(self) -> list[str]:
        return list(dict.fromkeys(t.vendor for t in self.targets))

    def my_printers(self) -> list:
        found = [catalogue.from_dict(d) for d in self.settings.get("my_printers", []) if isinstance(d, dict)]
        return [t for t in found if t is not None]

    def library(self, target):
        """(target with the preset names this pc has, its profile library)"""
        found = self.libraries.get(target.key)
        if found is None:
            located, root = locate(target, self.profile_roots())
            found = self.libraries[target.key] = (located, ProfileLibrary(root, target.vendor, user_preset_dirs()))
        return found

    def profile_roots(self) -> list[Path]:
        """folders searched for printer profiles: the ones you chose first, then where the slicers keep them"""
        mine = [Path(f) for f in self.settings.get("profile_folders") or []]
        return mine + [r for r in default_profile_roots() if r not in mine]

    def check_profiles(self):
        """are the chosen printer's profiles on this computer? said now, not when converting"""
        target = self.target()

        def failed(exc):
            self.profiles_found(target, not isinstance(exc, FileNotFoundError))
        self.background(lambda: self.library(target), done=lambda _: self.profiles_found(target, True),
                        failed=failed)

    def profiles_found(self, target, found: bool):
        if target.key != self.target().key:
            return   # another printer since
        if found:
            self.profile_warning.grid_remove()
            return
        slicers = " or ".join(target.slicers)
        self.profile_text.configure(text=f"Profiles for the {target.label} weren't found, so converting for it "
                                         f"won't work yet. {slicers} brings them; or choose the folder they're in.")
        self.profile_warning.grid()
        self.root.after_idle(self.fit_window)

    def profile_again(self):
        self.libraries.pop(self.target().key, None)
        self.check_profiles()

    def choose_profiles(self):
        """a folder of profiles, searched before the slicers' own"""
        folder = filedialog.askdirectory(title="Choose the folder holding the printer profiles", parent=self.root)
        if not folder:
            return
        path = Path(folder)
        if (path / "machine").is_dir():
            path = path.parent    # a brand's folder was picked: the profiles folder is the one above
        mine = [f for f in self.settings.get("profile_folders") or [] if Path(f) != path]
        self.settings["profile_folders"] = [str(path), *mine]
        save_settings(self.settings)
        self.libraries.clear()
        self.check_profiles()
        self.update_processes()

    def primary_button(self, parent, text: str, command) -> tk.Button:
        """the one button a screen is for, in PlateShift's blue"""
        return tk.Button(parent, text=text, command=command, bg=PRIMARY, fg="#ffffff", activebackground=PRIMARY_DARK,
                         activeforeground="#ffffff", disabledforeground="#c9d6e6", relief="flat", cursor="hand2",
                         font=ui_font(10, "bold"), padx=self.px(18), pady=self.px(4), borderwidth=0)

    def draw_drop_zone(self, event=None):
        """a dashed edge round the drop zone, its contents in the middle"""
        zone = self.drop_zone
        w, h = zone.winfo_width(), zone.winfo_height()
        zone.delete("edge")
        inset = self.px(3)
        zone.create_rectangle(inset, inset, w - inset, h - inset, outline=DROP_EDGE, width=self.px(2),
                              dash=(8, 5), tags="edge")
        zone.coords(self.drop_inside, w / 2, h / 2)

    def show_drop_zone(self, show: bool):
        """the empty tab's drop zone, or a file's colour panel with its Convert row"""
        if show:
            self.actions.pack_forget()
            self.drop_zone.pack(fill="both", expand=True, padx=self.px(12), pady=(self.px(8), 0),
                                before=self.plan_frame if self.plan_frame.winfo_manager() else None)
            self.batch_row.pack(fill="x", after=self.drop_zone)
            if self.last_files:   # above the drop zone: the first thing seen after a run
                self.last_card.pack(fill="x", padx=self.px(12), pady=(self.px(8), 0), before=self.drop_zone)
        else:
            self.last_card.pack_forget()
            self.drop_zone.pack_forget()
            self.batch_row.pack_forget()

    def update_slicer_choices(self):
        # each printer only offers the slicers that have its profiles
        target = self.target()
        choices = [DONT_OPEN] + [s for s in target.slicers if s in self.slicers]
        saved = self.settings.get("open_in_by_printer", {}).get(target.key)
        self.opener.configure(values=choices)
        quiet, self._quiet = self._quiet, True
        self.open_choice.set(saved if saved in choices else DONT_OPEN)
        self._quiet = quiet
        self.update_open_button()

    def remember(self, slicer: bool = False, process: bool = False):
        self.update_keeper()
        if self._quiet:
            return
        if slicer:
            by_printer = self.settings.setdefault("open_in_by_printer", {})
            by_printer[self.target().key] = self.open_choice.get()
        if process:
            by_printer = self.settings.setdefault("process_by_printer", {})
            by_printer[self.target().key] = self.chosen_process() or ""
        target = self.target()
        self.settings.setdefault("printer_by_brand", {})[target.vendor] = target.label
        self.settings.update(printer=self.printer.get(), test_slice=self.check.get(),
                             keep_design=self.keep_design.get(), keep_speeds=self.keep_speeds.get())
        save_settings(self.settings)
        self.update_open_button()

    def chosen_slicer(self) -> Slicer | None:
        return self.slicers.get(self.open_choice.get())

    def update_open_button(self):
        if not hasattr(self, "open_button"):
            return
        slicer = self.chosen_slicer()
        if slicer and self.last_output and self.last_output.exists():
            self.open_button.configure(text=f"Open in {slicer.label}")
            self.open_button.pack(side="right", padx=(6, 0))
        else:
            self.open_button.pack_forget()

    def open_last(self) -> bool:
        slicer = self.chosen_slicer()
        if not (slicer and self.last_output and self.last_output.exists()):
            return False
        key = (slicer.label, str(self.last_output))
        running = getattr(self, "slicer_running", None)
        if running and running[0] == key and running[1].poll() is None:
            self.write(f"{self.last_output.name} is already open in {slicer.label}\n")
            return True   # once is enough; the slicer is still up with it
        try:
            process = open_in(slicer, self.last_output)
            self.slicer_running = (key, process) if process else None
        except OSError as exc:
            self.write(f"✗ Could not start {slicer.label}: {exc}\n", "fail")
            return False
        return True

    def show_in_folder(self):
        if self.last_output and self.last_output.exists() and not reveal(self.last_output):
            self.write(f"Saved in {self.last_output.parent}\n")

    # called from the worker thread
    def write(self, text: str, tag: str | None = None):
        def append():
            self.log.configure(state="normal")
            self.log.insert("end", text + "\n", tag or ())
            self.log.see("end")
            self.log.configure(state="disabled")
        self.later(append)

    def set_status(self, text: str, colour: str = MUTED):
        self.later(lambda: self.status.configure(text=text, fg=colour, font=ui_font(9)))

    def set_busy(self, busy: bool):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.button.configure(state=state)
        self.picker.configure(state="disabled" if busy else "readonly")
        self.brand_picker.configure(state="disabled" if busy else "readonly")
        self.opener.configure(state="disabled" if busy else "readonly")
        self.process_picker.configure(state="disabled" if busy else "readonly")
        self.update_keeper()
        self.speed_keeper.configure(state=state)
        if self.tester:
            self.checker.configure(state=state)
        self.root.configure(cursor="watch" if busy else "")

    # --- choosing files ---------------------------------------------------

    def choose(self):
        names = filedialog.askopenfilenames(title="Choose 3MF projects",
                                            filetypes=[("3MF projects or zips of them", "*.3mf *.zip"),
                                                       ("3MF projects", "*.3mf"), ("Zip files", "*.zip")])
        if names:
            self.handle_files([Path(n) for n in names])

    def handle_files(self, files):
        if self.busy:
            return
        pictures = [Path(f) for f in files if Path(f).suffix.lower() in PICTURES]
        if pictures and len(pictures) == len(files):
            self.colour_print(pictures[0])     # a picture: made into a colour print
            return
        files, notes = inputs.expand(files, [t.suffix for t in self.targets])
        for note in notes:
            self.write(f"  {note}")
        if not files:
            self.status.configure(text="Only .3mf projects, folders of them or zips of them can be converted.",
                                  fg=FAIL_COLOUR)
            return
        self.close_plan()
        if len(files) == 1:
            self.prepare(files[0])
        else:
            self.write(f"{len(files)} files: colours and filaments are matched automatically.\n")
            self.run(files)

    # --- tabs ---------------------------------------------------------------

    def printer_tab_shown(self) -> bool:
        return self.tabs.tab(self.printer_page, "state") != "hidden"

    def printer_tab_open(self) -> bool:
        return self.printer_tab_shown() and self.tabs.select() == str(self.printer_page)

    def show_tab(self, name: str):
        page = {"convert": self.convert_page, "log": self.log_page, "printer": self.printer_page,
                "options": self.options_page, "about": self.about_page}[name]
        if page is self.printer_page and not self.printer_tab_shown():
            return
        self.tabs.select(page)
        self.tab_changed()

    def tab_changed(self):
        """the camera and printer screen only run while their tab is open"""
        selected = self.tabs.select()
        # built once each time it's opened (show_tab and the tab's own event both land here)
        if selected == str(self.options_page) and getattr(self, "shown_tab", None) != selected:
            self.build_options()
        self.shown_tab = selected
        want = self.cam_want
        if self.printer_tab_open() and want is not None:
            target, kind, host = want
            if self.cam_current != (target.key, host, kind):
                self.camera_show(want)
        elif self.cam_current is not None:
            self.camera_show(None)
        self.fit_window()

    def camera_available(self, want):
        """the chosen printer's camera can be shown (or not): its tab comes and goes"""
        self.cam_want = want
        self.silent_panel.pack_forget()
        if want is not None and not self.cam_panel.winfo_manager():
            self.cam_panel.pack(side="left", anchor="n",
                                before=self.screen.frame if self.screen.frame.winfo_manager() else None)
        if want is None:
            self.cam_switch = False
            if self.printer_tab_shown():
                if self.printer_tab_open():
                    self.tabs.select(self.convert_page)
                self.tabs.hide(self.printer_page)
            self.camera_show(None)
            self.screen_stop()
            return
        if not self.printer_tab_shown():
            self.tabs.add(self.printer_page)   # a hidden tab comes back in its place
        target, kind, host = want
        if self.screen_for != (target.key, host):
            self.screen_start(target, host)   # asked even with the tab closed: to tell when a print ends
        if self.cam_switch:
            self.cam_switch = False
            self.tabs.select(self.printer_page)
        self.tab_changed()

    def after_send(self):
        """after sending a print: watch it in the printer tab"""
        if self.printer_tab_shown():
            self.show_tab("printer")
        else:
            self.cam_switch = True   # the address was only just saved: once the printer answers
            self.camera_tick()

    def camera_show(self, want):
        if self.cam_stream is not None:
            self.cam_stream.stop()
            self.cam_stream = None
        self.camera_close_app()
        if want is None:
            self.cam_current = None
            return
        target, kind, host = want
        if self.cam_closed_by_user and self.cam_closed_by_user[0] != target.key:
            self.cam_closed_by_user = None   # another printer: its camera may open again
        self.cam_current = (target.key, host, kind)
        self.cam_caption.configure(text=f"{camera.name(target)} camera")
        self.cam_image.configure(width=camera.FULL[0] * self.cam_zoom, height=camera.FULL[1] * self.cam_zoom)
        self.cam_image.blank()
        self.cam_host.pack_forget()
        if not self.cam_view.winfo_manager():
            self.cam_view.pack(pady=(4, 0), after=self.cam_caption)
        if kind == camera.MJPEG:
            self.cam_view.configure(text="Connecting…")
            self.cam_button.pack_forget()
            box = []   # the stream, so its messages are only heeded while it's the one shown

            def frame(ppm):
                self.later(lambda: box and self.cam_stream is box[0] and self.camera_frame(ppm))

            def ended(reason):
                self.later(lambda: box and self.cam_stream is box[0] and self.camera_lost(reason))
            stream = camera.MjpegStream(host, frame, ended, scale=1, max_fps=camera.frame_rate())
            box.append(stream)
            self.cam_stream = stream.start()
        else:
            self.camera_app(target, host)

    # --- converting -------------------------------------------------------

    def run(self, files: list[Path], plan=None, merge=None, overrides=None, colours=None, target=None,
            outputs: dict[Path, Path] | None = None, plates: list[int] | None = None, split: bool = False,
            pause_swaps: bool = False, as_made: bool = False, texts: dict[str, str] | None = None,
            text_fit: str = "size"):
        # plates: the ones to keep (all when None); split: a file for each of them. as_made: the
        # file's own print settings (a colour print's thin layers), not the print profile chosen
        # a plan is only valid for the printer it was made for
        target = target or self.target()
        testing = self.check.get() and self.tester is not None
        options = ConvertOptions(
            overrides=overrides or {}, merge=merge, plan=plan if len(files) == 1 else None, colours=colours or {},
            process=self.chosen_process() if target.key == self.target().key and not as_made else None,
            keep_design=self.keep_design.get(), keep_speeds=self.keep_speeds.get(), plates=plates,
            prices=dict(self.prices), pause_swaps=pause_swaps, texts=dict(texts or {}),
            font_files=dict(getattr(self, "font_files", {})), text_fit=text_fit)
        tester = self.tester if testing else None
        sheets, currency = self.settings.get("load_sheet", True), self.currency_symbol()
        self.run_files = list(files)
        self.run_target = target
        self.set_busy(True)
        self.show_tab("log")   # watch it convert
        self.show.pack_forget()
        self.open_button.pack_forget()
        count = len(plates) if split and plates else len(files)
        self.progress.configure(maximum=count * (2 if testing else 1), value=0)
        self.set_status(f"Converting {len(files)} file(s)…")
        stop = self.stop = threading.Event()   # set by Stop, or when plateshift closes part way
        told = _Told(self)
        self.stop_button.configure(text="Stop", state="normal")
        self.stop_button.pack(side="right")

        def work():
            results: list[pipeline.FileResult] = []
            try:
                located, lib = self.library(target)
                job = pipeline.Job(located, lib, options, split=split, outputs=dict(outputs or {}),
                                   load_sheet=sheets, tester=tester, keep=lambda: self.scratch("gcode"),
                                   currency=currency)
                results = pipeline.run(files, job, told, stop)
            except Exception as exc:  # no profiles, or something unexpected outside a file
                self.write(f"✗ {pipeline.explain(exc)}\n", "fail")
                reached = {r.source for r in results}
                results += [pipeline.FileResult(Path(f), target, error=pipeline.explain(exc))
                            for f in files if Path(f) not in reached]
            finally:
                self.later(lambda: self.finish(results))

        self.run_thread = self.background(work)

    def stop_run(self):
        """the file in hand is finished or dropped (a test slice is ended); the rest are left"""
        stop = getattr(self, "stop", None)
        if stop is None or stop.is_set():
            return
        stop.set()
        self.stop_button.configure(text="Stopping…", state="disabled")
        # here and now: a queued one could land after the run has finished
        self.status.configure(text="Stopping after the step in hand…", fg=MUTED, font=ui_font(9))
        self.write("Stopping: the file in hand is finished or dropped, the rest are left.")

    def finish(self, results: list):
        self.stop_button.pack_forget()
        self.set_busy(False)
        self.results = results   # one per copy made, or file that wasn't: for the results window
        converted = [r.output for r in results if r.converted]
        failed = [r.source for r in results if r.error]
        slice_failed = [r.output for r in results if r.slice_failed]
        # what a problem report would need
        self.last_run = list(dict.fromkeys([*getattr(self, "run_files", []), *converted]))
        self.progress.configure(value=self.progress["maximum"])
        ok = bool(converted) and not failed and not slice_failed
        if any(r.stopped for r in results):
            left = sum(r.stopped for r in results)
            text = (f"Stopped: {len(converted)} converted, {left} not started" if converted
                    else f"Stopped: nothing was converted, {left} not started")
            ok = False
        elif ok:
            text = (f"✓ Done: {converted[0].name} is ready" if len(converted) == 1
                    else f"✓ Done: all {len(converted)} files converted")
        elif converted and slice_failed and not failed:
            text = f"Done, but {len(slice_failed)} file(s) failed the test slice (see above)"
        elif converted:
            text = f"Done: {len(converted)} converted, {len(failed)} not converted (see above)"
        else:
            text = "✗ Nothing was converted (see above)"
        colour = OK_COLOUR if ok else FAIL_COLOUR
        if converted:
            self.last_output = converted[-1]
            self.show.pack(side="right")
            self.update_open_button()
            slicer = self.chosen_slicer()
            if slicer and len(converted) == 1:
                if self.open_last():
                    text += f", opening in {slicer.label}"
            elif slicer:
                text += f". Use Open to load {self.last_output.name}"
        self.status.configure(text=text, fg=colour, font=ui_font(10, "bold"))
        self.remember_run(results, text, ok)
        self.write(text.lstrip("✓✗ ").join(("── ", " ──")) + "\n", "done" if ok else "fail")
        self.root.bell()
        self.show_results(text, ok)

    def remember_run(self, results: list, headline: str, ok: bool):
        """the last run, for its card on the Convert tab"""
        self.last_files = list(getattr(self, "run_files", []))
        self.last_target = getattr(self, "run_target", self.target())
        self.last_headline = (headline, ok)
        done = {r.source for r in results if r.converted}
        self.last_failed = list(dict.fromkeys(r.source for r in results if (r.error or r.stopped)
                                              and r.source not in done))
        self.last_counts = (len(done), len({r.source for r in results if r.error}),
                            len({r.source for r in results if r.stopped}))
        self.update_last_card()
        if getattr(self, "plan", None) is None:
            self.show_drop_zone(True)

    def update_last_card(self):
        if not self.last_files:
            return
        files, now = self.last_files, self.target()
        count = len(files)
        done, failed, left = self.last_counts
        parts = [f"{done} converted"] + ([f"{failed} failed"] if failed else []) + (
            [f"{left} not started"] if left else [])
        what = f"{count} files" if count > 1 else files[0].name
        self.last_text.configure(text=f"Last run: {what} for the {self.last_target.label}   ·   " + " · ".join(parts))
        same = "the same file" if count == 1 else f"the same {count} files"
        again = ("shows its colours again" if count == 1
                 else f"makes {same}")
        if now.key != self.last_target.key:
            why = (f"The printer changed since. Convert again {again} for the {now.label} with what's chosen "
                   "above, without choosing them again.")
        else:
            why = (f"Convert again {again} with what's chosen above (another print profile, say), "
                   "without choosing them again.")
        self.last_why.configure(text=why)
        if self.last_failed:
            n = len(self.last_failed)
            self.failed_button.configure(text="Only the failed one" if n == 1 else f"Only the {n} failed")
            self.failed_button.pack(side="left", padx=(self.px(8), 0))
        else:
            self.failed_button.pack_forget()

    def convert_again(self):
        self.again(self.last_files)

    def convert_failed(self):
        self.again(self.last_failed)

    def again(self, files: list[Path]):
        files = [f for f in files if Path(f).exists()]
        if not files or self.busy:
            return
        if len(files) == 1 and len(self.last_files) == 1:
            self.prepare(files[0])     # one file: its colours, for the printer chosen now
        else:
            self.run(files)

    def show_results(self, headline: str, ok: bool):
        """a small window with each file's outcome, so it isn't missed in the log"""
        results = getattr(self, "results", [])
        if not results:
            return
        old = getattr(self, "results_window", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        win = self.results_window = self.popup()
        win.title("Conversion results")
        win.resizable(False, False)
        win.transient(self.root)
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        tk.Label(box, text=headline.split(", opening")[0], fg=OK_COLOUR if ok else FAIL_COLOUR,
                 font=ui_font(11, "bold"), wraplength=self.px(460), justify="left",
                 **({"bg": self.bg} if self.bg else {})).pack(anchor="w", pady=(0, 8))
        sendable = [r for r in results if r.converted and sendprint.kind_for(r.target.vendor, r.target.key)]
        shown = results[:8]
        for item in shown:
            row = ttk.Frame(box)
            row.pack(fill="x", anchor="w", pady=(4, 0))
            failed = not item.ok
            mark = tk.Label(row, text="✗" if failed else "✓", fg=FAIL_COLOUR if failed else OK_COLOUR,
                            font=ui_font(10, "bold"), **({"bg": self.bg} if self.bg else {}))
            mark.pack(side="left", anchor="n")
            text = ttk.Frame(row)
            text.pack(side="left", padx=(6, 0), fill="x")
            ttk.Label(text, text=item.name, font=ui_font(10, "bold")).pack(anchor="w")
            for line, colour in self.result_lines(item):
                ttk.Label(text, text=line, foreground=colour, wraplength=self.px(430), justify="left").pack(anchor="w")
            if len(results) > 1:   # each file's own buttons; one file uses the ones at the bottom
                own = ttk.Frame(row)
                own.pack(side="right", anchor="n", padx=(12, 0))
                if item in sendable:
                    ttk.Button(own, text="Send…", width=9,
                               command=lambda i=item: self.send_dialog(sendable, sendable.index(i))).pack(
                        side="right", padx=(4, 0))
                if item.changes:
                    ttk.Button(own, text="Settings…", width=9,
                               command=lambda i=item: self.show_changes(i)).pack(side="right")
        if len(results) > len(shown):
            ttk.Label(box, text=f"…and {len(results) - len(shown)} more; see the log.",
                      foreground=MUTED).pack(anchor="w", pady=(6, 0))
        buttons = ttk.Frame(box)
        buttons.pack(fill="x", pady=(14, 0))
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Report a problem…", command=self.report_problem).pack(side="left")
        if sendable:
            ttk.Button(buttons, text="Send to printer…" if len(sendable) == 1 else "Send all to printer…",
                       command=lambda: self.send_dialog(sendable, send_all=len(sendable) > 1)).pack(
                side="right", padx=(6, 0))
        if self.last_output is not None and any(r.converted for r in results):
            ttk.Button(buttons, text="Show in folder", command=self.show_in_folder).pack(side="right", padx=6)
        changed = [r for r in results if r.changes]
        if len(changed) == 1 and len(results) == 1:
            ttk.Button(buttons, text="Settings…",
                       command=lambda: self.show_changes(changed[0])).pack(side="right", padx=(6, 0))
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Return>", lambda e: win.destroy())
        win.focus_set()

    def show_changes(self, item):
        """every setting the conversion kept, adapted, replaced or left out"""
        win = self.popup()
        win.title(f"Settings: {item.name}")
        win.transient(self.root)
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=changes.summary(item.changes), font=ui_font(10, "bold")).pack(anchor="w")
        frame = ttk.Frame(box)
        frame.pack(fill="both", expand=True, pady=(8, 0))
        text = tk.Text(frame, width=96, height=30, wrap="none", font=("Consolas", 9) if sys.platform == "win32"
                       else ("Menlo", 10) if sys.platform == "darwin" else ("DejaVu Sans Mono", 9))
        bar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.tag_configure("head", font=ui_font(10, "bold"), spacing1=8)
        for line in changes.lines(item.changes):
            text.insert("end", line + "\n", () if line.startswith("  ") else ("head",))
        text.configure(state="disabled")
        ttk.Button(box, text="Close", command=win.destroy).pack(anchor="e", pady=(10, 0))
        win.bind("<Escape>", lambda e: win.destroy())
        self.changes_text = text  # for tests

    @staticmethod
    def result_lines(item) -> list[tuple[str, str]]:
        """the short lines under a file's name: what came out, and what to look at"""
        if item.stopped:
            return [("Not converted: stopped before it", MUTED)]
        if item.error:
            return [(f"Not converted: {item.error}", FAIL_COLOUR)]
        lines = []
        result = item.slice
        if result is not None and not result.ok:
            lines.append((f"Test slice failed: {result.error}", FAIL_COLOUR))
        elif result is not None:
            h, m = divmod(result.seconds // 60, 60)
            parts = [f"{h} h {m} min" if h else f"{m} min", f"{result.grams:.0f} g"]
            if result.plates > 1:
                parts.append(f"{result.plates} plates")
            total, missing = item.cost or (0.0, 0)
            if total:
                parts.append(money(total, item.currency) + (" so far" if missing else ""))
            lines.append(("  ·  ".join(parts), "#1f2328"))
            if missing:
                lines.append((f"{missing} filament{'s' if missing > 1 else ''} without a price; "
                              "set one with the ⚙ beside it", WARN_COLOUR))
        else:
            lines.append(("Converted (not test sliced)", MUTED))
        if item.sheet:
            lines.append((f"Load sheet saved: {item.sheet.name}", MUTED))
        swaps = item.swaps
        for line in swaps[:4]:
            lines.append((line, "#1f2328"))
        if len(swaps) > 4:
            lines.append((f"and {len(swaps) - 4} more spool changes in the log", MUTED))
        warnings = item.warnings
        for warning in warnings[:3]:
            lines.append((f"⚠ {warning}", WARN_COLOUR))
        extra = len(warnings) - 3
        if extra > 0:
            lines.append((f"⚠ and {extra} more in the log", WARN_COLOUR))
        return lines

    def header(self, root):
        """a slim dark band with the logo, like the website's"""
        band = tk.Frame(root, bg=BRAND_DARK, padx=12, pady=8)
        band.pack(fill="x")
        tk.Label(band, image=self.icon(32), bg=BRAND_DARK).pack(side="left")
        tk.Label(band, text="PlateShift", font=ui_font(13, "bold"), fg=BRAND_TEXT, bg=BRAND_DARK).pack(
            side="left", padx=(8, 0))
        tk.Label(band, text="MakerWorld, Printables and Creality Cloud projects for your own printer · "
                            "your projects stay on this computer",
                 fg=BRAND_MUTED, bg=BRAND_DARK, font=ui_font(9)).pack(side="left", padx=(12, 0))
        tk.Frame(root, bg=BRAND_BLUE, height=2).pack(fill="x")  # a thin blue rule under it


def main(files: list[str] | None = None) -> int:
    if files is None:
        files = sys.argv[1:]
    projects = [Path(f) for f in files or [] if f.lower().endswith(".3mf")]
    # one window: started again (open with on a 3MF, say), the open one takes the files
    one = instance.Instance(_settings_file().parent)
    if not one.claim():
        request = one.hand_over(projects)
        if request is not None and one.delivered(request):
            return 0
        # nobody collected them (that window was closing): a window here after all
    make_dpi_aware()   # before the window, or windows takes no notice
    root = tk.Tk()
    app = App(root, projects)
    app.watch_instance(one)
    root.mainloop()
    one.release()
    return 0
