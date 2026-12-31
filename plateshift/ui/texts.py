# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Convert tab's text panel: the names and other words in a design, to change before converting."""

from __future__ import annotations

import tempfile
import tkinter as tk
import urllib.parse
import webbrowser
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .. import fontdownload, fonts, typeahead
from ..convert import design_texts
from ..convert.text import why_not
from .common import FAIL_COLOUR, MUTED, WARN_COLOUR, save_settings, ui_font

MOST = 24        # boxes shown; a design with more is one for the slicer
FITS = {"The same size letters": "size", "Smaller if it's wider than the old text": "shrink",
        "As wide as the old text": "width"}
PER_COLUMN = 4   # before a second column is started


def plate_labels(found) -> list[str]:
    """where each text is; numbered when there are more on the same plate"""
    names = [f"Plate {', '.join(map(str, t.plates))}" if t.plates else "" for t in found]
    count, seen = Counter(names), Counter()
    out = []
    for name in names:
        seen[name] += 1
        out.append(f"{name} ({seen[name]} of {count[name]})" if name and count[name] > 1 else name)
    return out


class Texts:
    """The Convert tab's text panel: the names and other words in a design. Mixed into App."""

    def forget_texts(self):
        self.texts, self.text_models, self.text_boxes = [], {}, {}
        self.text_frame = None

    def show_texts(self, source: Path, plan):
        """in the background: has the design any text? if so, a box for each"""
        self.forget_texts()
        holder = ttk.Frame(self.plan_frame)
        holder.pack(fill="x", after=self.plan_box)
        self.font_files = {n: Path(p) for n, p in self.settings.get("font_files", {}).items() if Path(p).is_file()}
        files = dict(self.font_files)

        def work():
            found, models = design_texts(source)
            # with its own words: does the font here draw it as the design has it?
            return found, models, {t.key: why_not(t, t.text, models, files) for t in found}

        def done(result):
            if self.whole_plan is plan and holder.winfo_exists() and result[0]:
                self.build_texts(holder, *result)
        self.background(work, done=done, failed=lambda exc: None)   # converts as it is

    def build_texts(self, holder, found, models, problems):
        self.texts, self.text_models = found, models
        self.text_problems = problems
        box = self.text_frame = ttk.LabelFrame(holder, text=" Text in this design ", padding=10)
        box.pack(fill="x", pady=(8, 0))
        ttk.Label(box, text="Type a new name or other words; the font, size and place stay the same.",
                  foreground=MUTED).pack(anchor="w", pady=(0, 6))
        grid = ttk.Frame(box)
        grid.pack(anchor="w")
        shown = found[:MOST]
        columns = min(3, -(-len(shown) // PER_COLUMN))
        rows = -(-len(shown) // columns)
        labels = plate_labels(found) if len(getattr(self, "plate_vars", [])) > 1 else [""] * len(found)
        for i, item in enumerate(shown):
            column, row = divmod(i, rows)
            ttk.Label(grid, text=labels[i], foreground=MUTED).grid(row=row, column=column * 2, sticky="e", padx=(0, 6))
            lines = min(4, item.text.count("\n") + 1)
            entry = tk.Text(grid, width=22, height=lines, font=ui_font(9), wrap="none", relief="solid", bd=1,
                            padx=4, pady=2, undo=True)
            entry.insert("1.0", item.text)
            entry.grid(row=row, column=column * 2 + 1, sticky="w", padx=(0, 18), pady=2)
            if lines == 1:   # a name on one line stays on one
                entry.bind("<Return>", lambda e: "break")
            for keys, step in (("<Tab>", "tk_focusNext"), ("<Shift-Tab>", "tk_focusPrev")):
                # goes there as tab does everywhere, so what's there can select its words
                entry.bind(keys, lambda e, step=step: (
                    e.widget.tk.call("tk::TabToWindow", getattr(e.widget, step)()), "break")[1])
            entry.bind("<<TraverseIn>>", lambda e: self.select_text(e.widget))
            self.click_selects(entry)
            entry.bind("<KeyRelease>", lambda e: self.text_note.configure(text=""), add="+")
            self.text_boxes[item.key] = entry
        size = ttk.Frame(box)
        size.pack(anchor="w", pady=(6, 0))
        ttk.Label(size, text="New text is").pack(side="left")
        self.text_fit = tk.StringVar(value=next(iter(FITS)))
        fits = ttk.Combobox(size, textvariable=self.text_fit, values=list(FITS), state="readonly", width=36)
        fits.pack(side="left", padx=(6, 0))
        typeahead.attach(fits)
        ttk.Label(size, text="(as wide: for a name that's held up by its ends)", foreground=MUTED).pack(
            side="left", padx=(8, 0))
        if len(found) > MOST:
            ttk.Label(box, text=f"and {len(found) - MOST} more, which stay as they are",
                      foreground=MUTED).pack(anchor="w")
        self.font_rows = ttk.Frame(box)
        self.font_rows.pack(anchor="w", fill="x")
        self.text_note = ttk.Label(box, foreground=FAIL_COLOUR, wraplength=self.px(700), justify="left")
        self.text_note.pack(anchor="w")
        self.refresh_fonts()
        self.root.after_idle(self.fit_window)

    @staticmethod
    def select_text(entry):
        """all of it, so typing replaces it"""
        entry.tag_add("sel", "1.0", "end-1c")
        entry.mark_set("insert", "end-1c")

    def click_selects(self, entry):
        """the click that goes to a box selects its words; the next one puts the cursor"""
        arriving = False

        def press(event):
            nonlocal arriving
            arriving = str(entry.cget("state")) == "normal" and entry.focus_lastfor() is not entry
            if arriving:
                entry.focus_set()
                self.select_text(entry)
                return "break"

        def release(event):
            nonlocal arriving
            was, arriving = arriving, False
            return "break" if was else None
        entry.bind("<ButtonPress-1>", press)
        entry.bind("<B1-Motion>", lambda e: "break" if arriving else None)
        entry.bind("<ButtonRelease-1>", release)

    def refresh_fonts(self):
        """boxes that can be typed in, and a button for each font that has to be found"""
        for child in self.font_rows.winfo_children():
            child.destroy()
        missing: dict[str, str] = {}
        for item in self.texts:
            problem = self.text_problems.get(item.key, "")
            entry = self.text_boxes.get(item.key)
            if entry is not None:
                entry.configure(state="disabled" if problem else "normal", fg=MUTED if problem else "#000000",
                                bg="#f3f3f3" if problem else "#ffffff")
            if problem and entry is not None:
                missing.setdefault(problem if item.problem else item.font, problem)
        self.font_buttons, self.download_buttons = {}, {}
        for name, problem in missing.items():
            row = ttk.Frame(self.font_rows)
            row.pack(anchor="w", fill="x", pady=(6, 0))
            if name in {t.font for t in self.texts if not t.problem}:
                get = ttk.Button(row, text="Get it from Google Fonts…", command=lambda n=name: self.download_font(n))
                get.pack(side="left", padx=(0, 8))
                self.download_buttons[name] = get
                button = ttk.Button(row, text="Choose the font file…", command=lambda n=name: self.choose_font(n))
                button.pack(side="left", padx=(0, 8))
                self.font_buttons[name] = button
            ttk.Label(row, text="⚠ " + problem[0].upper() + problem[1:], foreground=WARN_COLOUR,
                      wraplength=self.px(560), justify="left").pack(side="left")

    def choose_font(self, name: str):
        path = filedialog.askopenfilename(
            parent=self.root, title=f"The font file of {name}",
            filetypes=[("TrueType fonts", "*.ttf *.ttc"), ("All files", "*.*")])
        if path:
            self.use_font(name, Path(path))

    def download_font(self, name: str):
        """asks first, every time: this goes online"""
        if not messagebox.askyesno(
                "Go online for this font?",
                f'PlateShift will use the internet to look for "{name}" on Google Fonts, and download it if '
                "it's there.\n\nOnly the font's name is sent, nothing about your design. As with any website, "
                "Google sees your internet address (fonts.googleapis.com and fonts.gstatic.com).\n\n"
                "The font is kept in PlateShift's own folder and isn't installed. Go online now?",
                parent=self.root):
            return
        frame, texts, models = self.text_frame, [t for t in self.texts if t.font == name], self.text_models
        self.text_note.configure(text="")
        for button in (self.font_buttons.get(name), self.download_buttons.get(name)):
            if button is not None:
                button.configure(state="disabled")
        if name in self.download_buttons:
            self.download_buttons[name].configure(text="Downloading…")

        def work():
            """None when google hasn't got it, else what's still wrong with each text"""
            files = fontdownload.fetch(name)
            if not files:
                return None
            problems = {}
            with tempfile.TemporaryDirectory() as folder:
                for i, data in enumerate(files):
                    path = Path(folder) / f"{i}.ttf"
                    path.write_bytes(data)
                    for t in texts:
                        if problems.get(t.key, "?"):
                            problems[t.key] = why_not(t, t.text, models, {name: path})
            if not all(problems.values()):    # the design's own font
                fonts.keep(name, files)
            return problems

        def here() -> bool:
            return self.text_frame is frame and frame is not None and frame.winfo_exists()

        def done(problems):
            if problems and not all(problems.values()):
                self.font_files.pop(name, None)    # one picked before, that wasn't right
                if self.settings.get("font_files", {}).pop(name, None):
                    save_settings(self.settings)
            if not here():
                return
            if problems is None:
                self.refresh_fonts()
                self.not_on_google(name)
            elif all(problems.values()):
                self.refresh_fonts()
                self.text_note.configure(text=f'The "{name}" on Google Fonts is different from the one in this '
                                              "design, so it wasn't kept.")
            else:
                self.text_problems.update(
                    {t.key: why_not(t, t.text, models, self.font_files) for t in texts})
                self.refresh_fonts()

        def failed(exc):
            if here():
                self.refresh_fonts()
                self.text_note.configure(text=f"The font couldn't be downloaded: {exc}" if not isinstance(exc, OSError)
                                         else f"Google Fonts couldn't be reached, or the font couldn't be saved ({exc}).")
        self.background(work, done=done, failed=failed)

    def not_on_google(self, name: str):
        if messagebox.askyesno(
                "Not on Google Fonts",
                f'Google Fonts hasn\'t got "{name}". Search the web for it?\n\nThis opens your browser and sends the '
                "font's name to Google Search. Once you've downloaded the font, unzip it if need be and use "
                '"Choose the font file…". Check its licence if you sell your prints.', parent=self.root):
            webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(f"{name} font ttf"))

    def use_font(self, name: str, path: Path):
        files = {**self.font_files, name: path}
        problems = {t.key: why_not(t, t.text, self.text_models, files) for t in self.texts if t.font == name}
        if all(problems.values()):   # not one of them comes out right in it
            self.text_note.configure(text=next(iter(problems.values())) + ".")
            return
        self.text_note.configure(text="")
        self.font_files = files
        self.settings.setdefault("font_files", {})[name] = str(path)   # for the next project too
        save_settings(self.settings)
        self.text_problems.update(problems)
        self.refresh_fonts()

    def chosen_fit(self) -> str:
        return FITS[self.text_fit.get()] if getattr(self, "texts", None) else "size"

    def changed_texts(self) -> dict[str, str] | None:
        """what was typed, by text; None (and why, under the boxes) if some of it can't be done"""
        out = {}
        for item in getattr(self, "texts", []):
            entry = self.text_boxes.get(item.key)
            if entry is None or self.text_problems.get(item.key):
                continue
            new = entry.get("1.0", "end-1c")
            if new == item.text:
                continue
            if problem := why_not(item, new, self.text_models, self.font_files):
                self.text_note.configure(text=problem[0].upper() + problem[1:] + ".")
                entry.focus_set()
                self.select_text(entry)
                return None
            out[item.key] = new
        return out
