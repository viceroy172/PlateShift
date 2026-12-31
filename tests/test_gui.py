from __future__ import annotations

import dataclasses
import json
import re
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import tkinter as tk
    import tkinter.ttk  # noqa: F401  (tk.ttk)
    _root = tk.Tk()
    _root.update_idletasks()
    _root.destroy()
    HAVE_TK = True
except Exception:  # no tk, or no display (e.g. headless linux ci)
    HAVE_TK = False

from make_project import bambu_settings, write_project  # noqa: E402
from test_convert import MACHINE, make_profiles  # noqa: E402

from plateshift import paint  # noqa: E402
from plateshift.printers import Target  # noqa: E402
from plateshift.profiles import ProfileLibrary  # noqa: E402

FOUR = Target("four", "Four heads", "Testvendor", MACHINE, "0.20mm Standard @T", 4, "Four")
ONE = Target("one", "One head", "Testvendor", MACHINE, "0.20mm Standard @T", 1, "One")
CREALITY = Target("cfs", "Slots", "Testvendor", MACHINE, "0.20mm Standard @T", 4, "Slots",
                  slicers=("Creality Print", "OrcaSlicer"), slot="Slot")


def swap_gui(name: str, value):
    """value in place of name wherever the window looks it up: plateshift.gui and each
    plateshift.ui module that has it. returns what puts them all back"""
    import plateshift.gui  # noqa: F401  (loads the ui modules)
    modules = [m for n, m in list(sys.modules.items())
               if n == "plateshift.gui" or n == "plateshift.ui" or n.startswith("plateshift.ui.")]
    saved = [(m, vars(m)[name]) for m in modules if name in vars(m)]
    if not saved:
        raise AttributeError(f"the window has no {name}")
    for m, _ in saved:
        setattr(m, name, value)

    def restore():
        for m, old in saved:
            setattr(m, name, old)
    return restore


def made(output: Path, target, **kw):
    """a copy as a run leaves it, for the results and send windows"""
    from plateshift.pipeline import FileResult
    return FileResult(output.with_name("project.3mf"), target, output=output, **kw)


@unittest.skipUnless(HAVE_TK, "needs Tk and a display")
class WindowTests(unittest.TestCase):
    def setUp(self):
        import plateshift.gui as gui
        self.gui = gui
        self.tmp = Path(tempfile.mkdtemp())
        user = self.tmp / "user" / "process"
        user.mkdir(parents=True)
        (user / "0.20mm Mine @T.json").write_text(
            '{"name": "0.20mm Mine @T", "inherits": "0.20mm Standard @T", "wall_loops": "5"}', encoding="utf-8")
        self.lib = ProfileLibrary(make_profiles(self.tmp / "profiles"), "Testvendor",
                                       [("OrcaSlicer", user.parent)])
        # the window sweeps old scratch folders as it opens: not this computer's, in a test
        real_sweep = gui.scratch.sweep
        gui.scratch.sweep = lambda *a, **k: 0
        self.addCleanup(setattr, gui.scratch, "sweep", real_sweep)
        # and never asks github for a new version in a test: it records being asked instead
        self.asked_for_updates = []
        real_latest = gui.updates.latest
        gui.updates.latest = lambda *a, **k: self.asked_for_updates.append(1) or self.latest_release
        self.latest_release = None
        self.addCleanup(setattr, gui.updates, "latest", real_latest)
        self.addCleanup(swap_gui("TARGETS", [FOUR, ONE, CREALITY]))
        self.addCleanup(swap_gui("_settings_file", lambda: self.tmp / "settings.json"))
        self.addCleanup(swap_gui("find_slicers", lambda: []))
        (self.tmp / "settings.json").write_text(json.dumps({"printer": ONE.label, "test_slice": False}))
        self.open_window()

    def open_window(self):
        self.root = tk.Tk()
        self.root.bell = lambda: None
        self.app = self.gui.App(self.root, [])
        self.app.library = lambda target: (target, self.lib)

    def close_window(self):
        self.app.clear_scratch()
        self.root.update_idletasks()   # lets waiting popups centre themselves first
        for pending in self.root.tk.call("after", "info"):
            self.root.after_cancel(pending)
        self.root.destroy()

    def tearDown(self):
        self.close_window()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait(self, condition, timeout=20.0):
        end = time.time() + timeout
        while not condition():
            if time.time() > end:
                self.fail("window didn't get there in time")
            self.root.update()
            time.sleep(0.02)

    def six_colours(self) -> Path:
        colours = ["#000000", "#101010", "#FFFFFF", "#F0F0F0", "#FF0000", "#00AA00"]
        settings = bambu_settings(filament_type=["PLA"] * 6, filament_colour=colours,
                                  filament_settings_id=["Bambu PLA Basic @BBL X1C"] * 6)
        return write_project(self.tmp / "six.3mf", settings, [[(30 + 30 * i, 128) for i in range(6)]],
                             paint={i: paint.encode(i) for i in range(1, 7)})

    def panel_ready(self):
        return getattr(self.app, "plan", None) is not None and not self.app.busy

    def test_your_print_profile_is_offered_remembered_and_used(self):
        app = self.app
        app.printer.set(FOUR.label)
        mine = "0.20mm Mine @T  (yours, OrcaSlicer)"
        self.wait(lambda: mine in app.process_picker.cget("values"))
        values = list(app.process_picker.cget("values"))
        self.assertEqual(values[:2], [self.gui.AUTO_PROCESS, mine])
        self.assertEqual(str(app.keeper.cget("state")), "disabled")  # nothing to keep over automatic

        app.process_choice.set(mine)
        self.assertEqual(app.chosen_process(), "0.20mm Mine @T")
        self.assertEqual(str(app.keeper.cget("state")), "normal")
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertEqual(saved["process_by_printer"][FOUR.key], "0.20mm Mine @T")

        # another printer starts on automatic; coming back restores the choice
        app.printer.set(ONE.label)
        self.wait(lambda: mine in app.process_picker.cget("values"))
        self.assertEqual(app.process_choice.get(), self.gui.AUTO_PROCESS)
        app.printer.set(FOUR.label)
        self.wait(lambda: app.process_choice.get() == mine)

        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        with zipfile.ZipFile(app.last_output) as z:
            s = json.loads(z.read("Metadata/project_settings.config"))
        self.assertEqual((s["print_settings_id"], s["wall_loops"]), ("0.20mm Mine @T", "5"))

    def test_the_designers_speeds_on_request_and_remembered(self):
        app = self.app
        app.printer.set(FOUR.label)
        self.assertFalse(app.keep_speeds.get())   # off unless asked
        app.keep_speeds.set(True)
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertTrue(saved["keep_speeds"])
        asked = []
        pipeline = self.gui.pipeline
        real = pipeline.convert
        pipeline.convert = lambda *a, **kw: asked.append(a[4].keep_speeds) or real(*a, **kw)
        self.addCleanup(setattr, pipeline, "convert", real)
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        self.assertEqual(asked, [True])

    def test_never_asks_about_updates_unless_switched_on(self):
        end = time.time() + 1.0
        while time.time() < end:
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(self.asked_for_updates, [])
        self.assertFalse(self.app.update_note.winfo_manager())

    def test_a_new_version_is_shown_when_checking_is_on(self):
        app = self.app
        self.latest_release = ("99.0.0", "https://github.com/viceroy172/PlateShift/releases/tag/v99.0.0")
        app.settings["check_updates"] = True
        app.check_for_updates()
        self.wait(lambda: app.update_note.winfo_manager())
        self.assertIn("99.0.0", str(app.update_note.cget("text")))
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertGreater(saved["update_checked"], 0)
        opened = []
        real_open = self.gui.webbrowser.open
        self.gui.webbrowser.open = opened.append
        self.addCleanup(setattr, self.gui.webbrowser, "open", real_open)
        app.update_note.event_generate("<Button-1>")
        self.assertEqual(opened, ["https://github.com/viceroy172/PlateShift/releases/tag/v99.0.0"])
        # asked again within the day: not sent
        before = len(self.asked_for_updates)
        app.check_for_updates()
        self.root.update()
        self.assertEqual(len(self.asked_for_updates), before)

    def test_no_note_when_this_is_the_newest(self):
        app = self.app
        self.latest_release = (self.gui.__version__, "https://github.com/viceroy172/PlateShift/releases/latest")
        app.settings["check_updates"] = True
        app.check_for_updates()
        self.wait(lambda: self.asked_for_updates)
        for _ in range(10):
            self.root.update()
        self.assertFalse(app.update_note.winfo_manager())

    def test_update_check_switch_and_check_now_in_options(self):
        app = self.app
        app.show_tab("options")
        self.assertFalse(app.options_vars["updates"].get())   # off unless asked
        app.options_vars["updates"].set(True)
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertTrue(saved["check_updates"])
        self.latest_release = ("99.0.0", "https://github.com/viceroy172/PlateShift/releases/tag/v99.0.0")
        app.settings["update_checked"] = time.time()   # checked a moment ago
        app.options_vars["check_now"]()                # asks anyway
        self.wait(lambda: app.update_note.winfo_manager())
        self.assertIn("99.0.0", str(app.options_vars["update_status"].cget("text")))

    def test_licences_window(self):
        from plateshift import REPO_URL
        from plateshift.licence_texts import LICENCES
        self.assertEqual([n for n, _, _ in LICENCES],
                         ["PlateShift", "Python", "Tcl/Tk", "PyInstaller", "ChromaPrint3D colour databases"])
        chroma = LICENCES[-1]
        self.assertIn("Apache", chroma[1])
        self.assertIn("neroued", chroma[2])
        self.assertIn("Apache License", chroma[2])
        self.app.about()
        buttons = []

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_class() == "TButton":
                    buttons.append(c)
                walk(c)
        walk(self.app.about_page)
        next(b for b in buttons if str(b.cget("text")) == "Licences…").invoke()
        win = self.app.licences_window
        texts = []

        def find(w):
            for c in w.winfo_children():
                if c.winfo_class() == "Text":
                    texts.append(c)
                if c.winfo_class() == "Listbox":
                    self.names = c
                find(c)
        find(win)
        shown = texts[0].get("1.0", "end")
        self.assertIn("WITHOUT ANY WARRANTY", shown)  # the notice the AGPL asks for
        self.assertIn(REPO_URL, shown)
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", shown)
        self.root.update()
        self.names.selection_clear(0, "end")
        self.names.selection_set(1)
        self.names.event_generate("<<ListboxSelect>>")
        self.root.update()
        self.assertIn("PYTHON SOFTWARE FOUNDATION LICENSE", texts[0].get("1.0", "end"))
        self.assertEqual(str(texts[0].cget("state")), "disabled")
        self.app.licences()  # a second click brings the same window forward
        self.assertIs(self.app.licences_window, win)

    def test_about_shows_the_version_and_github_link(self):
        from plateshift import REPO_URL, __version__
        opened = []
        self.gui.webbrowser.open, saved = opened.append, self.gui.webbrowser.open
        self.addCleanup(setattr, self.gui.webbrowser, "open", saved)
        self.app.about()
        self.app.about()
        # a tab, not a window of its own
        self.assertEqual([w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)], [])
        self.assertEqual(self.app.tabs.select(), str(self.app.about_page))
        windows = [self.app.about_page]
        labels = {}

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_class() in ("Label", "TLabel"):
                    labels[str(c.cget("text"))] = c
                walk(c)
        walk(windows[0])
        self.assertIn(f"Version {__version__}", labels)
        self.assertFalse(any("@" in text for text in labels))  # no email address in the app
        self.root.update()  # tk only delivers clicks to widgets on screen
        labels[REPO_URL].event_generate("<Button-1>")
        self.assertEqual(opened, [REPO_URL])

    def test_new_downloads_open_in_the_panel(self):
        app = self.app
        folder = self.tmp / "downloads"
        folder.mkdir()
        app.options()
        self.assertEqual(app.tabs.select(), str(app.options_page))   # a tab, not a window
        self.assertEqual([w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)], [])
        self.assertFalse(app.options_vars["watch"].get())
        app.start_watching(folder)
        src = self.six_colours()
        shutil.copy(src, folder / "Dragon.3mf")
        app.watcher.since = 0          # as if the watch began before the download
        app.watcher.check()            # first sighting; the next tick sees it finished
        self.wait(lambda: getattr(app, "plan_source", None) == folder / "Dragon.3mf" and self.panel_ready())
        self.assertIn("New download: Dragon.3mf", self.log())
        app.stop_watching()
        self.assertIsNone(app.watcher)
        # notifications of finished prints: on unless switched off
        self.assertTrue(app.options_vars["notify"].get())
        app.options_vars["notify"].set(False)
        self.assertFalse(json.loads((self.tmp / "settings.json").read_text())["notify_prints"])
        # the option is remembered
        app.options_vars["watch"].set(True)
        self.assertTrue(json.loads((self.tmp / "settings.json").read_text())["watch_downloads"])
        app.stop_watching()

    def test_report_a_problem_after_a_run(self):
        app = self.app
        app.printer.set(FOUR.label)
        src = self.six_colours()
        app.handle_files([src])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        self.assertEqual(app.last_run, [src, app.last_output])
        opened, revealed = [], []
        saved = (self.gui.webbrowser.open, self.gui.messagebox.askokcancel)
        self.gui.webbrowser.open = opened.append
        self.addCleanup(swap_gui("reveal", revealed.append))
        self.gui.messagebox.askokcancel = lambda *a, **k: False
        try:
            app.report_problem()          # said no: nothing made
            self.assertEqual(revealed, [])
            self.gui.messagebox.askokcancel = lambda *a, **k: True
            app.report_problem()
            self.root.update()   # its "saved" line reaches the log
            # again with nothing new: no second zip, browser only if asked
            asked = []
            real_yesno = self.gui.messagebox.askyesno
            self.gui.messagebox.askyesno = lambda *a, **k: asked.append(a) or False
            try:
                app.report_problem()
            finally:
                self.gui.messagebox.askyesno = real_yesno
            self.assertEqual((len(asked), len(revealed), len(opened)), (1, 1, 1))
        finally:
            self.gui.webbrowser.open, self.gui.messagebox.askokcancel = saved
        self.assertEqual(len(revealed), 1)
        with zipfile.ZipFile(revealed[0]) as z:
            self.assertIn("files/six.3mf", z.namelist())
            self.assertIn("files/six - Four.3mf", z.namelist())
            self.assertIn("six - Four.3mf", z.read("log.txt").decode())
        self.assertIn("/issues/new?", opened[0])

    def test_add_and_remove_a_printer(self):
        app = self.app
        root = self.tmp / "profiles"
        real = self.gui.catalogue.vendors
        self.gui.catalogue.vendors = lambda roots=None: {"Testvendor": root}
        self.addCleanup(setattr, self.gui.catalogue, "vendors", real)
        before = len(app.targets)
        app.printer_wizard()
        app.wizard["brand"].set("Testvendor")
        self.assertEqual(app.wizard["model"].get(), "Test C5P")
        # it's already a built-in printer (FOUR uses the same profile), so it's just chosen,
        # and the window says so before you click
        self.assertEqual(str(app.wizard["button"].cget("text")), "Choose")
        self.assertIn(FOUR.label, str(app.wizard["already"].cget("text")))
        app.wizard["add"]()
        self.assertEqual(len(app.targets), before)
        self.assertEqual(app.printer.get(), FOUR.label)

        # without the built-in ones it's added as yours
        app.targets = [t for t in app.targets if t.toolheads != 4]  # FOUR and CREALITY share its profile
        app.printer.set(ONE.label)
        app.printer_wizard()
        app.wizard["brand"].set("Testvendor")
        self.assertEqual(str(app.wizard["button"].cget("text")), "Add")
        self.assertEqual(str(app.wizard["already"].cget("text")), "")
        app.wizard["add"]()
        added = app.target()
        self.assertEqual(added.label, "Testvendor Test C5P")
        self.assertEqual(added.toolheads, 4)
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertEqual([d["label"] for d in saved["my_printers"]], ["Testvendor Test C5P"])
        self.assertIn("Testvendor Test C5P", [t.label for t in app.my_printers()])
        self.assertEqual(app.model.get(), "Test C5P")

        app.remove_printer(added)
        self.assertNotIn(added.label, [t.label for t in app.targets])
        self.assertNotEqual(app.printer.get(), added.label)
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertEqual(saved["my_printers"], [])

    def test_brand_then_model(self):
        gui = self.gui
        other = Target("other", "Otherbrand Speedy", "Otherbrand", MACHINE, "0.20mm Standard @T", 1, "Speedy")
        self.addCleanup(swap_gui("TARGETS", [FOUR, ONE, other]))
        app = self.app
        app.targets = list(gui.TARGETS)
        app.show_printer()
        self.assertEqual(list(app.brand_picker.cget("values")), ["Testvendor", "Otherbrand"])
        app.brand.set("Otherbrand")
        self.assertEqual(app.printer.get(), "Otherbrand Speedy")
        self.assertEqual(app.model.get(), "Speedy")  # the brand isn't repeated
        self.assertEqual(list(app.picker.cget("values")), ["Speedy"])
        app.brand.set("Testvendor")
        self.assertEqual(app.printer.get(), ONE.label)  # the model last used for that brand
        app.model.set(FOUR.label)
        self.assertEqual(app.printer.get(), FOUR.label)
        app.brand.set("Otherbrand")
        app.brand.set("Testvendor")
        self.assertEqual(app.printer.get(), FOUR.label)

    def test_plate_picture_shows_and_enlarges(self):
        from test_preview import PNG
        src = self.six_colours()
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("Metadata/plate_1.png", PNG)
            z.writestr("Metadata/plate_2.png", PNG)
        self.app.handle_files([src])
        self.wait(self.panel_ready)
        self.assertEqual(len(self.app.plate_images), 3)  # two plates and the small copy
        self.app.show_plates(src, self.app.plate_images[:2])
        self.assertTrue(self.app.plates_window.winfo_exists())
        # clicking again doesn't open a second one
        first = self.app.plates_window
        self.app.show_plates(src, self.app.plate_images[:2])
        self.assertIs(self.app.plates_window, first)
        viewers = [w for w in self.root.winfo_children()
                   if isinstance(w, tk.Toplevel) and w.title() == src.name]
        self.assertEqual(len(viewers), 1)

    def three_plates(self) -> Path:
        step = 256 * 1.2
        return write_project(self.tmp / "three.3mf", bambu_settings(),
                             [[(128, 128)], [(128 + step, 128)], [(128, 128 - step)]])

    def test_single_plate_has_no_plate_choice(self):
        self.app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.assertEqual(len(self.app.plate_vars), 1)
        self.assertFalse(hasattr(self.app, "plates_note") and self.app.plates_note.winfo_exists())

    def test_chosen_plates_go_in_one_file(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.three_plates()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        self.assertEqual(app.chosen_plates(), [1, 2, 3])
        self.assertEqual(str(app.plates_note.cget("text")), "all plates")
        app.plate_vars[1].set(False)
        self.assertEqual(str(app.plates_note.cget("text")), "2 of 3 plates")
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        self.assertEqual(app.last_output.name, "three - Four.3mf")
        self.assertIn("Kept plates 1, 3 of 3 (now plates 1-2)", self.log())

    def test_mixed_colours_say_what_they_are_made_of(self):
        from test_mixes import mixed_settings
        src = write_project(self.tmp / "mixed.3mf", mixed_settings(),
                            [[(40, 40), (80, 40), (120, 40), (160, 40)]],
                            paint={1: paint.encode(5), 2: paint.encode(6)})
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([src])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        texts = []

        def walk(w):
            for child in w.winfo_children():
                if isinstance(child, tk.ttk.Label):
                    texts.append(str(child.cget("text")))
                walk(child)
        walk(app.colours_frame)
        self.assertIn("mix of 3 + 4", texts)
        self.assertIn("mix of 3 + 4 + 1", texts)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        self.assertIn("Mixed colour 5", self.log())

    def test_one_file_per_plate(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.three_plates()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        app.plate_vars[0].set(False)
        app.split_plates.set(True)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        made = sorted(p.name for p in self.tmp.glob("three - Four - plate *.3mf"))
        self.assertEqual(made, ["three - Four - plate 2.3mf", "three - Four - plate 3.3mf"])

    def plate_per_colour(self) -> Path:
        # six colours, a plate each: more colours than four toolheads
        colours = ["#000000", "#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF"]
        settings = bambu_settings(filament_type=["PLA"] * 6, filament_colour=colours,
                                  filament_settings_id=["Bambu PLA Basic @BBL X1C"] * 6)
        step = 256 * 1.2
        src = write_project(self.tmp / "plates.3mf", settings,
                            [[(128 + step * (i % 3), 128 - step * (i // 3))] for i in range(6)])
        with zipfile.ZipFile(src) as z:
            entries = {n: z.read(n) for n in z.namelist()}
        entries["Metadata/model_settings.config"] = re.sub(
            r'(<object id="(\d+)"><metadata key="extruder" value=")\d+', lambda m: m.group(1) + m.group(2),
            entries["Metadata/model_settings.config"].decode()).encode()
        with zipfile.ZipFile(src, "w") as z:
            for n, data in entries.items():
                z.writestr(n, data)
        return src

    def test_offers_one_file_per_plate_when_that_keeps_every_colour(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.plate_per_colour()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        self.wait(lambda: getattr(app, "split_offer", None) is not None)
        self.assertIn("one file per plate", app.split_offer_text.lower())
        self.assertFalse(app.split_plates.get())
        app.split_offer.invoke()
        self.assertTrue(app.split_plates.get())

    def test_no_file_per_plate_offer_when_every_colour_fits(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.three_plates()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        end = time.time() + 1.5
        while time.time() < end:
            self.root.update()
            time.sleep(0.02)
        self.assertIsNone(getattr(app, "split_offer", None))

    def test_colours_follow_the_ticked_plates(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.plate_per_colour()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        whole = app.plan
        self.assertEqual(len(set(app.current_merge())), 4)
        for i, var in enumerate(app.plate_vars):
            var.set(i == 4)
        self.wait(lambda: app.plan is not whole)
        self.assertEqual([f.used for f in app.plan.filaments], [False] * 4 + [True, False])
        self.assertEqual(set(app.current_merge()), {1})
        self.assertEqual(app.head_colours.get(1, self.gui.lead_colour(app.plan, app.current_merge(), 1)),
                         "#FFFF00")
        # every plate again: the whole project's colours are back
        for var in app.plate_vars:
            var.set(True)
        self.wait(lambda: app.plan is whole)
        self.assertEqual(len(set(app.current_merge())), 4)
        # a toolhead changed by hand stays when plates are ticked
        app.merge_vars[5].set("2" if app.current_merge()[5] != 2 else "3")
        mine = app.current_merge()
        app.plate_vars[0].set(False)
        end = time.time() + 1.0
        while time.time() < end:
            self.root.update()
            time.sleep(0.02)
        self.assertIs(app.plan, whole)
        self.assertEqual(app.current_merge(), mine)

    def test_a_ticked_plate_converts_in_its_own_colour(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.plate_per_colour()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        whole = app.plan
        for i, var in enumerate(app.plate_vars):
            var.set(i == 1)
        self.wait(lambda: app.plan is not whole)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        with zipfile.ZipFile(app.last_output) as z:
            s = json.loads(z.read("Metadata/project_settings.config"))
        self.assertEqual(s["filament_colour"], ["#FF0000"])

    def test_no_plates_ticked_converts_nothing(self):
        app = self.app
        app.handle_files([self.three_plates()])
        self.wait(self.panel_ready)
        for var in app.plate_vars:
            var.set(False)
        self.assertEqual(str(app.plates_note.cget("text")), "no plates ticked")
        shown = []
        real = self.gui.messagebox.showinfo
        self.gui.messagebox.showinfo = lambda *a, **k: shown.append(a)
        try:
            app.convert_plan()
        finally:
            self.gui.messagebox.showinfo = real
        self.assertEqual(len(shown), 1)
        self.assertIsNotNone(app.plan)  # the panel stays open

    def test_plate_viewer_ticks_plates(self):
        from test_preview import PNG
        src = self.three_plates()
        with zipfile.ZipFile(src, "a") as z:
            for i in (1, 2, 3):
                z.writestr(f"Metadata/plate_{i}.png", PNG)
        app = self.app
        app.handle_files([src])
        self.wait(self.panel_ready)
        app.show_plates(src, app.plate_images[:3])
        win = app.plates_window
        bar = win.winfo_children()[1].winfo_children()
        tick = next(w for w in bar if w.winfo_class() == "TCheckbutton")
        next(w for w in bar if str(w.cget("text")) == ">").invoke()
        tick.invoke()  # untick plate 2
        self.assertEqual(app.chosen_plates(), [1, 3])

    def named_project(self, *words, installed: bool = False):
        """a design with text in it, and the file of the font it's in"""
        from make_font import make_font
        from test_letters import text_project

        from plateshift import fonts
        file = make_font(self.tmp / "block.ttf")
        real, folder = fonts.folders, self.tmp / "fonts"
        folder.mkdir()
        if installed:
            make_font(folder / "block.ttf")
        real_own, own = fonts.own_folder, self.tmp / "own"
        fonts.own_folder = lambda: own
        self.addCleanup(setattr, fonts, "own_folder", real_own)
        fonts.folders = lambda: [folder, own]    # not this computer's own
        fonts._installed.cache_clear()
        self.addCleanup(fonts._installed.cache_clear)
        self.addCleanup(setattr, fonts, "folders", real)
        return text_project(self.tmp / "names.3mf", fonts.Font(file), list(words)), file

    def type_text(self, index: int, words: str):
        entry = self.app.text_boxes[self.app.texts[index].key]
        entry.delete("1.0", "end")
        entry.insert("1.0", words)

    def converted_texts(self):
        from plateshift.convert import design_texts
        app = self.app
        app.convert_plan()
        self.wait(lambda: not app.busy)
        self.assertTrue(app.results and app.results[0].converted, app.results)
        return [t.text for t in design_texts(app.results[0].output)[0]]

    def test_a_name_in_the_design_can_be_changed(self):
        app = self.app
        app.printer.set(FOUR.label)
        source, _ = self.named_project("LO", "TO", installed=True)
        app.handle_files([source])
        self.wait(lambda: self.panel_ready() and app.text_boxes)
        self.assertEqual(app.font_buttons, {})        # its font is here: nothing to choose
        self.type_text(1, "TOLL")
        self.assertEqual(self.converted_texts(), ["LO", "TOLL"])

    def test_a_missing_font_is_chosen_from_a_file_and_remembered(self):
        from make_font import make_font
        app = self.app
        app.printer.set(FOUR.label)
        source, file = self.named_project("LO")
        app.handle_files([source])
        self.wait(lambda: self.panel_ready() and app.text_boxes)
        entry = next(iter(app.text_boxes.values()))
        self.assertEqual(str(entry.cget("state")), "disabled")
        self.assertEqual(list(app.font_buttons), ["Test Block"])
        app.use_font("Test Block", make_font(self.tmp / "wide.ttf", wide=1.2))    # the wrong one
        self.assertIn("different shape", app.text_note.cget("text"))
        self.assertEqual(str(entry.cget("state")), "disabled")
        app.use_font("Test Block", file)
        self.assertEqual((str(entry.cget("state")), app.font_buttons, app.text_note.cget("text")), ("normal", {}, ""))
        self.assertEqual(app.settings["font_files"], {"Test Block": str(file)})
        self.type_text(0, "TO")
        self.assertEqual(self.converted_texts(), ["TO"])

    def test_tab_goes_through_the_names_in_plate_order(self):
        app = self.app
        app.printer.set(FOUR.label)
        source, _ = self.named_project("LO", "TO", "IO", "LL", "OL", "OT", installed=True)
        app.handle_files([source])
        self.wait(lambda: self.panel_ready() and app.text_boxes)
        at = first = app.text_boxes[app.texts[0].key]
        seen = []
        for _ in app.texts:
            seen.append(at.get("1.0", "end-1c"))
            at = at.tk_focusNext()
        self.assertEqual(seen, ["LO", "TO", "IO", "LL", "OL", "OT"])
        self.assertIsNot(at, first)

    def selected(self, entry) -> str:
        return entry.get("sel.first", "sel.last") if entry.tag_ranges("sel") else ""

    def name_boxes(self, *words):
        app = self.app
        app.printer.set(FOUR.label)
        source, _ = self.named_project(*words, installed=True)
        app.handle_files([source])
        self.wait(lambda: self.panel_ready() and app.text_boxes)
        self.root.update()
        return [app.text_boxes[t.key] for t in app.texts]

    def test_going_to_a_name_selects_it_so_typing_replaces_it(self):
        first, second = self.name_boxes("LO", "TO")
        first.focus_force()
        self.root.update()
        first.event_generate("<Tab>")
        self.root.update()
        self.assertEqual(self.selected(second), "TO")
        second.event_generate("<KeyPress>", keysym="I", when="now")
        self.assertEqual(second.get("1.0", "end-1c"), "I")
        second.event_generate("<Shift-Tab>")
        self.root.update()
        self.assertEqual(self.selected(first), "LO")

    def click(self, entry, x=6, drag=0):
        entry.event_generate("<ButtonPress-1>", x=x, y=8)
        if drag:
            entry.event_generate("<B1-Motion>", x=x + drag, y=8)
        entry.event_generate("<ButtonRelease-1>", x=x + drag, y=8)
        self.root.update()

    def test_the_first_click_selects_the_name_and_the_next_puts_the_cursor(self):
        first, second = self.name_boxes("LO", "TO")
        first.focus_force()
        self.root.update()
        self.click(second, x=60, drag=2)      # a hand that isn't quite still
        self.assertEqual(self.selected(second), "TO")
        self.assertIs(self.root.focus_get(), second)
        self.click(second, x=3)
        self.assertEqual(self.selected(second), "")
        self.assertEqual(second.index("insert"), "1.0")

    def test_texts_on_the_same_plate_are_numbered(self):
        from plateshift.convert.text import Editable
        found = [Editable(str(i), "x", "f", plates=p) for i, p in enumerate(([1], [1], [2], [], [3, 4]))]
        self.assertEqual(self.gui.plate_labels(found),
                         ["Plate 1 (1 of 2)", "Plate 1 (2 of 2)", "Plate 2", "", "Plate 3, 4"])

    def download_ready(self, answer: bool, reply):
        """a design whose font isn't here, with the question answered and google played by `reply`"""
        app = self.app
        app.printer.set(FOUR.label)
        source, file = self.named_project("LO")
        asked, fetched = [], []
        self.addCleanup(swap_gui("messagebox", type("Box", (), {
            "askyesno": staticmethod(lambda title, text, **k: asked.append(text) or answer),
            "showinfo": staticmethod(lambda title, text, **k: asked.append(text))})))
        real = self.gui.fontdownload.fetch
        self.gui.fontdownload.fetch = lambda name: fetched.append(name) or reply(file)
        self.addCleanup(setattr, self.gui.fontdownload, "fetch", real)
        app.handle_files([source])
        self.wait(lambda: self.panel_ready() and app.text_boxes)
        return asked, fetched

    def test_a_font_is_only_downloaded_after_a_yes(self):
        app = self.app
        asked, fetched = self.download_ready(False, lambda f: [f.read_bytes()])
        self.assertEqual((asked, fetched), ([], []))      # finding it missing sends nothing
        app.download_font("Test Block")
        self.assertEqual(fetched, [])                     # nor does a no
        self.assertIn("Google Fonts", asked[0])
        self.assertIn("internet", asked[0])
        self.assertIn("Test Block", asked[0])

    def test_a_downloaded_font_is_kept_and_used(self):
        app = self.app
        _, fetched = self.download_ready(True, lambda f: [f.read_bytes()])
        app.download_font("Test Block")
        self.wait(lambda: not app.font_buttons)
        self.assertEqual(fetched, ["Test Block"])
        self.assertTrue(list((self.tmp / "own").glob("*.ttf")))
        self.type_text(0, "TO")
        self.assertEqual(self.converted_texts(), ["TO"])

    def test_a_download_that_isnt_the_designs_font_isnt_kept(self):
        from make_font import make_font
        app = self.app
        self.download_ready(True, lambda f: [make_font(self.tmp / "w.ttf", wide=1.2).read_bytes()])
        app.download_font("Test Block")
        self.wait(lambda: "different" in app.text_note.cget("text"))
        self.assertFalse(list((self.tmp / "own").glob("*.ttf")))
        self.assertIn("Test Block", app.font_buttons)

    def test_a_font_google_hasnt_got_offers_a_web_search(self):
        app = self.app
        opened = []
        self.addCleanup(swap_gui("webbrowser", type("Web", (), {"open": staticmethod(opened.append)})))
        asked, _ = self.download_ready(True, lambda f: [])
        app.download_font("Test Block")
        self.wait(lambda: opened)
        self.assertIn("browser", asked[-1])
        self.assertIn("Test+Block", opened[0])

    def test_no_internet_says_so(self):
        def fail(f):
            raise OSError("no route")
        self.download_ready(True, fail)
        self.app.download_font("Test Block")
        self.wait(lambda: "couldn't be reached" in self.app.text_note.cget("text"))
        self.assertEqual(str(self.app.font_buttons["Test Block"].cget("state")), "normal")

    def test_text_that_cant_be_drawn_keeps_the_panel_open(self):
        app = self.app
        app.printer.set(FOUR.label)
        source, _ = self.named_project("LO", installed=True)
        app.handle_files([source])
        self.wait(lambda: self.panel_ready() and app.text_boxes)
        self.type_text(0, "ZOO")
        app.convert_plan()
        self.assertFalse(app.busy)
        self.assertIsNotNone(app.plan)
        self.assertIn("has no Z", app.text_note.cget("text"))

    def test_a_design_without_text_has_no_text_panel(self):
        app = self.app
        app.handle_files([self.three_plates()])
        self.wait(self.panel_ready)
        self.wait(lambda: not any(t.name.startswith("text") for t in __import__("threading").enumerate()))
        self.assertIsNone(app.text_frame)

    def test_price_comes_from_the_preset_and_the_cog_changes_it(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.six_colours()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        pla = app.head_preset(1)
        self.assertEqual(app.price_of(pla), (app.preset_costs.get(pla), False))
        self.assertIn(str(app.cogs[1].cget("fg")), (self.gui.MUTED,))
        app.price_dialog(1)
        win = app.price_window
        entries = [w for w in win.winfo_children()[0].winfo_children() if w.winfo_class() == "TEntry"]
        price, currency = entries
        price.delete(0, "end")
        price.insert(0, "abc")
        win.event_generate("<Return>")
        self.assertTrue(win.winfo_exists())  # nonsense isn't taken
        price.delete(0, "end")
        price.insert(0, "R 349,50")
        currency.delete(0, "end")
        currency.insert(0, "R")
        ok = next(w for w in win.winfo_children()[0].winfo_children()[-1].winfo_children()
                  if str(w.cget("text")) == "OK")
        ok.invoke()
        self.assertFalse(win.winfo_exists())
        self.assertEqual(app.price_of(pla), (349.5, True))
        same = [t for t in app.cogs if app.head_preset(t) == pla]
        self.assertTrue(all(str(app.cogs[t].cget("fg")) == self.gui.BRAND_BLUE for t in same))
        self.assertIn("R 349.50/kg, your price", app.cogs[1].tooltip)
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertEqual(saved["filament_prices"], {pla: 349.5})
        self.assertEqual(saved["currency"], "R")
        # and back to the preset's own
        app.price_dialog(1)
        reset = next(w for w in app.price_window.winfo_children()[0].winfo_children()[-1].winfo_children()
                     if str(w.cget("text")) == "Use the preset's price")
        reset.invoke()
        self.assertFalse(app.price_of(pla)[1])

    def test_cost_is_shown_after_the_test_slice(self):
        from plateshift.testslice import SliceResult
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.six_colours()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        app.settings["currency"] = "$"
        app.prices[app.head_preset(1)] = 20.0
        app.tester = type("Fake", (), {"label": "Fake slicer"})()
        app.check.set(True)
        slicing = self.gui.pipeline.testslice
        real = slicing.run
        slicing.run = lambda slicer, out, keep=None, stop=None: SliceResult(True, 1, 600, 50.0,
                                                                          grams_each=[50.0])
        try:
            app.convert_plan()
            self.wait(lambda: not app.busy and app.last_output is not None)
        finally:
            slicing.run = real
        self.assertIn("Filament cost: $1.00", self.log())
        self.assertIn("Toolhead 1: 50.0 g at $20.00/kg = $1.00", self.log())
        # and the results window sums it up
        win = app.results_window
        texts = []

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_class() in ("Label", "TLabel"):
                    texts.append(str(c.cget("text")))
                walk(c)
        walk(win)
        self.assertIn("six - Four.3mf", texts)
        self.assertIn("10 min  ·  50 g  ·  $1.00", texts)

    def test_settings_window_and_load_sheet_after_converting(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.six_colours()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        app.convert_plan()
        self.assertEqual(app.tabs.select(), str(app.log_page))    # converting shows the log
        self.assertEqual(str(app.log.master.master), str(app.log_page))
        self.wait(lambda: not app.busy and app.last_output is not None)
        self.assertIn("Settings: ", self.log())
        sheet = app.last_output.with_name(app.last_output.stem + " - load sheet.txt")
        self.assertTrue(sheet.exists())
        buttons = []

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_class() in ("Button", "TButton"):
                    buttons.append(c)
                walk(c)
        walk(app.results_window)
        settings = next(b for b in buttons if str(b.cget("text")) == "Settings…")
        settings.invoke()
        text = app.changes_text.get("1.0", "end")
        self.assertIn("From the new printer's profiles", text)
        # switched off in Options, no sheet next time
        app.options()
        app.options_vars["sheet"].set(False)
        self.assertFalse(app.settings["load_sheet"])

    def test_camera_in_the_printer_tab_while_the_printer_is_online(self):
        from plateshift import camera, jpeg
        app = self.app
        streams = []

        class FakeStream:
            def __init__(self, host, on_frame, on_end, **kw):
                self.host, self.on_frame, self.on_end, self.running = host, on_frame, on_end, False
                self.scale, self.max_fps = kw.get("scale"), kw.get("max_fps")
                streams.append(self)

            def start(self):
                self.running = True
                self.on_frame(jpeg.ppm(2, 2, bytes([200, 0, 0] * 4)))
                return self

            def stop(self):
                self.running = False

        state = {"up": True}
        saved = (self.gui.camera.kind_for, self.gui.camera.online, self.gui.camera.MjpegStream)
        self.gui.camera.kind_for = lambda t: camera.MJPEG if t.key == FOUR.key else None
        self.gui.camera.online = lambda kind, host: state["up"]
        self.gui.camera.MjpegStream = FakeStream
        self.addCleanup(lambda: setattr(self.gui.camera, "kind_for", saved[0])
                        or setattr(self.gui.camera, "online", saved[1])
                        or setattr(self.gui.camera, "MjpegStream", saved[2]))
        self.assertFalse(app.printer_tab_shown())     # no printer address yet
        app.settings["printer_hosts"] = {FOUR.key: {"host": "192.168.1.50"}}
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        self.assertEqual(streams, [])                 # nothing streams while the tab isn't open
        app.show_tab("printer")
        self.wait(lambda: streams and app.cam_image.width() == 2)
        self.assertEqual(streams[-1].host, "192.168.1.50")
        self.assertEqual(streams[-1].scale, 1)        # full size in its own tab
        self.assertEqual(streams[-1].max_fps, camera.frame_rate())   # as many frames as the decoder keeps up with
        self.assertEqual(app.cam_image.get(0, 0), (200, 0, 0))
        self.assertIn(FOUR.label, str(app.cam_caption.cget("text")))
        # back to converting: the stream stops, the tab stays
        app.show_tab("convert")
        self.wait(lambda: not streams[-1].running)
        self.assertTrue(app.printer_tab_shown())
        app.show_tab("printer")
        self.wait(lambda: streams[-1].running and len(streams) == 2)
        # another printer, no camera: the tab goes, back on Convert, the stream stopped
        app.printer.set(ONE.label)
        self.wait(lambda: not app.printer_tab_shown())
        self.assertFalse(streams[-1].running)
        self.assertEqual(app.tabs.select(), str(app.convert_page))
        # back, but the printer is off: the tab stays, saying so, with nothing streaming
        state["up"] = False
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        for _ in range(20):
            self.root.update()
            time.sleep(0.02)
        self.assertTrue(app.printer_tab_shown())
        self.assertFalse(any(s.running for s in streams))
        # switched off in Options
        state["up"] = True
        app.options()
        app.options_vars["camera"].set(False)
        self.root.update()
        self.assertFalse(app.printer_tab_shown())

    def test_the_printer_tab_says_why_theres_no_answer(self):
        from plateshift import camera
        app = self.app

        class FakeStream:
            def __init__(self, host, on_frame, on_end, scale=2, max_fps=None):
                self.running = False

            def start(self):
                self.running = True
                return self

            def stop(self):
                self.running = False

        state = {"up": False}
        saved = (self.gui.camera.kind_for, self.gui.camera.online, self.gui.camera.MjpegStream)
        self.gui.camera.kind_for = lambda t: camera.MJPEG if t.key == FOUR.key else None
        self.gui.camera.online = lambda kind, host: state["up"]
        self.gui.camera.MjpegStream = FakeStream
        self.addCleanup(lambda: setattr(self.gui.camera, "kind_for", saved[0])
                        or setattr(self.gui.camera, "online", saved[1])
                        or setattr(self.gui.camera, "MjpegStream", saved[2]))
        app.settings["printer_hosts"] = {FOUR.key: {"host": "192.168.1.50"}}
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        app.show_tab("printer")
        self.wait(lambda: app.silent_panel.winfo_ismapped())
        self.assertFalse(app.cam_panel.winfo_ismapped())
        self.assertIn("isn't answering", str(app.silent_title.cget("text")))
        self.assertIn("192.168.1.50", str(app.silent_text.cget("text")))
        self.assertIn("switched off", str(app.silent_causes.cget("text")))
        # switched on: Check again finds it, and the camera takes the panel's place
        state["up"] = True
        app.silent_again.invoke()
        self.wait(lambda: app.cam_panel.winfo_ismapped() and not app.silent_panel.winfo_ismapped())
        # off again, and its address changed: put right from here
        state["up"] = False
        app.camera_show(None)
        app.cam_current = None
        app.camera_tick()
        self.wait(lambda: app.silent_panel.winfo_ismapped())
        app.silent_change.invoke()
        dialog = app.printer_dialog
        self.assertEqual(dialog.vars["host"].get(), "192.168.1.50")
        dialog.vars["host"].set(" 192.168.1.77 ")
        dialog.save()
        self.assertEqual(app.settings["printer_hosts"][FOUR.key]["host"], "192.168.1.77")
        self.assertEqual(self.gui.load_settings()["printer_hosts"][FOUR.key]["host"], "192.168.1.77")
        self.assertIn("192.168.1.77", str(app.silent_text.cget("text")))

    def test_sending_opens_the_printer_tab(self):
        from plateshift import camera
        app = self.app
        saved = (self.gui.camera.kind_for, self.gui.camera.online, self.gui.camera.MjpegStream)
        self.gui.camera.kind_for = lambda t: camera.MJPEG if t.key == FOUR.key else None
        self.gui.camera.online = lambda kind, host: True

        class Quiet:
            running = True

            def __init__(self, *a, **kw):
                pass

            def start(self):
                return self

            def stop(self):
                self.running = False
        self.gui.camera.MjpegStream = Quiet
        self.addCleanup(lambda: setattr(self.gui.camera, "kind_for", saved[0])
                        or setattr(self.gui.camera, "online", saved[1])
                        or setattr(self.gui.camera, "MjpegStream", saved[2]))
        app.settings["printer_hosts"] = {FOUR.key: {"host": "192.168.1.50"}}
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        self.assertEqual(app.tabs.select(), str(app.convert_page))
        app.after_send()
        self.wait(lambda: app.tabs.select() == str(app.printer_page))

    def test_tabs(self):
        app = self.app
        names = [app.tabs.tab(t, "text") for t in app.tabs.tabs()]
        self.assertEqual(names, ["Convert", "Log", "Printer", "Options", "About"])
        self.assertFalse(app.printer_tab_shown())     # only while a printer's camera is reachable
        self.assertEqual(app.tabs.select(), str(app.convert_page))
        # the progress bar and status show whichever tab is open
        self.assertNotIn(str(app.status), [str(w) for w in app.convert_page.winfo_children()])
        self.assertFalse(str(app.status).startswith(str(app.tabs)))

    def test_background_work_answers_on_the_windows_thread(self):
        import threading
        app = self.app
        got, threads = [], []
        app.background(lambda: threads.append(threading.current_thread()) or 42,
                       done=lambda value: got.append((value, threading.current_thread())))
        self.wait(lambda: got)
        self.assertEqual(got[0], (42, threading.main_thread()))
        self.assertIsNot(threads[0], threading.main_thread())
        # a problem comes back too, the exception itself
        failed = []
        app.background(lambda: 1 / 0, failed=failed.append)
        self.wait(lambda: failed)
        self.assertIsInstance(failed[0], ZeroDivisionError)

    def test_an_empty_tab_is_a_place_to_drop_files(self):
        app = self.app
        self.root.update()
        self.assertTrue(app.drop_zone.winfo_ismapped())
        self.assertTrue(str(app.button).startswith(str(app.drop_zone)))
        self.assertEqual(str(app.button.cget("text")), "Choose 3MF files…")
        self.assertEqual(str(app.button.cget("bg")).lower(), "#0b5cad")    # the one primary button
        # a batch skips the colour panel, so its test slice tick is by the drop zone
        self.assertEqual(str(app.batch_checker.cget("variable")), str(app.checker.cget("variable")))
        self.assertEqual(str(app.batch_checker.cget("text")), str(app.checker.cget("text")))
        # a file's colours take its place, and it's back when they're closed
        app.printer.set(FOUR.label)
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.root.update()
        self.assertFalse(app.drop_zone.winfo_ismapped())
        app.close_plan()
        self.root.update()
        self.assertTrue(app.drop_zone.winfo_ismapped())

    def test_dropping_files_is_only_offered_where_it_works(self):
        # drag and drop is windows only: elsewhere the empty tab asks to choose files
        from plateshift import dnd
        self.addCleanup(setattr, dnd, "enable", dnd.enable)
        for works, title in ((True, "Drop 3MF projects here"), (False, "Choose 3MF projects to convert")):
            with self.subTest(drag_and_drop=works):
                self.close_window()
                dnd.enable = lambda *a, works=works, **k: works
                self.open_window()
                self.assertTrue(str(self.app.drop_title).startswith(str(self.app.drop_zone)))
                self.assertEqual(str(self.app.drop_title.cget("text")), title)

    def test_missing_profiles_are_said_when_the_printer_is_picked(self):
        app = self.app
        good = app.library

        def missing(target):
            raise FileNotFoundError("no profiles")
        app.library = missing
        app.printer.set(FOUR.label)
        app.check_profiles()
        self.wait(lambda: app.profile_warning.winfo_manager())
        self.assertIn(FOUR.label, str(app.profile_text.cget("text")))
        self.assertIn("weren't found", str(app.profile_text.cget("text")))
        # found after all (installed meanwhile): Check again clears it
        app.library = good
        app.profile_again()
        self.wait(lambda: not app.profile_warning.winfo_manager())

    def test_a_profiles_folder_of_your_own(self):
        app = self.app
        folder = self.tmp / "profiles"          # made by make_profiles in setUp: Testvendor
        chosen = []
        saved = self.gui.filedialog.askdirectory
        self.gui.filedialog.askdirectory = lambda **k: chosen.append(k) or str(folder)
        self.addCleanup(setattr, self.gui.filedialog, "askdirectory", saved)
        app.libraries["four"] = "stale"
        app.choose_profiles()
        self.assertEqual(self.gui.load_settings()["profile_folders"], [str(folder)])
        self.assertNotIn("four", app.libraries)          # looked up afresh
        self.assertEqual(app.profile_roots()[0], folder)
        located, lib = self.gui.App.library(app, FOUR)   # the real lookup, not the test's
        self.assertEqual(lib.root, folder)
        # the same folder twice is kept once
        app.choose_profiles()
        self.assertEqual(self.gui.load_settings()["profile_folders"], [str(folder)])

    def test_the_colour_panel_ends_with_its_choices_and_convert(self):
        app = self.app
        app.printer.set(FOUR.label)
        self.root.update()
        self.assertFalse(app.actions.winfo_ismapped())
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.root.update()
        self.assertTrue(app.actions.winfo_ismapped())
        for widget in (app.opener, app.checker, app.convert_button, app.cancel_button):
            self.assertTrue(str(widget).startswith(str(app.actions)), widget)
        self.assertEqual(str(app.convert_button.cget("text")), "Convert")
        self.assertEqual(str(app.convert_button.cget("bg")).lower(), "#0b5cad")
        # Then open in is to the left of Convert, on the same row
        self.assertLess(app.opener.winfo_rootx(), app.convert_button.winfo_rootx())
        self.assertAlmostEqual(app.opener.winfo_rooty(), app.convert_button.winfo_rooty(), delta=12)
        app.cancel_button.invoke()
        self.root.update()
        self.assertFalse(app.actions.winfo_ismapped())
        self.assertIsNone(app.plan)

    def test_a_run_can_be_stopped(self):
        import threading

        from plateshift.pipeline import FileResult
        app = self.app
        app.printer.set(FOUR.label)
        started = threading.Event()

        def slow_run(files, job, events=None, stop=None):
            started.set()
            stop.wait(10)
            return [FileResult(Path(f), job.target, stopped=True) for f in files]
        saved = self.gui.pipeline.run
        self.gui.pipeline.run = slow_run
        self.addCleanup(setattr, self.gui.pipeline, "run", saved)
        files = [write_project(self.tmp / f"{n}.3mf", bambu_settings(), [[(128, 128)]]) for n in "ab"]
        self.root.update()
        self.assertFalse(app.stop_button.winfo_ismapped())
        app.run(files)
        self.wait(started.is_set)
        self.root.update()
        self.assertTrue(app.stop_button.winfo_ismapped())
        self.assertEqual(str(app.stop_button.cget("text")), "Stop")
        app.stop_button.invoke()
        self.assertTrue(app.stop.is_set())
        self.assertEqual(str(app.stop_button.cget("state")), "disabled")
        self.assertEqual(str(app.stop_button.cget("text")), "Stopping…")
        self.wait(lambda: not app.busy)
        self.root.update()
        self.assertFalse(app.stop_button.winfo_ismapped())
        self.assertIn("Stopped", str(app.status.cget("text")))
        self.assertIn("2 not started", str(app.status.cget("text")))
        # a file's own colours are read with no Stop: that takes a moment, not a batch
        app.handle_files([self.six_colours()])
        self.root.update()
        self.assertFalse(app.stop_button.winfo_ismapped())
        self.wait(self.panel_ready)

    def test_convert_again_after_a_run(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.check.set(False)
        good = write_project(self.tmp / "good.3mf", bambu_settings(), [[(128, 128)]])
        bad = self.tmp / "bad.3mf"
        bad.write_bytes(b"not a zip")
        self.root.update()
        self.assertFalse(app.last_card.winfo_ismapped())        # nothing run yet
        app.run([good, bad])
        self.wait(lambda: not app.busy and getattr(app, "results", None))
        app.show_tab("convert")
        self.root.update()
        self.assertTrue(app.last_card.winfo_ismapped())
        # above the drop zone: the first thing seen after a run
        self.assertLess(app.last_card.winfo_y(), app.drop_zone.winfo_y())
        text = str(app.last_text.cget("text"))
        self.assertIn(f"Last run: 2 files for the {FOUR.label}", text)
        self.assertIn("1 converted", text)
        self.assertIn("1 failed", text)
        self.assertEqual(str(app.failed_button.cget("text")), "Only the failed one")
        ran = []
        app.run = lambda files, **k: ran.append(list(files))
        app.again_button.invoke()
        app.failed_button.invoke()
        self.assertEqual(ran, [[good, bad], [bad]])
        # another printer: said, and Convert again makes them for it
        app.printer.set(ONE.label)
        self.root.update()
        self.assertIn(f"for the {ONE.label}", str(app.last_why.cget("text")))
        self.assertIn("printer changed", str(app.last_why.cget("text")))
        # the card makes way for a file's colour panel
        del app.run
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.root.update()
        self.assertFalse(app.last_card.winfo_ismapped())

    def test_convert_again_for_one_file_shows_its_colours_again(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.check.set(False)
        good = write_project(self.tmp / "good.3mf", bambu_settings(), [[(128, 128)]])
        app.run([good])
        self.wait(lambda: not app.busy and getattr(app, "results", None))
        app.show_tab("convert")
        self.root.update()
        self.assertFalse(app.failed_button.winfo_ismapped())     # nothing failed
        shown = []
        app.prepare = shown.append
        app.again_button.invoke()
        self.assertEqual(shown, [good])     # its colours and toolheads, for the printer chosen now

    def test_popups_open_on_the_windows_own_screen(self):
        # a second screen to the left has negative x: a popup must stay on it, not jump
        # to the main screen's left edge
        left = (-2560, 0, 0, 1440)
        self.addCleanup(swap_gui("monitor_box", lambda root: left))
        self.root.geometry("800x600")
        self.root.update()
        width = self.root.winfo_width()
        win = tk.Toplevel(self.root)
        # where it's asked to go, as a desktop with one screen (macos on ci) moves
        # windows placed off it back on
        asked = []
        win.geometry = asked.append
        self.root.winfo_x = lambda: -1800
        self.app.centre(win, (400, 300))
        x = int(asked[-1].split("+")[1])
        self.assertEqual(x, -1800 + (width - 400) // 2)
        # and one that would hang off that screen's edge is pulled back onto it
        self.root.winfo_x = lambda: -500
        self.app.centre(win, (900, 300))
        self.assertLessEqual(int(asked[-1].split("+")[1]) + 900, left[2])
        win.destroy()

    def test_the_window_stays_within_its_own_screen(self):
        # on a screen shorter than the main one, growing for tall contents stops at its edge
        box = (-2560, 0, 0, 1000)
        self.addCleanup(swap_gui("monitor_box", lambda root: box))
        self.root.geometry("900x700+-1800+200")
        self.root.update_idletasks()
        tall = tk.Frame(self.root, height=1500, width=10)
        tall.pack()
        self.app.fit_window()
        self.assertLessEqual(self.root.minsize()[1], max(box[3] - 80, self.app.min_floor[1]))
        self.root.update_idletasks()
        top = self.root.winfo_y()
        self.assertLessEqual(top + self.root.winfo_height(), box[3])
        tall.destroy()

    def test_the_screen_a_window_is_on(self):
        from plateshift.ui import common
        box = common.monitor_box(self.root)
        self.assertEqual(len(box), 4)
        left, top, right, bottom = box
        self.assertLess(left, right)
        self.assertLess(top, bottom)
        # the window's middle is on it
        self.root.update()
        mid_x = self.root.winfo_x() + self.root.winfo_width() // 2
        self.assertTrue(left <= mid_x <= right, (box, mid_x))

    def test_threads_start_only_in_background(self):
        # one way to work off the window's thread, so every answer comes back the same way
        import ast

        from plateshift import gui
        folder = Path(gui.__file__).parent
        outside = []
        for path in [folder / "gui.py", *sorted((folder / "ui").glob("*.py"))]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            background = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "background"]
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == "Thread" \
                        and not any(b.lineno <= node.lineno <= b.end_lineno for b in background):
                    outside.append(f"{path.name}:{node.lineno}")
        self.assertEqual(outside, [], f"threads started outside App.background: {outside}")

    def test_the_window_is_split_by_what_it_does(self):
        # plateshift.gui is the way in; the window itself is the plateshift.ui package
        from plateshift import gui
        from plateshift.ui import app, colours, common, options, printer
        self.assertIs(gui.App, app.App)
        self.assertIs(gui.main, app.main)
        self.assertIs(gui.load_settings, common.load_settings)
        for mixin in (colours.Colours, options.Options, printer.Printer):
            self.assertTrue(issubclass(app.App, mixin))
        self.assertLess(len(Path(gui.__file__).read_text(encoding="utf-8").splitlines()), 60)
        for module in (app, colours, common, options, printer):
            self.assertLess(len(Path(module.__file__).read_text(encoding="utf-8").splitlines()), 1200,
                            module.__name__)

    def test_a_new_file_shows_on_the_convert_tab(self):
        # converting opens the log; a file dropped, opened with PlateShift or just downloaded
        # after that must bring its colour panel into view, not build it behind the log
        app = self.app
        app.show_tab("log")
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.assertEqual(app.tabs.select(), str(app.convert_page))

    def test_files_handed_over_by_a_second_start(self):
        # open with on a 3MF while plateshift is open: the open window takes it and comes forward
        from plateshift import instance
        app = self.app
        mine = instance.Instance(self.tmp / "one")
        self.assertTrue(mine.claim())
        self.addCleanup(mine.release)
        came = []
        app.bring_forward = lambda: came.append(1)
        app.watch_instance(mine)
        src = self.six_colours()
        instance.Instance(self.tmp / "one").hand_over([src])
        self.wait(lambda: getattr(app, "plan_source", None) == src and self.panel_ready())
        self.assertEqual(came, [1])
        # while it's busy the next waits its turn, rather than being lost
        other = write_project(self.tmp / "other.3mf", bambu_settings(), [[(128, 128)]])
        app.busy = True
        instance.Instance(self.tmp / "one").hand_over([other])
        self.wait(lambda: len(came) == 2)
        self.assertEqual(app.plan_source, src)
        app.busy = False
        self.wait(lambda: app.plan_source == other and self.panel_ready())

    def test_a_file_that_cant_be_read_says_where_to_look(self):
        app = self.app
        bad = self.tmp / "broken.3mf"
        bad.write_bytes(b"not a zip at all")
        app.handle_files([bad])
        self.wait(lambda: not app.busy)
        status = str(app.status.cget("text"))
        self.assertIn("broken.3mf can't be converted", status)
        self.assertIn("see above", status)
        # the reason is in the log, which is its own tab: shown, with the status bar below it
        self.assertEqual(app.tabs.select(), str(app.log_page))
        self.assertIn("broken.3mf", self.log())

    def test_sending_slices_again_when_the_project_changed_since_its_test_slice(self):
        # converted and test sliced, then changed in the slicer and saved: the g-code kept from
        # the test slice is the old version, so the project is sliced again before it's sent
        from plateshift import sendprint, testslice
        from plateshift.testslice import SliceResult
        app = self.app
        app.printer.set(FOUR.label)
        sliced, sent = [], []

        def test_slice(slicer, out, keep=None, stop=None):
            sliced.append(Path(out))
            g = Path(keep) / "plate_1.gcode"
            g.write_text("G28\n; filament_colour = #FF0000\n; filament_type = PLA\n")
            return SliceResult(True, 1, 600, 50.0, gcode=[g], grams_each=[50.0])
        slicing = self.gui.pipeline.testslice
        saved = (slicing.run, self.gui.sendprint.send)
        self.addCleanup(swap_gui("test_slice", test_slice))
        slicing.run = test_slice
        self.gui.sendprint.send = lambda conn, path, start, colours, materials: (
            sent.append(path.name) or sendprint.Sent(conn.host, path.name, start))

        def restore():
            slicing.run, self.gui.sendprint.send = saved
        self.addCleanup(restore)
        app.tester = type("Fake", (), {"label": "Fake slicer"})()
        app.slicer_for_testing = lambda target: app.tester
        app.check.set(True)
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        out = app.last_output
        self.assertEqual(sliced, [out])
        self.assertEqual(app.results[0].sliced, testslice.stamp(out))   # what was sliced, when

        k1 = Target("k1", "Creality Test", "Creality", MACHINE, "0.20mm Standard @T", 1, "K1")
        app.settings["printer_hosts"] = {"k1": {"host": "192.168.1.50"}}
        item = dataclasses.replace(app.results[0], target=k1)

        def send():
            app.send_dialog(item)
            status = app.send_vars["status"]
            app.send_vars["send"]()
            self.wait(lambda: any(w in str(status.cget("text")) for w in ("Sent", "✗")))
            self.assertIn("Sent", str(status.cget("text")))
        send()
        self.assertEqual(len(sliced), 1)    # unchanged: the test slice's g-code goes
        with open(out, "ab") as fh:         # saved again in the slicer
            fh.write(b"\0")
        send()
        self.assertEqual(sliced, [out, out])
        send()
        self.assertEqual(len(sliced), 2)    # and that slice is the one sent from then on

    def test_minimum_window_size_fits_what_is_shown(self):
        size = self.gui.App.min_size
        # (what the window's contents ask for, the screen) -> the smallest the window may go
        self.assertEqual(size(1000, 700, 1920, 1080), (1000, 700))
        self.assertEqual(size(500, 300, 1920, 1080), (800, 600))     # never below 800 x 600
        self.assertEqual(size(2400, 1300, 1920, 1080), (1880, 1000))  # never bigger than the screen
        # on a screen scaled to 150% the floor is in its own, smaller pixels
        self.assertEqual(size(500, 300, 2880, 1620, (1200, 900)), (1200, 900))

    def test_sizes_follow_the_screens_scale(self):
        # on a 150% screen windows draws plateshift at the real dpi instead of stretching it,
        # so what's sized in pixels grows with the text
        gui = self.gui
        self.addCleanup(swap_gui("screen_scale", lambda root: 1.5))
        self.app.clear_scratch()
        self.root.destroy()
        self.root = tk.Tk()
        self.root.bell = lambda: None
        app = self.app = gui.App(self.root, [])
        app.library = lambda target: (target, self.lib)
        self.assertEqual(app.scale, 1.5)
        self.assertEqual(app.px(440), 660)
        self.assertEqual(app.min_floor, (1200, 900))
        self.assertEqual(int(app.screen.canvas.cget("width")), 480)    # the printer's screen
        logo = next(w for w in app.root.winfo_children()[0].winfo_children() if w.winfo_class() == "Label")
        self.assertEqual(str(logo.cget("image")), str(app.icons[48]))  # the 48 px logo, not the 32
        # a camera frame is shown pixel for pixel up to 200%, then doubled
        self.assertEqual([gui.camera_zoom(s) for s in (1.0, 1.25, 1.5, 2.0, 2.5)], [1, 1, 1, 2, 2])
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.assertEqual(app.tabs.select(), str(app.convert_page))
        app = self.app
        app.fit_window()
        self.root.update_idletasks()
        w, h = self.root.minsize()
        self.assertGreaterEqual(h, min(self.root.winfo_reqheight(), self.root.winfo_screenheight() - 80))
        self.assertGreaterEqual(w, min(self.root.winfo_reqwidth(), self.root.winfo_screenwidth() - 40))

    def test_printer_screen_below_the_camera(self):
        from test_screen import PRINTING, THUMB

        from plateshift import camera, jpeg
        app = self.app
        thumbs = []

        class FakeStream:
            def __init__(self, host, on_frame, on_end, **kw):
                self.on_frame, self.running = on_frame, False

            def start(self):
                self.running = True
                self.on_frame(jpeg.ppm(2, 2, bytes([200, 0, 0] * 4)))
                return self

            def stop(self):
                self.running = False

        asked, reply = [], {"detail": PRINTING}

        def detail(conn):
            asked.append((conn.kind, conn.host, conn.serial, conn.check_code))
            if isinstance(reply["detail"], Exception):
                raise reply["detail"]
            return reply["detail"]
        g = self.gui
        saved = (g.camera.kind_for, g.camera.online, g.camera.MjpegStream, g.sendprint.kind_for,
                 g.sendprint.flashforge_detail, g.sendprint.flash_studio_printers, g.sendprint.flashforge_thumbnail)
        g.sendprint.flashforge_thumbnail = lambda url: thumbs.append(url) or THUMB
        g.camera.kind_for = lambda t: camera.MJPEG if t.key == FOUR.key else None
        g.camera.online = lambda kind, host: True
        g.camera.MjpegStream = FakeStream
        g.sendprint.kind_for = lambda vendor, key="": "flashforge" if key == FOUR.key else None
        g.sendprint.flashforge_detail = detail
        g.sendprint.flash_studio_printers = lambda: []

        def restore():
            (g.camera.kind_for, g.camera.online, g.camera.MjpegStream, g.sendprint.kind_for,
             g.sendprint.flashforge_detail, g.sendprint.flash_studio_printers, g.sendprint.flashforge_thumbnail) = saved
        self.addCleanup(restore)

        def texts():
            c = app.screen.canvas
            return [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"]
        # no serial number and check code yet: the camera shows, the screen doesn't
        app.settings["printer_hosts"] = {FOUR.key: {"host": "192.168.1.50"}}
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        app.show_tab("printer")
        self.wait(lambda: app.cam_stream is not None)
        self.assertFalse(bool(app.screen.frame.winfo_manager()))
        # with them, the printer's screen appears below the camera and keeps up
        app.settings["printer_hosts"] = {FOUR.key: {"host": "192.168.1.50", "serial": "SN1", "check_code": "c0de"}}
        app.printer.set(ONE.label)
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        app.show_tab("printer")
        self.wait(lambda: bool(app.screen.frame.winfo_manager()) and "Printing" in texts())
        self.assertEqual(asked[-1], ("flashforge", "192.168.1.50", "SN1", "c0de"))
        self.assertIn("42%", texts())
        self.assertEqual(str(app.screen.frame.master), str(app.printer_page))
        # the job's picture, fetched once per job
        self.wait(lambda: app.screen.thumb is not None)
        app.screen_poll()
        self.wait(lambda: len(asked) >= 3)
        self.assertEqual(thumbs, ["http://192.168.1.9:8898/getThum"])
        reply["detail"] = g.sendprint.SendError("no reply")
        app.screen_poll()
        self.wait(lambda: any("no reply" in t for t in texts()))
        # back to converting: the camera stops, but the printer is still asked now and then,
        # so a finished print or an error can still be told
        app.show_tab("convert")
        self.wait(lambda: app.cam_stream is None)
        self.assertIsNotNone(app.screen_conn)
        self.assertIsNotNone(app.screen_after)
        # another printer: gone, and no more asking
        app.show_tab("printer")
        app.printer.set(ONE.label)
        self.wait(lambda: not app.printer_tab_shown())
        self.assertIsNone(app.screen_after)
        count = len(asked)
        app.screen_poll()
        for _ in range(10):
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(len(asked), count)

    def test_tells_you_when_a_print_ends(self):
        from test_screen import IDLE, PRINTING

        from plateshift import screen as screen_module
        app = self.app
        told = []
        saved = self.gui.notify.show
        self.gui.notify.show = lambda title, text: told.append((title, text))
        self.addCleanup(setattr, self.gui.notify, "show", saved)
        conn = app.screen_conn = object()
        app.screen_model = "Creator 5 Pro"

        def status(**changes):
            app.screen_shown(screen_module.Status.from_detail(dict(PRINTING, **changes)), conn)
        status()                                   # printing: nothing to tell
        status(status="completed")
        self.assertEqual(len(told), 1)
        self.assertIn("finished", told[0][0].lower())
        self.assertIn("C5P_logo-06_PLA", told[0][1])
        status(status="completed")                 # still finished: told once
        self.assertEqual(len(told), 1)
        status(status="pausing", errorCode="E0162")
        self.assertEqual(len(told), 2)
        self.assertIn("E0162", told[1][0] + told[1][1])
        self.assertIn("Filament runout", told[1][1])
        status(status="printing")
        status(status="cancel")
        self.assertIn("cancelled", told[2][0].lower())
        # the first look at a printer that's already finished isn't news
        told.clear()
        conn = app.screen_conn = object()
        app.screen_shown(screen_module.Status.from_detail(dict(IDLE, status="completed")), conn)
        self.assertEqual(told, [])
        # switched off in Options
        app.settings["notify_prints"] = False
        status(status="printing")
        status(status="completed")
        self.assertEqual(told, [])

    def test_window_grows_to_fit_the_camera_and_screen(self):
        grow = self.gui.App.grown
        # (window height, top, room beside the log, what the panel needs, screen height) -> (height, top)
        self.assertEqual(grow(800, 40, 430, 300, 1400), (800, 40))      # fits: left alone
        self.assertEqual(grow(800, 40, 430, 600, 1400), (970, 40))      # 170 more
        # not past the bottom of the screen: moved up first
        self.assertEqual(grow(800, 300, 430, 600, 1200), (970, 150))
        # never taller than the screen leaves room for (its taskbar and the title bar)
        self.assertEqual(grow(800, 40, 430, 1400, 1080), (1000, 0))
        # a window already taller than needed isn't shrunk
        self.assertEqual(grow(1000, 40, 700, 600, 1400), (1000, 40))

    def test_window_on_a_screen_left_of_the_main_one(self):
        # there the window's x is negative: Tk writes its place as +-1500+100
        root = self.root
        place = re.compile(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)")
        root.geometry("820x300+-1500+100")
        root.update_idletasks()
        # with no screen there, macOS puts it back on one: the window stays wherever it went
        x = int(place.fullmatch(root.geometry()).group(3))
        self.app.fit_window()   # grows it to fit, where it is
        root.update_idletasks()
        match = place.fullmatch(root.geometry())
        self.assertIsNotNone(match, root.geometry())
        self.assertGreater(int(match.group(2)), 300)
        self.assertEqual(int(match.group(3)), x)

    def test_a_failing_call_from_a_worker_doesnt_stop_the_rest(self):
        # camera frames and the printer's screen all come through this queue
        app, ran, reported = self.app, [], []
        self.root.report_callback_exception = lambda *exc: reported.append(exc[1])
        app.later(lambda: 1 / 0)
        app.later(lambda: ran.append(1))
        app.drain()
        app.later(lambda: ran.append(2))
        self.wait(lambda: ran == [1, 2])
        self.assertEqual(len(reported), 1)
        self.assertIsInstance(reported[0], ZeroDivisionError)

    def test_window_grows_when_the_printer_screen_appears(self):
        app = self.app
        calls = []
        app.fit_window = lambda: calls.append(1)
        from test_screen import PRINTING

        from plateshift import screen
        app.screen_conn = object()
        app.screen_shown(screen.Status.from_detail(PRINTING), app.screen_conn)
        self.assertEqual(len(calls), 1)
        app.screen_shown(screen.Status.from_detail(PRINTING), object())   # an old reply: ignored
        self.assertEqual(len(calls), 1)

    def test_clearing_the_printer_asks_first(self):
        app = self.app
        g = self.gui
        cleared, answers, asked = [], [], []
        saved = (g.sendprint.flashforge_clear, g.messagebox.askyesno, app.screen_poll)
        g.sendprint.flashforge_clear = lambda conn: cleared.append(conn.serial)
        g.messagebox.askyesno = lambda *a, **kw: asked.append(a) or answers.pop(0)
        app.screen_poll = lambda: cleared.append("poll")

        def restore():
            g.sendprint.flashforge_clear, g.messagebox.askyesno, app.screen_poll = saved
        self.addCleanup(restore)
        app.screen_conn = g.sendprint.Connection("flashforge", "192.168.1.50", "SN1", "c0de")
        app.screen_model = "Four heads"
        answers.append(False)        # not sure the bed is clear: nothing sent
        app.screen_clear()
        self.assertEqual(cleared, [])
        self.assertIn("bed", " ".join(map(str, asked[0])).lower())
        answers.append(True)
        app.screen_clear()
        self.wait(lambda: cleared == ["SN1", "poll"])   # then the screen is asked again at once
        # a refusal shows on the screen
        g.sendprint.flashforge_clear = lambda conn: (_ for _ in ()).throw(g.sendprint.SendError("Not allowed"))
        shown = []
        real_offline = app.screen.offline
        app.screen.offline = lambda text, model="": shown.append(text)
        self.addCleanup(setattr, app.screen, "offline", real_offline)
        answers.append(True)
        app.screen_clear()
        self.wait(lambda: shown)
        self.assertIn("Not allowed", shown[0])

    def test_printer_controls_ask_first_except_the_light(self):
        app = self.app
        g = self.gui
        done, answers, asked = [], [], []
        saved = (g.sendprint.flashforge_job, g.sendprint.flashforge_light, g.messagebox.askyesno, app.screen_poll)
        g.sendprint.flashforge_job = lambda conn, action: done.append(action)
        g.sendprint.flashforge_light = lambda conn, on: done.append(f"light {on}")
        g.messagebox.askyesno = lambda *a, **kw: asked.append(a) or answers.pop(0)
        app.screen_poll = lambda: done.append("poll")

        def restore():
            (g.sendprint.flashforge_job, g.sendprint.flashforge_light, g.messagebox.askyesno,
             app.screen_poll) = saved
        self.addCleanup(restore)
        app.screen_conn = g.sendprint.Connection("flashforge", "192.168.1.50", "SN1", "c0de")
        app.screen_model = "Four heads"
        app.screen_action("light_off")                 # no question for the light
        self.wait(lambda: done == ["light False", "poll"])
        self.assertEqual(asked, [])
        for action, answer in (("pause", False), ("cancel", False)):
            answers.append(answer)
            app.screen_action(action)
        self.assertEqual(done, ["light False", "poll"])   # said no: nothing sent
        self.assertIn("cancel", " ".join(map(str, asked[-1])).lower())
        answers.append(True)
        app.screen_action("cancel")
        self.wait(lambda: done[-2:] == ["cancel", "poll"])
        answers.append(True)
        app.screen_action("resume")
        self.wait(lambda: done[-2:] == ["resume", "poll"])
        self.assertEqual(len(asked), 4)

    def test_k1_screen_and_controls(self):
        from test_screen import K1_PRINTING
        app = self.app
        g = self.gui
        sent, answers = [], []
        saved = (g.sendprint.creality_status, g.sendprint.creality_set, g.sendprint.flashforge_thumbnail,
                 g.messagebox.askyesno, g.sendprint.kind_for)
        g.sendprint.creality_status = lambda conn: K1_PRINTING
        g.sendprint.creality_set = lambda conn, **params: sent.append(params)
        g.sendprint.flashforge_thumbnail = lambda url: None
        g.messagebox.askyesno = lambda *a, **kw: answers.pop(0)
        g.sendprint.kind_for = lambda vendor, key="": "creality" if key == FOUR.key else None

        def restore():
            (g.sendprint.creality_status, g.sendprint.creality_set, g.sendprint.flashforge_thumbnail,
             g.messagebox.askyesno, g.sendprint.kind_for) = saved
        self.addCleanup(restore)

        def texts():
            c = app.screen.canvas
            return " ".join(c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text")
        # a Creality printer needs only its address
        app.screen_start(FOUR, "192.168.1.8")
        self.assertEqual((app.screen_conn.kind, app.screen_conn.host), ("creality", "192.168.1.8"))
        self.wait(lambda: "37%" in texts())
        app.screen_action("light_off")
        self.wait(lambda: sent == [{"lightSw": 0}])
        for action, params in (("pause", {"pause": 1}), ("resume", {"pause": 0}), ("cancel", {"stop": 1})):
            answers.append(True)
            app.screen_action(action)
            self.wait(lambda p=params: sent[-1] == p)

    def test_camera_address_in_options(self):
        from plateshift import camera
        app = self.app
        saved = (self.gui.camera.kind_for, self.gui.camera.online, self.gui.camera.app_browser)
        self.gui.camera.kind_for = lambda t: camera.WEBRTC if t.key == FOUR.key else None
        self.gui.camera.online = lambda kind, host: True
        self.gui.camera.app_browser = lambda: None   # no browser to dock: the button instead
        self.addCleanup(lambda: setattr(self.gui.camera, "kind_for", saved[0])
                        or setattr(self.gui.camera, "online", saved[1])
                        or setattr(self.gui.camera, "app_browser", saved[2]))
        app.settings["printer_hosts"] = {FOUR.key: {"host": "10.0.0.1", "serial": "SN1", "check_code": "c"}}
        app.printer.set(FOUR.label)
        app.options()
        app.printer_rows[FOUR.key]["edit"].invoke()     # the address is in the printer's Edit…
        dialog = app.printer_dialog
        self.assertEqual(dialog.vars["host"].get(), "10.0.0.1")
        dialog.vars["host"].set("not an address!")
        dialog.save()
        self.assertTrue(dialog.winfo_exists())          # said what's wrong, stays open
        self.assertIn("address", str(dialog.problem.cget("text")).lower())
        self.assertEqual(app.settings["printer_hosts"][FOUR.key]["host"], "10.0.0.1")   # not saved
        dialog.vars["host"].set("192.168.1.77")
        dialog.save()
        stored = json.loads((self.tmp / "settings.json").read_text())["printer_hosts"][FOUR.key]
        self.assertEqual(stored, {"host": "192.168.1.77", "serial": "SN1", "check_code": "c"})
        self.wait(app.printer_tab_shown)
        app.show_tab("printer")
        self.wait(lambda: bool(app.cam_button.winfo_manager()))   # a K1-style camera: Watch in browser

    def test_one_printers_section_in_options(self):
        from plateshift import camera
        app = self.app
        saved = self.gui.camera.kind_for
        self.gui.camera.kind_for = lambda t: camera.MJPEG if t.key == FOUR.key else None
        self.addCleanup(setattr, self.gui.camera, "kind_for", saved)
        app.settings["printer_hosts"] = {FOUR.key: {"host": "10.0.0.9"}}
        app.printer.set(ONE.label)
        app.options()
        rows = app.printer_rows
        # the printer chosen, and each with an address saved
        self.assertEqual(set(rows), {ONE.key, FOUR.key})
        self.assertIn("10.0.0.9", str(rows[FOUR.key]["network"].cget("text")))
        self.assertIn("sending not offered", str(rows[ONE.key]["network"].cget("text")))
        self.wait(lambda: "found" in str(rows[FOUR.key]["profiles"].cget("text")))
        self.assertTrue(str(rows[FOUR.key]["profiles"].cget("text")).startswith("✓"))
        # a camera switch per printer that has one
        self.assertIn("camera", rows[FOUR.key])
        self.assertNotIn("camera", rows[ONE.key])
        app.printer.set(FOUR.label)
        app.options()
        rows = app.printer_rows
        self.assertIsNotNone(app.camera_wanted())
        rows[FOUR.key]["camera"].set(False)
        self.assertIn(FOUR.key, self.gui.load_settings()["camera_hidden"])
        self.assertIsNone(app.camera_wanted())
        rows[FOUR.key]["camera"].set(True)
        self.assertNotIn(FOUR.key, self.gui.load_settings()["camera_hidden"])
        # no separate camera section any more
        texts = []

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_class() in ("Label", "TLabel"):
                    texts.append(str(c.cget("text")))
                walk(c)
        walk(app.options_page)
        self.assertNotIn("Printer camera", texts)
        self.assertIn("Printers", texts)
        self.assertLess(texts.index("Printers"), texts.index("Open 3MF files with PlateShift"))   # first
        # a missing printer's profiles are said there too
        good = app.library

        def missing(target):
            if target.key == ONE.key:
                raise FileNotFoundError("none")
            return good(target)
        app.library = missing
        app.libraries.clear()
        app.printer.set(ONE.label)
        app.options()
        self.wait(lambda: "not found" in str(app.printer_rows[ONE.key]["profiles"].cget("text")))

    def test_a_k1_camera_window_is_docked_in_the_panel(self):
        from plateshift import camera
        app = self.app
        started, closed, docked = [], [], []

        class FakeApp:
            def __init__(self, browser, page, x, y, w, h, docking=False):
                self.page, self.docking, self.running = page, docking, False
                started.append(self)

            def start(self):
                self.running = True
                return self

            def close(self):
                self.running = False
                closed.append(self)

        saved = (self.gui.camera.kind_for, self.gui.camera.online, self.gui.camera.app_browser,
                 self.gui.camera.AppWindow, self.gui.dock.AVAILABLE, self.gui.dock.wait_for_window,
                 self.gui.dock.embed, self.gui.camera.write_page)
        self.gui.camera.kind_for = lambda t: camera.WEBRTC if t.key == FOUR.key else None
        self.gui.camera.online = lambda kind, host: True
        self.gui.camera.app_browser = lambda: "edge.exe"
        self.gui.camera.AppWindow = FakeApp
        self.gui.camera.write_page = lambda t, host, compact=False: self.tmp / "cam.html"
        self.gui.dock.AVAILABLE = True
        self.gui.dock.wait_for_window = lambda title, timeout, stopped: 1234
        self.gui.dock.embed = lambda hwnd, parent: docked.append((hwnd, parent)) or True

        def restore():
            (self.gui.camera.kind_for, self.gui.camera.online, self.gui.camera.app_browser,
             self.gui.camera.AppWindow, self.gui.dock.AVAILABLE, self.gui.dock.wait_for_window,
             self.gui.dock.embed, self.gui.camera.write_page) = saved
        self.addCleanup(restore)
        app.settings["printer_hosts"] = {FOUR.key: {"host": "192.168.1.60"}}
        app.printer.set(FOUR.label)
        self.wait(app.printer_tab_shown)
        app.show_tab("printer")
        self.wait(lambda: docked)
        self.assertEqual(docked, [(1234, app.cam_host.winfo_id())])
        self.assertTrue(started[-1].docking)
        self.assertTrue(app.cam_host.winfo_manager())
        self.assertFalse(app.cam_view.winfo_manager())
        # back to converting: the camera window closes
        app.show_tab("convert")
        self.wait(lambda: closed)
        # another printer: the tab goes
        app.show_tab("printer")
        app.printer.set(ONE.label)
        self.wait(lambda: not app.printer_tab_shown())

    def test_send_to_printer(self):
        from plateshift import sendprint
        app = self.app
        gcode = self.tmp / "plate_1.gcode"
        gcode.write_text("G28\n; filament_colour = #FF0000\n; filament_type = PLA\n")
        target = Target("k1", "Creality Test", "Creality", MACHINE, "0.20mm Standard @T", 1, "K1")
        calls, uploaded = [], []
        real = self.gui.sendprint.send
        self.gui.sendprint.send = lambda conn, path, start, colours, materials: (
            uploaded.append(path) or calls.append((conn, path.name, start, colours, materials))
            or sendprint.Sent(conn.host, path.name, start))
        self.addCleanup(setattr, self.gui.sendprint, "send", real)
        switched = []
        app.after_send = lambda: switched.append(1)
        app.send_dialog(made(self.tmp / "Robot - K1.3mf", target, gcode=[gcode]))
        v = app.send_vars
        self.assertFalse(v["start"].get())       # never starts unless asked
        v["send"]()                              # no address yet
        self.assertIn("address", str(v["status"].cget("text")))
        v["host"].set("192.168.1.50")
        v["send"]()
        self.wait(lambda: calls and "Sent" in str(v["status"].cget("text")))
        self.wait(lambda: switched)               # then the printer tab, to watch it
        conn, name, start, colours, materials = calls[0]
        self.assertEqual((conn.kind, conn.host, name, start), ("creality", "192.168.1.50", "Robot - K1.gcode", False))
        self.assertEqual((colours, materials), (["#FF0000"], ["PLA"]))
        # the copy made for sending goes once it's sent; the g-code it came from stays
        self.assertFalse(uploaded[0].exists())
        self.assertFalse(uploaded[0].parent.exists())
        self.assertTrue(gcode.exists())
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertEqual(saved["printer_hosts"]["k1"], {"host": "192.168.1.50"})
        # and the address is offered next time
        app.send_dialog(made(self.tmp / "Robot - K1.3mf", target, gcode=[gcode]))
        self.assertEqual(app.send_vars["host"].get(), "192.168.1.50")
        # the camera opens in the browser for a K1
        opened = []
        real_open = self.gui.camera.open_viewer
        self.gui.camera.open_viewer = lambda t, host: opened.append((t.key, host))
        self.addCleanup(setattr, self.gui.camera, "open_viewer", real_open)
        app.send_vars["watch"]()
        self.assertEqual(opened, [("k1", "192.168.1.50")])
        self.assertIn("browser", str(app.send_vars["status"].cget("text")))

    def test_scratch_files_go_when_plateshift_closes(self):
        # the g-code kept from test slices, for sending, lives in one folder for this run
        app = self.app
        session = app.session
        self.assertTrue(session.is_dir())
        self.assertEqual(session.parent, Path(tempfile.gettempdir()))
        kept = app.scratch("gcode")
        self.assertEqual(kept.parent, session)
        (kept / "plate_1.gcode").write_text("G28\n")
        app.clear_scratch()
        self.assertFalse(session.exists())

    def test_sending_slices_again_when_the_kept_g_code_is_gone(self):
        from plateshift import sendprint
        from plateshift.testslice import SliceResult
        app = self.app
        target = Target("k1", "Creality Test", "Creality", MACHINE, "0.20mm Standard @T", 1, "K1")
        sliced = []

        def test_slice(slicer, out, keep=None):
            sliced.append(out)
            g = Path(keep) / "plate_1.gcode"
            g.write_text("G28\n; filament_colour = #FF0000\n; filament_type = PLA\n")
            return SliceResult(True, 1, 600, 50.0, gcode=[g])
        saved = (app.slicer_for_testing, self.gui.sendprint.send)
        self.addCleanup(swap_gui("test_slice", test_slice))
        app.slicer_for_testing = lambda t: type("S", (), {"label": "OrcaSlicer"})()
        self.gui.sendprint.send = lambda conn, path, start, colours, materials: sendprint.Sent(conn.host, path.name, start)

        def restore():
            app.slicer_for_testing, self.gui.sendprint.send = saved
        self.addCleanup(restore)
        app.settings["printer_hosts"] = {"k1": {"host": "192.168.1.50"}}
        item = made(self.tmp / "Robot - K1.3mf", target, gcode=[self.tmp / "gone" / "plate_1.gcode"])
        app.send_dialog(item)
        v = app.send_vars
        v["send"]()
        self.wait(lambda: any(w in str(v["status"].cget("text")) for w in ("Sent", "✗")))
        self.assertIn("Sent", str(v["status"].cget("text")))
        self.assertEqual(sliced, [self.tmp / "Robot - K1.3mf"])

    def test_send_one_of_several_files_or_all_of_them(self):
        app = self.app
        from plateshift import sendprint
        target = Target("k1", "Creality Test", "Creality", MACHINE, "0.20mm Standard @T", 1, "K1")
        items = []
        for n in (1, 2, 3):
            g = self.tmp / f"p{n}.gcode"
            g.write_text("G28\n; filament_colour = #FF0000\n; filament_type = PLA\n")
            items.append(made(self.tmp / f"Robot - plate {n} - K1.3mf", target, gcode=[g]))
        app.settings["printer_hosts"] = {"k1": {"host": "192.168.1.50"}}
        calls = []
        real = self.gui.sendprint.send
        self.gui.sendprint.send = lambda conn, path, start, colours, materials: (
            calls.append((path.name, start)) or sendprint.Sent(conn.host, path.name, start))
        self.addCleanup(setattr, self.gui.sendprint, "send", real)
        # one of them, chosen from the results row: started if asked
        app.send_dialog(items, 1)
        v = app.send_vars
        self.assertEqual(v["file"].get(), "Robot - plate 2 - K1.3mf")
        v["start"].set(True)
        v["send"]()
        self.wait(lambda: any(w in str(v["status"].cget("text")) for w in ("Printing", "✗")))
        self.assertIn("Printing", str(v["status"].cget("text")))
        self.assertEqual(calls, [("Robot - plate 2 - K1.gcode", True)])
        # all of them, one after another, none started
        calls.clear()
        app.send_dialog(items, send_all=True)
        v = app.send_vars
        self.assertTrue(v["every"].get())
        self.assertFalse(v["start"].get())
        v["send"]()
        self.wait(lambda: len(calls) == 3 and "all 3" in str(v["status"].cget("text")))
        self.assertEqual(calls, [(f"Robot - plate {n} - K1.gcode", False) for n in (1, 2, 3)])
        # one file with several plates: every plate
        calls.clear()
        g2 = self.tmp / "q2.gcode"
        g2.write_text("G28\n")
        app.send_dialog(made(self.tmp / "Robot - K1.3mf", target, gcode=[items[0].gcode[0], g2]))
        v = app.send_vars
        v["every"].set(True)
        v["send"]()
        self.wait(lambda: len(calls) == 2 and "all 2" in str(v["status"].cget("text")))
        self.assertEqual([c[0] for c in calls], ["Robot - K1 - plate 1.gcode", "Robot - K1 - plate 2.gcode"])

    def buttons_in(self, window) -> list[str]:
        out = []

        def walk(w):
            if w.winfo_class() in ("TButton", "Button"):
                out.append(str(w.cget("text")))
            for child in w.winfo_children():
                walk(child)
        walk(window)
        return out

    def test_send_is_only_offered_where_a_slicer_can_slice_for_it(self):
        # sending slices first, and creality print can't from the command line
        from plateshift.printers import BY_KEY
        app = self.app
        for key, offered in (("k1max", True), ("k2", True), ("sparkxi8", False), ("k1c2025cfs", False)):
            app.results = [made(self.tmp / "Robot.3mf", BY_KEY[key])]
            app.show_results("Done", True)
            self.assertEqual("Send to printer…" in self.buttons_in(app.results_window), offered, key)
            app.results_window.destroy()

    def test_a_calibration_card_is_only_saved_where_it_cant_be_sent(self):
        from plateshift.printers import BY_KEY
        app = self.app
        for key, offered in (("c5p", True), ("k1max2025cfs", False)):
            app.target = lambda key=key: BY_KEY[key]
            app.calibrate()
            words = self.buttons_in(app.calibrate_window)
            self.assertIn("Save the card…", words)
            self.assertEqual("Send to the printer" in words, offered, key)
            app.calibrate_window.destroy()

    def test_results_window_has_buttons_for_each_file(self):
        app = self.app
        target = Target("k1", "Creality Test", "Creality", MACHINE, "0.20mm Standard @T", 1, "K1")
        from plateshift.convert import Report
        app.results = [made(self.tmp / f"Robot - plate {n} - K1.3mf", target,
                            report=Report(self.tmp / "Robot.3mf", self.tmp / f"Robot - plate {n} - K1.3mf", "", "",
                                          changes=[("x", "kept", "1", "1")])) for n in (1, 2)]
        app.last_output = self.tmp / "Robot - plate 2 - K1.3mf"
        app.show_results("✓ Done: all 2 files converted", True)
        buttons = []

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_class() in ("Button", "TButton"):
                    buttons.append(str(c.cget("text")))
                walk(c)
        walk(app.results_window)
        self.assertEqual(buttons.count("Send…"), 2)
        self.assertEqual(buttons.count("Settings…"), 2)
        self.assertIn("Send all to printer…", buttons)

    def test_send_window_fills_in_from_flash_studio(self):
        app = self.app
        target = Target("ffc5p", "Flashforge Creator 5 Pro", "Flashforge", MACHINE, "0.20mm Standard @T", 4, "C5P")
        real = self.gui.sendprint.flash_studio_printers
        self.gui.sendprint.flash_studio_printers = lambda: [
            {"serial": "SN1", "check_code": "abcd1234", "name": "Creator 5 Pro", "host": ""}]
        self.addCleanup(setattr, self.gui.sendprint, "flash_studio_printers", real)
        app.send_dialog(made(self.tmp / "Robot - C5P.3mf", target))
        v = app.send_vars
        self.assertEqual((v["serial"].get(), v["check"].get(), v["host"].get()), ("SN1", "abcd1234", ""))
        # what you saved yourself wins
        app.settings["printer_hosts"] = {"ffc5p": {"host": "10.0.0.5", "serial": "MINE", "check_code": "mine1234"}}
        app.send_dialog(made(self.tmp / "Robot - C5P.3mf", target))
        v = app.send_vars
        self.assertEqual((v["serial"].get(), v["host"].get()), ("MINE", "10.0.0.5"))

    def test_send_window_maps_filaments_by_colour(self):
        from test_sendprint import SendTests

        from plateshift import sendprint
        app = self.app
        target = Target("ffc5p", "Flashforge Creator 5 Pro", "Flashforge", MACHINE, "0.20mm Standard @T", 4, "C5P")
        out = write_project(self.tmp / "chart - C5P.3mf", bambu_settings(filament_colour=SendTests.CMYW),
                            [[(128, 128)]])
        gcode = self.tmp / "chart.gcode"
        gcode.write_text("G28\nT0\nT1\nT2\nT3\n; filament_colour = #FFFFFF;#F4EE2A;#EC008C;#0086D6\n")
        sent = []
        g = self.gui
        saved = (g.sendprint.flashforge_detail, g.sendprint.send)
        g.sendprint.flashforge_detail = lambda conn: SendTests.LOADED["detail"]
        g.sendprint.send = lambda conn, path, start, colours, materials, mapping=None: (
            sent.append(mapping) or sendprint.Sent(conn.host, path.name, start))
        self.addCleanup(lambda: setattr(g.sendprint, "flashforge_detail", saved[0])
                        or setattr(g.sendprint, "send", saved[1]))
        app.settings["printer_hosts"] = {"ffc5p": {"host": "10.0.0.5", "serial": "SN", "check_code": "code1234"}}
        app.send_dialog(made(out, target, gcode=[gcode]))
        v = app.send_vars
        self.wait(lambda: len(v["mapping"]) == 4)
        picks = {tool: var.get() for tool, var in v["mapping"]}
        self.assertTrue(picks[0].startswith("Toolhead 1"))   # white -> white
        self.assertTrue(picks[1].startswith("Toolhead 3"))   # yellow -> yellow, not red by number
        self.assertTrue(picks[3].startswith("Toolhead 4"))   # cyan -> blue, the nearest
        # swapped by hand to the red one: said before sending
        dict(v["mapping"])[1].set(next(x for x in v["mapping_choices"] if x.startswith("Toolhead 2")))
        self.root.update()
        self.assertIn("Colour 2", str(v["mapping_note"].cget("text")))
        self.assertIn("toolhead 2", str(v["mapping_note"].cget("text")))
        v["send"]()
        self.wait(lambda: sent)
        self.assertEqual(sent[0][1], 2)                     # as you set it
        self.assertEqual(sent[0][0], 1)

    def test_opencreator_needs_only_the_address(self):
        from test_sendprint import SendTests
        app, g = self.app, self.gui
        target = Target("ffc5p", "Flashforge Creator 5 Pro", "Flashforge", MACHINE, "0.20mm Standard @T", 4, "C5P")
        out = write_project(self.tmp / "chart - C5P.3mf", bambu_settings(filament_colour=SendTests.CMYW),
                            [[(128, 128)]])
        saved = (g.sendprint.on_opencreator, g.sendprint.flashforge_detail, g.sendprint.flash_studio_printers)

        def restore():
            g.sendprint.on_opencreator, g.sendprint.flashforge_detail, g.sendprint.flash_studio_printers = saved
        self.addCleanup(restore)
        g.sendprint.on_opencreator = lambda conn: conn.host == "10.0.0.5"
        g.sendprint.flashforge_detail = lambda conn: SendTests.LOADED["detail"]
        g.sendprint.flash_studio_printers = lambda: []
        app.settings["printer_hosts"] = {"ffc5p": {"host": "10.0.0.5"}}
        # what's loaded shows in the send window
        app.send_dialog(made(out, target))
        self.wait(lambda: len(app.send_vars["mapping"]) == 4)
        # and so does the printer's own screen
        app.screen_start(target, "10.0.0.5")
        self.wait(lambda: app.screen_conn is not None and bool(app.screen.frame.winfo_manager()))
        # Flashforge's own firmware without its codes: nothing to show
        app.screen_start(target, "10.0.0.6")
        self.root.update()
        self.assertIsNone(app.screen_conn)
        app.screen_stop()

    def calibration_setup(self):
        from test_sendprint import SendTests
        g = self.gui
        saved = (g.sendprint.flashforge_detail, g.sendprint.kind_for)
        g.sendprint.flashforge_detail = lambda conn: SendTests.LOADED["detail"]
        g.sendprint.kind_for = lambda vendor, key="": "flashforge" if key == FOUR.key else None
        self.addCleanup(lambda: setattr(g.sendprint, "flashforge_detail", saved[0])
                        or setattr(g.sendprint, "kind_for", saved[1]))
        self.app.settings["printer_hosts"] = {FOUR.key: {"host": "10.0.0.5", "serial": "SN", "check_code": "c0de"}}
        self.app.printer.set(FOUR.label)

    def test_calibration_step_one_makes_the_card(self):
        app = self.app
        self.calibration_setup()
        app.calibration_layers = 2          # a small card: quick to build in a test
        app.calibrate()
        c = app.calib
        # what's loaded, as the printer reports it
        self.wait(lambda: [v.get() for v, _ in c["rows"]] == ["White", "Red", "Yellow", "Blue"])
        self.wait(lambda: all(c["reported"]))       # the printer's answer, not just the usual names
        c["rows"][1][1].set("BMA PLA+")      # its maker, for your notes
        out = self.tmp / "card - Four.3mf"
        saved = self.gui.filedialog.asksaveasfilename
        self.gui.filedialog.asksaveasfilename = lambda **k: str(out)
        self.addCleanup(setattr, self.gui.filedialog, "asksaveasfilename", saved)
        c["save_card"]()
        self.wait(lambda: "calibration_card" in app.settings)
        self.assertTrue(Path(str(out) + ".card.json").is_file())
        card = app.settings["calibration_card"]
        self.assertEqual([ch["color"] for ch in card["card"]["channels"]], ["White", "Red", "Yellow", "Blue"])
        # the colours the printer reports, not textbook ones: sending then maps without a warning
        self.assertEqual([ch["hex_color"] for ch in card["card"]["channels"]],
                         ["#FFFFFF", "#F82D29", "#FFF245", "#2E54DD"])
        self.assertEqual(card["filaments"][1], "BMA PLA+")
        self.assertEqual(json.loads((self.tmp / "settings.json").read_text())["calibration_card"], card)

    def test_calibration_colour_changed_by_hand(self):
        app = self.app
        self.calibration_setup()
        app.calibration_layers = 2
        app.calibrate()
        c = app.calib
        self.wait(lambda: [v.get() for v, _ in c["rows"]] == ["White", "Red", "Yellow", "Blue"])
        self.wait(lambda: all(c["reported"]))       # the printer's answer, not just the usual names
        c["rows"][1][0].set("Orange")       # the printer had it wrong: the reported red no longer applies
        made = c["card"]()
        self.assertEqual(made.channels[1].colour, "Orange")
        self.assertNotEqual(made.channels[1].hex, "#F82D29")
        self.assertEqual(made.channels[3].hex, "#2E54DD")

    def test_calibration_step_two_reads_the_photo(self):
        from test_calibration import TRUTH, photo, small_card

        from plateshift import colordb
        app = self.app
        card = small_card()
        app.settings["calibration_card"] = {"card": card.to_json(), "filaments": ["", ""]}
        corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        picture = self.tmp / "IMG_2041.png"
        picture.write_bytes(photo(card, TRUTH, corners))
        app.calibrate(step=2)
        c = app.calib
        c["open_photo"](picture)
        self.assertFalse(c["save"].cget("state") == "normal")    # nothing to save yet
        for x, y in corners:
            c["click"](x, y)                                      # in the photo's own pixels
        self.wait(lambda: c["reading"] is not None)
        self.assertIn("right", str(c["summary"].cget("text")))
        self.assertEqual(str(c["save"].cget("state")), "normal")
        c["name"].set("Mine")
        c["save"].invoke()
        mine = app.settings["my_colours"]
        self.assertEqual(mine[0]["name"], "Mine")
        db = colordb.load(Path(mine[0]["path"]))
        self.assertEqual((db.name, len(db.entries)), ("Mine", 4))
        self.assertTrue(Path(mine[0]["path"]).parent.name == "colours")
        # a reflection: said, and the photo can be taken again
        shiny = self.tmp / "shiny.png"
        shiny.write_bytes(photo(card, TRUTH, corners, glare=1))
        c["open_photo"](shiny)
        for x, y in corners:
            c["click"](x, y)
        self.wait(lambda: c["reading"] is not None)
        self.assertIn("reflection", str(c["summary"].cget("text")))

    def test_calibration_step_two_with_a_card_made_elsewhere(self):
        # the card made on the command line (or on another computer): step 2 has no card on
        # record, so it asks for the card's file instead of ignoring the clicks
        from test_calibration import TRUTH, photo, small_card
        app = self.app
        app.settings.pop("calibration_card", None)
        card = small_card()
        made = self.tmp / "PlateShift calibration card - Four.3mf"
        made.write_bytes(b"PK")
        Path(str(made) + ".card.json").write_text(json.dumps(card.to_json()), encoding="utf-8")
        corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        picture = self.tmp / "IMG_2042.png"
        picture.write_bytes(photo(card, TRUTH, corners))
        app.calibrate(step=2)
        c = app.calib
        c["open_photo"](picture)
        c["click"](*corners[0])
        self.assertIn("card", str(c["summary"].cget("text")).lower())   # says what's missing
        self.assertEqual(c["corners"], [])
        c["choose_card"](made)              # the card itself: its description is beside it
        canvas = c["canvas"]
        canvas.update()
        for x, y in corners:                # clicked with the mouse, on the photo as shown
            sx, sy = round(x * c["scale"]), round(y * c["scale"])
            canvas.event_generate("<ButtonPress-1>", x=sx, y=sy)
            canvas.event_generate("<ButtonRelease-1>", x=sx, y=sy)
        self.assertEqual(len(c["corners"]), 4)
        self.wait(lambda: c["reading"] is not None)
        self.assertEqual(len(c["reading"].labs), 4)
        self.assertIn("calibration_card", app.settings)        # remembered for next time

    def test_calibration_photo_of_another_card_is_not_saved(self):
        from test_calibration import TRUTH, photo, small_card
        app = self.app
        card = small_card()
        app.settings["calibration_card"] = {"card": card.to_json(), "filaments": ["", ""]}
        corners = [(120.0, 90.0), (520.0, 70.0), (560.0, 450.0), (90.0, 420.0)]
        picture = self.tmp / "old card.png"
        picture.write_bytes(photo(card, [TRUTH[0], TRUTH[1], TRUTH[2], (50.0, 60.0, 45.0)], corners))
        app.calibrate(step=2)
        c = app.calib
        c["open_photo"](picture)
        for x, y in corners:
            c["click"](x, y)
        self.wait(lambda: c["reading"] is not None)
        self.assertIn("another card", str(c["summary"].cget("text")))
        self.assertNotEqual(str(c["save"].cget("state")), "normal")

    def picture(self, name="sunset.png") -> Path:
        """a small picture: a red half and a blue half"""
        from plateshift import thumbnails
        path = self.tmp / name
        rows = [[(220, 30, 30, 255)] * 6 + [(30, 60, 200, 255)] * 6 for _ in range(8)]
        path.write_bytes(thumbnails.encode(12, 8, bytes(v for row in rows for px in row for v in px)))
        return path

    def test_colour_print_from_a_picture(self):
        from test_calibration import TRUTH, small_card

        from plateshift import calibration
        app = self.app
        app.printer.set(FOUR.label)
        mine = calibration.save_colordb(small_card(), TRUTH, self.tmp / "mine.json", name="Mine")
        app.settings["my_colours"] = [{"name": "Mine", "path": str(mine), "loaded": ["White", "Blue"],
                                       "material": "PLA"}]
        picture = self.picture()
        app.colour_print(picture)
        p = app.cprint
        self.assertEqual(p["sets"][0], "Mine")              # your own colours first, and chosen
        self.assertEqual(p["set"].get(), "Mine")
        self.assertTrue(any("CMYW" in name for name in p["sets"]))   # the measured brands too
        self.wait(lambda: p["preview"] is not None)
        self.assertIn("Toolhead 1", p["load"].cget("text"))
        self.assertIn("White", p["load"].cget("text"))
        p["width"].set("30")
        self.wait(lambda: "71 × 48 pixels" in p["size"].cget("text"))   # 30 mm in 0.42 mm pixels
        ran = []
        app.run = lambda files, **k: ran.append((list(files), k))
        p["make"].invoke()
        self.wait(lambda: ran)
        files, k = ran[0]
        self.assertTrue(files[0].is_file())                # the colour print, made to convert
        output = k["outputs"][files[0]]
        self.assertEqual(output.parent, picture.parent)    # saved beside the picture
        self.assertIn("colour print", output.name)
        self.assertEqual(k["target"].key, FOUR.key)
        self.assertTrue(k["as_made"])                       # its own layer heights, not your print profile

    def test_colour_print_window_fits_the_screen(self):
        # the preview boxes are sized in pixels, not in characters of text
        app = self.app
        for picture in (None, self.picture()):
            app.colour_print(picture)
            win = app.colour_print_window
            win.update_idletasks()
            if picture is not None:
                self.wait(lambda: app.cprint["preview"] is not None)
                win.update_idletasks()
            self.assertLess(win.winfo_reqwidth(), app.px(1100))
            self.assertLess(win.winfo_reqheight(), app.px(760))

    def test_colour_print_follows_what_is_loaded(self):
        self.calibration_setup()                            # the printer reports white, red, yellow, blue
        app = self.app
        app.colour_print(self.picture())
        p = app.cprint
        rybw = next(name for name in p["sets"] if "RYBW" in name and "Bambu" in name)
        p["set"].set(rybw)
        # Bambu Lab's RYBW set is white, yellow, red, blue: each goes to the toolhead holding it
        self.wait(lambda: "Toolhead 2: Red" in p["load"].cget("text"))
        self.assertIn("Toolhead 3: Yellow", p["load"].cget("text"))
        cmyw = next(name for name in p["sets"] if "CMYW" in name and "Bambu" in name)
        p["set"].set(cmyw)
        self.wait(lambda: "isn't loaded" in p["note"].cget("text"))   # cyan and magenta aren't
        self.assertEqual(str(p["make"].cget("state")), "normal")      # still made: load them, then print

    def test_colour_print_shows_it_is_working(self):
        # matching and building take a few seconds: the window says so at once, not a dialog
        # sitting there with its button greyed out
        import threading
        app = self.app
        app.printer.set(FOUR.label)
        app.colour_print(self.picture())
        p = app.cprint
        self.wait(lambda: p["preview"] is not None)
        hold = threading.Event()
        real = self.gui.colourprint.build
        self.gui.colourprint.build = lambda *a, **k: hold.wait(10) and real(*a, **k)
        self.addCleanup(setattr, self.gui.colourprint, "build", real)
        ran = []
        app.run = lambda files, **k: ran.append(files)
        p["make"].invoke()
        self.root.update()
        self.assertFalse(app.colour_print_window.winfo_exists())      # out of the way
        self.assertTrue(app.busy)
        self.wait(lambda: "model" in str(app.status.cget("text")).lower())
        hold.set()
        self.wait(lambda: ran)

    def test_colour_print_needs_the_toolheads(self):
        app = self.app
        app.printer.set(ONE.label)
        app.colour_print(self.picture())
        p = app.cprint
        self.wait(lambda: "toolheads" in p["note"].cget("text") or "slots" in p["note"].cget("text"))
        self.assertNotEqual(str(p["make"].cget("state")), "normal")

    def test_dropping_a_picture_opens_colour_print(self):
        app = self.app
        picture = self.picture("logo.png")
        app.handle_files([picture])
        self.assertEqual(app.cprint["picture"], picture)

    def test_calibrate_from_options(self):
        app = self.app
        app.options()
        buttons = []

        def walk(w):
            for child in w.winfo_children():
                if child.winfo_class() == "TButton":
                    buttons.append(child)
                walk(child)
        walk(app.options_page)
        found = next(b for b in buttons if str(b.cget("text")) == "Calibrate colours…")
        found.invoke()
        self.assertTrue(app.calibrate_window.winfo_exists())

    def test_result_lines(self):
        from plateshift.testslice import SliceResult
        lines = self.gui.App.result_lines
        from plateshift.pipeline import FileResult
        a = self.tmp / "a.3mf"
        self.assertEqual(lines(FileResult(a, FOUR, error="bad zip"))[0][0], "Not converted: bad zip")
        self.assertEqual(lines(FileResult(a, FOUR, stopped=True))[0][0], "Not converted: stopped before it")
        self.assertEqual(lines(made(a, FOUR))[0][0], "Converted (not test sliced)")
        failed = lines(made(a, FOUR, slice=SliceResult(False, error="tower clash")))
        self.assertEqual(failed[0][0], "Test slice failed: tower clash")
        ok = lines(made(a, FOUR, slice=SliceResult(True, 2, 7500, 53.2), cost=(1.25, 1), currency="R",
                        notes=["w1", "w2", "w3", "w4", "w5"]))
        self.assertEqual(ok[0][0], "2 h 5 min  ·  53 g  ·  2 plates  ·  R 1.25 so far")
        self.assertIn("1 filament without a price", ok[1][0])
        self.assertEqual(ok[-1][0], "⚠ and 2 more in the log")

    def test_filaments_are_remembered_per_toolhead(self):
        app = self.app
        app.printer.set(FOUR.label)
        app.handle_files([self.six_colours()])
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        silk = next(text for text, name in app.preset_names.items() if name == "Generic PLA Silk @T")
        app.head_vars[2].set(silk)  # the user picks silk for toolhead 2
        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        saved = json.loads((self.tmp / "settings.json").read_text())
        self.assertEqual(saved["filaments_by_printer"][FOUR.key], {"2": "Generic PLA Silk @T"})

        # next time toolhead 2 starts on silk, marked as the usual one
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.assertEqual(app.preset_names[app.head_vars[2].get()], "Generic PLA Silk @T")
        self.assertIn(2, app.head_usual)
        self.assertNotIn(1, app.head_usual)

    def test_test_slicer_follows_the_printer(self):
        app = self.app
        self.assertEqual(str(app.checker.cget("state")), "disabled")  # no slicers found
        flash = self.gui.Slicer("Flash Studio", Path("flash"))
        app.slicers = {"Flash Studio": flash}
        app.printer.set(FOUR.label)
        self.assertIs(app.tester, flash)
        self.assertIn("Flash Studio", str(app.checker.cget("text")))
        # flash studio hasn't got this printer's profiles
        app.printer.set(CREALITY.label)
        self.assertIsNone(app.tester)
        self.assertEqual(str(app.checker.cget("text")), "Test slice (needs OrcaSlicer)")
        self.assertEqual(str(app.checker.cget("state")), "disabled")

    def test_test_slicer_follows_then_open_in(self):
        # found by hand: "Then open in" said OrcaSlicer, the test slice used Flash Studio
        app = self.app
        flash = self.gui.Slicer("Flash Studio", Path("flash"))
        orca = self.gui.Slicer("OrcaSlicer", Path("orca"))
        creality = self.gui.Slicer("Creality Print", Path("cp"))
        app.slicers = {"Flash Studio": flash, "OrcaSlicer": orca, "Creality Print": creality}
        app.printer.set(FOUR.label)
        app.update_slicer_choices()
        self.assertIs(app.tester, flash)                       # "Don't open": the printer's first
        app.open_choice.set("OrcaSlicer")
        self.assertIs(app.tester, orca)
        self.assertIn("OrcaSlicer", str(app.checker.cget("text")))
        app.open_choice.set("Flash Studio")
        self.assertIs(app.tester, flash)
        app.printer.set(CREALITY.label)                        # creality print can't test slice
        app.open_choice.set("Creality Print")
        self.assertIs(app.tester, orca)

    def test_changing_printer_rebuilds_the_panel_for_it(self):
        # found by hand: panel kept the old printer's single toolhead and presets
        app = self.app
        self.assertEqual(app.printer.get(), ONE.label)
        app.handle_files([self.six_colours()])
        self.wait(self.panel_ready)
        self.assertEqual(app.plan_target.toolheads, 1)
        self.assertEqual(set(app.current_merge()), {1})

        app.printer.set(FOUR.label)
        self.wait(lambda: self.panel_ready() and app.plan_target.toolheads == 4)
        self.assertEqual(sorted(set(app.current_merge())), [1, 2, 3, 4])
        combos = [w for frame in app.plan_frame.winfo_children()[0].winfo_children()
                  for w in frame.winfo_children() if w.winfo_class() == "TCombobox" and int(w.cget("width")) == 4]
        self.assertTrue(combos and all(str(c.cget("state")) == "readonly" for c in combos))

        app.convert_plan()
        self.wait(lambda: not app.busy and app.last_output is not None)
        self.assertEqual(app.last_output.name, "six - Four.3mf")
        with zipfile.ZipFile(app.last_output) as z:
            s = json.loads(z.read("Metadata/project_settings.config"))
        self.assertEqual(len(s["filament_settings_id"]), 4)

    def log(self) -> str:
        return self.app.log.get("1.0", "end")

    def test_an_unexpected_error_never_leaves_the_window_busy(self):
        app = self.app
        app.printer.set(FOUR.label)
        restore = swap_gui("analyse", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
        try:
            app.handle_files([self.six_colours()])
            self.wait(lambda: not app.busy)
        finally:
            restore()
        self.assertIn("unexpected problem (RuntimeError: boom)", self.log())

        # in a batch, one file failing oddly doesn't stop the next
        good = write_project(self.tmp / "good.3mf", bambu_settings(), [[(128, 128)]])
        real_convert = self.gui.pipeline.convert
        calls = []

        def flaky(source, *a, **k):
            calls.append(source.name)
            if source.name == "six.3mf":
                raise RuntimeError("boom")
            return real_convert(source, *a, **k)
        self.gui.pipeline.convert = flaky
        try:
            app.handle_files([self.six_colours(), good])
            self.wait(lambda: not app.busy and len(calls) == 2 and "Done" in app.status.cget("text"))
        finally:
            self.gui.pipeline.convert = real_convert
        self.assertTrue((self.tmp / "good - Four.3mf").exists())
        self.assertIn("1 converted, 1 not converted", app.status.cget("text"))

    def test_existing_output_is_only_replaced_when_asked(self):
        app = self.app
        app.printer.set(FOUR.label)
        src = write_project(self.tmp / "keep.3mf", bambu_settings(), [[(128, 128)]])
        existing = self.tmp / "keep - Four.3mf"
        existing.write_text("my edited project")
        answers = iter([None, False])
        real = self.gui.messagebox.askyesnocancel
        self.gui.messagebox.askyesnocancel = lambda *a, **k: next(answers)
        try:
            app.handle_files([src])
            self.wait(self.panel_ready)
            app.convert_plan()                       # cancel: nothing happens, panel stays
            self.assertIsNotNone(app.plan)
            app.convert_plan()                       # no: keep both
            self.wait(lambda: not app.busy and app.last_output is not None)
        finally:
            self.gui.messagebox.askyesnocancel = real
        self.assertEqual(existing.read_text(), "my edited project")
        self.assertEqual(app.last_output.name, "keep - Four (2).3mf")

    def test_preset_warnings_show_in_the_panel(self):
        # the test printer has no TPU preset, so PLA is used and the panel says so
        app = self.app
        app.printer.set(FOUR.label)
        src = write_project(self.tmp / "tpu.3mf", bambu_settings(filament_type=["TPU", "PLA", "PLA", "PLA"]),
                            [[(128, 128)]])
        app.handle_files([src])
        self.wait(self.panel_ready)
        texts = [w.cget("text") for w in app.heads_frame.winfo_children() if w.winfo_class() == "TLabel"]
        self.assertTrue(any("no TPU preset" in t for t in texts), texts)


class SettingsFileTests(unittest.TestCase):
    """settings.json holds your printers, their addresses and your prices: it's never left
    half written, which would read as no settings at all and lose them on the next save"""

    def setUp(self):
        import plateshift.gui as gui
        self.gui = gui
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.file = self.tmp / "PlateShift" / "settings.json"
        self.addCleanup(swap_gui("_settings_file", lambda: self.file))

    def files(self) -> list[str]:
        return sorted(p.name for p in self.file.parent.iterdir())

    def test_a_failed_save_leaves_the_old_settings(self):
        gui = self.gui
        gui.save_settings({"printer": "Mine", "filament_prices": {"PLA": 350}})
        self.assertEqual(gui.load_settings(), {"printer": "Mine", "filament_prices": {"PLA": 350}})
        before = self.file.read_bytes()
        # the disk fills up half way through writing
        real_write = Path.write_text

        def half(path, text, *a, **k):
            real_write(path, text[:len(text) // 2], *a, **k)
            raise OSError(28, "No space left on device")
        Path.write_text = half
        try:
            gui.save_settings({"printer": "Other"})
        finally:
            Path.write_text = real_write
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(self.files(), ["settings.json"])   # and nothing left lying about
        # or it's written but can't be swapped in (another program has it open)
        real_replace = gui.os.replace
        gui.os.replace = lambda *a: (_ for _ in ()).throw(PermissionError(13, "Access is denied"))
        try:
            gui.save_settings({"printer": "Other"})
        finally:
            gui.os.replace = real_replace
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(self.files(), ["settings.json"])

    def test_damaged_settings_are_kept_aside(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{"printer": "Mine", "my_printers": [', encoding="utf-8")
        self.assertEqual(self.gui.load_settings(), {})
        # not overwritten by the next save: kept beside it, to be put right by hand
        self.gui.save_settings({"printer": "Other"})
        self.assertEqual((self.file.parent / "settings.json.damaged").read_text(encoding="utf-8"),
                         '{"printer": "Mine", "my_printers": [')
        self.assertEqual(self.gui.load_settings(), {"printer": "Other"})


class ScreenScaleTests(unittest.TestCase):
    """Windows stretches a window that doesn't say it handles the screen's scale, which
    blurs it at 150%. PlateShift says it does, and sizes what's in pixels to match"""

    def test_windows_is_told_before_the_window_opens(self):
        import ctypes
        from unittest import mock

        import plateshift.gui as gui
        calls = []

        class Shcore:
            def SetProcessDpiAwareness(self, value):
                calls.append(value)
                return 0
        with mock.patch.object(gui.sys, "platform", "win32"), \
                mock.patch.object(ctypes, "OleDLL", lambda name: calls.append(name) or Shcore(), create=True):
            self.assertTrue(gui.make_dpi_aware())
        self.assertEqual(calls, ["shcore", 1])   # the screen's own scale, as idle does
        with mock.patch.object(gui.sys, "platform", "darwin"):
            self.assertFalse(gui.make_dpi_aware())   # macos and linux scale tk themselves
        # before any window: windows only takes it before the first one
        order = []
        # its own settings folder: a PlateShift already open on this computer isn't asked to take over
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.addCleanup(swap_gui("_settings_file", lambda: tmp / "settings.json"))
        self.addCleanup(swap_gui("make_dpi_aware", lambda: order.append("told")))
        with mock.patch.object(gui.tk, "Tk", lambda: order.append("window") or (_ for _ in ()).throw(
                    RuntimeError("no window in a test"))):
            with self.assertRaises(RuntimeError):
                gui.main([])
        self.assertEqual(order, ["told", "window"])

    def test_scale_from_the_screens_dots_per_inch(self):
        from unittest import mock

        import plateshift.gui as gui

        class Root:
            def __init__(self, dpi):
                self.dpi = dpi

            def winfo_fpixels(self, distance):
                return self.dpi if distance == "1i" else 0.0
        with mock.patch.object(gui.sys, "platform", "win32"):
            self.assertEqual(gui.screen_scale(Root(96.0)), 1.0)
            self.assertEqual(gui.screen_scale(Root(144.0)), 1.5)
            self.assertEqual(gui.screen_scale(Root(192.0)), 2.0)
            self.assertEqual(gui.screen_scale(Root(72.0)), 1.0)    # never smaller than designed
        with mock.patch.object(gui.sys, "platform", "darwin"):
            self.assertEqual(gui.screen_scale(Root(144.0)), 1.0)   # tk on a mac counts in points


if __name__ == "__main__":
    unittest.main()
