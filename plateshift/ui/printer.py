# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer: sending to it, its camera and its screen."""

from __future__ import annotations

import json
import re
import shutil
import time
import tkinter as tk
import zipfile
from pathlib import Path
from tkinter import messagebox, ttk

from .. import (
    camera,
    dock,
    notify,
    pipeline,
    scratch,
    screen,
    sendprint,
)
from ..testslice import run as test_slice
from ..testslice import stamp as project_stamp
from .common import (
    FAIL_COLOUR,
    MUTED,
    OK_COLOUR,
    WARN_COLOUR,
    _ignore,
    monitor_box,
    save_settings,
    ui_font,
)


class Printer:
    """The printer: sending to it, its camera and its screen. Mixed into App."""

    # --- sending to the printer -------------------------------------------

    def send_dialog(self, items, chosen: int = 0, send_all: bool = False):
        """send converted files' g-code to the printer: one, started if asked, or all of them in turn.
        items: one result or several from the same run (a file per plate, or a batch)"""
        items = [items] if isinstance(items, pipeline.FileResult) else list(items)
        item = items[min(chosen, len(items) - 1)]
        target = item.target
        kind = sendprint.kind_for(target.vendor, target.key)
        old = getattr(self, "send_window", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        win = self.send_window = self.popup()
        win.title("Send to printer")
        win.resizable(False, False)
        win.transient(self.root)
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        heading = (f"{item.output.name} → {target.label}" if len(items) == 1
                   else f"{len(items)} files → {target.label}")
        ttk.Label(box, text=heading, font=ui_font(10, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        saved = dict(self.settings.get("printer_hosts", {}).get(target.key, {}))
        from_flash_studio = False
        if kind == "flashforge" and not (saved.get("serial") and saved.get("check_code")):
            # flash studio already knows the printer: its serial and check code, and maybe its address
            known = sendprint.flash_studio_match(target.label, sendprint.flash_studio_printers())
            if known:
                saved.setdefault("host", known["host"])
                saved["host"] = saved["host"] or known["host"]
                saved["serial"], saved["check_code"] = known["serial"], known["check_code"]
                from_flash_studio = True
        host = tk.StringVar(value=saved.get("host", ""))
        serial = tk.StringVar(value=saved.get("serial", ""))
        check = tk.StringVar(value=saved.get("check_code", ""))
        row = 1
        ttk.Label(box, text="Printer address").grid(row=row, column=0, sticky="w")
        ttk.Entry(box, textvariable=host, width=24).grid(row=row, column=1, sticky="w", padx=(8, 0))
        row += 1
        ttk.Label(box, foreground=MUTED, text="Its IP address, on the printer's screen under network settings").grid(
            row=row, column=1, sticky="w", padx=(8, 0))
        if kind == "flashforge":
            row += 1
            ttk.Label(box, text="Serial number").grid(row=row, column=0, sticky="w", pady=(6, 0))
            ttk.Entry(box, textvariable=serial, width=24).grid(row=row, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
            row += 1
            ttk.Label(box, text="Check code").grid(row=row, column=0, sticky="w", pady=(6, 0))
            ttk.Entry(box, textvariable=check, width=24).grid(row=row, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
            row += 1
            ttk.Label(box, foreground=MUTED, wraplength=self.px(320), justify="left",
                      text=("Filled in from Flash Studio, which has connected to this printer." if from_flash_studio
                            else "Both are on the printer's screen: the serial number under About, the check code "
                                 "where LAN mode is switched on. Not needed on OpenCreator firmware.")).grid(
                row=row, column=1, sticky="w", padx=(8, 0))
        names = [i.output.name for i in items]
        which = tk.StringVar(value=names[items.index(item)])
        files_box = None
        if len(items) > 1:
            row += 1
            ttk.Label(box, text="File").grid(row=row, column=0, sticky="w", pady=(6, 0))
            files_box = ttk.Combobox(box, textvariable=which, values=names, state="readonly",
                                     width=min(max(len(n) for n in names) + 2, 52))
            files_box.grid(row=row, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
        plate = tk.StringVar(value="1")
        row += 1
        plate_label = ttk.Label(box, text="Plate")
        plates = ttk.Combobox(box, textvariable=plate, state="readonly", width=5)
        plate_row = row

        def current() -> dict:
            return items[names.index(which.get())] if which.get() in names else item

        def show_plates(*_):
            count = len(current().gcode)
            plates.configure(values=[str(i) for i in range(1, count + 1)])
            if count > 1:
                plate_label.grid(row=plate_row, column=0, sticky="w", pady=(6, 0))
                plates.grid(row=plate_row, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
                if int(plate.get() or 1) > count:
                    plate.set("1")
            else:
                plate_label.grid_remove()
                plates.grid_remove()
                plate.set("1")
        which.trace_add("write", show_plates)
        show_plates()
        # which toolhead each of the file's colours prints from: a file sent over the network never
        # gets the printer's own mapping screen, so it's chosen here
        map_rows: list = []      # (g-code filament from 0, its toolhead choice)
        map_choices: list = []
        map_state: dict = {"slots": [], "why": ""}
        map_frame = ttk.Frame(box)
        map_note = tk.Label(box, text="", fg=WARN_COLOUR, wraplength=self.px(380), justify="left", font=ui_font(9),
                            **({"bg": self.bg} if self.bg else {}))
        if kind == "flashforge":
            row += 1
            map_frame.grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 0))
            row += 1
            map_note.grid(row=row, column=0, columnspan=2, sticky="w")
        start = tk.BooleanVar(value=False)
        every = tk.BooleanVar(value=False)
        several = len(items) > 1 or len(item.gcode) > 1
        row += 1
        start_box = ttk.Checkbutton(box, variable=start, text="Start printing now")
        start_box.grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 0))
        if several:
            row += 1
            what = "file" if len(items) > 1 else "plate"
            count = (sum(max(len(i.gcode), 1) for i in items) if len(items) > 1
                     else len(item.gcode))

            def send_every(*_):
                if every.get():
                    start.set(False)
                state = "disabled" if every.get() else "normal"
                start_box.configure(state=state)
                plates.configure(state="disabled" if every.get() else "readonly")
                if files_box is not None:
                    files_box.configure(state="disabled" if every.get() else "readonly")
            ttk.Checkbutton(box, variable=every, command=send_every,
                            text=f"Send every {what} instead, one after another ({count} in all)").grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
            if send_all:
                every.set(True)
                send_every()
        row += 1
        ttk.Label(box, foreground=MUTED, wraplength=self.px(380), justify="left",
                  text="Check the bed is clear and the right filament is loaded first. Otherwise the file is "
                       "only sent, and you start it from the printer's screen."
                       + (" Sending every one never starts any: they wait on the printer, and you start each "
                          "from its screen when the bed is clear." if several else "")).grid(
            row=row, column=0, columnspan=2, sticky="w")
        row += 1
        status = tk.Label(box, text="", wraplength=self.px(380), justify="left", font=ui_font(9),
                          **({"bg": self.bg} if self.bg else {}))
        status.grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
        buttons = ttk.Frame(box)
        buttons.grid(row=row + 1, column=0, columnspan=2, sticky="e", pady=(12, 0))
        send = ttk.Button(buttons, text="Send")
        send.pack(side="right")
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right", padx=6)

        def say(text: str, colour: str = MUTED):
            self.later(lambda: status.winfo_exists() and status.configure(text=text, fg=colour))

        def file_colours(it) -> list[str]:
            try:
                with zipfile.ZipFile(it.output) as z:
                    found = json.loads(z.read("Metadata/project_settings.config")).get("filament_colour")
                return [str(c) for c in found or []]
            except (OSError, KeyError, ValueError, zipfile.BadZipFile):
                return []

        def file_used(it, count: int) -> list[bool]:
            made = [Path(f) for f in it.gcode if Path(f).is_file()]
            used = sendprint.gcode_used(made[0]) if made else []
            return used or [True] * count

        def swatch(colour: str) -> tk.Label:
            label = tk.Label(map_frame, width=2, relief="solid", borderwidth=1)
            try:
                label.configure(bg=colour)
            except tk.TclError:
                label.configure(bg="#888888")
            return label

        def slot_of(choice: str) -> int:
            try:
                return int(choice.split()[1])
            except (IndexError, ValueError):
                return 0

        def check_mapping():
            colours = file_colours(current())
            slots = {sl.slot: sl for sl in map_state["slots"]}
            word = target.slot_word.lower()
            poor = []
            for tool, var in map_rows:
                sl = slots.get(slot_of(var.get()))
                if sl is not None and tool < len(colours) and sendprint.poor_match(colours[tool], sl.colour):
                    poor.append(f"Colour {tool + 1} ({colours[tool].upper()}) goes to {word} {sl.slot}, "
                                f"which holds {sl.colour.upper()}")
            map_note.configure(text="⚠ " + "; ".join(poor) + ". Check that's what you want." if poor else "")

        def show_mapping(*_):
            for child in map_frame.winfo_children():
                child.destroy()
            map_rows.clear()
            map_choices.clear()
            map_note.configure(text="")
            it = current()
            colours = file_colours(it)
            if len(colours) < 2:
                return
            ttk.Label(map_frame, text="Filaments", font=ui_font(9, "bold")).grid(row=0, column=0, columnspan=5,
                                                                                 sticky="w")
            slots = [sl for sl in map_state["slots"] if sl.loaded]
            if not slots:
                ttk.Label(map_frame, foreground=MUTED, wraplength=self.px(360), justify="left",
                          text=map_state["why"] or "Asking the printer what's loaded…").grid(
                    row=1, column=0, columnspan=5, sticky="w")
                return
            word = target.slot_word
            used = file_used(it, len(colours))
            suggested = sendprint.suggest_slots(colours, slots, used)
            map_choices.extend(f"{word} {sl.slot} · {sl.material or 'filament'}" for sl in slots)
            by_slot = {sl.slot: sl for sl in slots}
            for tool, colour in enumerate(colours):
                if tool < len(used) and not used[tool]:
                    continue   # never printed: needs no toolhead
                r = len(map_rows) + 1
                swatch(colour).grid(row=r, column=0, padx=(0, 6), pady=2)
                ttk.Label(map_frame, text=f"Colour {tool + 1}").grid(row=r, column=1, sticky="w")
                ttk.Label(map_frame, text="→", foreground=MUTED).grid(row=r, column=2, padx=8)
                number = suggested.get(tool, tool + 1)
                var = tk.StringVar(value=next((c for c in map_choices if slot_of(c) == number), map_choices[0]))
                ttk.Combobox(map_frame, textvariable=var, values=list(map_choices), state="readonly",
                             width=20).grid(row=r, column=3, sticky="w")
                held = swatch(by_slot[slot_of(var.get())].colour if slot_of(var.get()) in by_slot else "#888888")
                held.grid(row=r, column=4, padx=(6, 0))

                def changed(*_, var=var, held=held):
                    sl = by_slot.get(slot_of(var.get()))
                    if sl is not None:
                        try:
                            held.configure(bg=sl.colour)
                        except tk.TclError:
                            pass
                    check_mapping()
                var.trace_add("write", changed)
                map_rows.append((tool, var))
            check_mapping()

        def read_slots():
            if kind != "flashforge":
                return
            fill_in = ("Fill in the address, serial number and check code to see what's loaded; each colour then "
                       "goes to the closest one. (On OpenCreator firmware, only the address.)")
            if not host.get().strip():
                map_state.update(slots=[], why=fill_in)
                show_mapping()
                return
            conn = sendprint.Connection(kind, host.get().strip(), serial.get().strip(), check.get().strip())

            def read():
                return sendprint.flashforge_slots(sendprint.flashforge_detail(conn))

            def got(slots):
                map_state.update(slots=slots, why="" if slots else "The printer didn't say what's loaded.")
                if win.winfo_exists():
                    show_mapping()

            def failed(exc):
                map_state.update(slots=[], why=fill_in if isinstance(exc, sendprint.NeedsCodes) else
                                               f"Couldn't ask the printer what's loaded ({exc}). When sent, each "
                                               "colour goes to the closest one it reports.")
                if win.winfo_exists():
                    show_mapping()
            self.background(read, done=got, failed=failed)
        which.trace_add("write", show_mapping)
        read_slots()

        def watch():
            address = host.get().strip()
            if not address:
                status.configure(text="Type the printer's address first.", fg=FAIL_COLOUR)
                return
            try:
                camera.open_viewer(target, address)
            except (camera.CameraError, OSError) as exc:
                status.configure(text=f"✗ {exc}", fg=FAIL_COLOUR)
                return
            status.configure(text="The camera opens in your browser.", fg=MUTED)
        if camera.kind_for(target):
            ttk.Button(buttons, text="Camera", command=watch).pack(side="left", padx=(0, 24))

        def go():
            address = host.get().strip()
            if not address:
                status.configure(text="Type the printer's address first.", fg=FAIL_COLOUR)
                return
            entry = {"host": address}
            if kind == "flashforge":
                entry.update(serial=serial.get().strip(), check_code=check.get().strip())
            self.settings.setdefault("printer_hosts", {})[target.key] = entry
            save_settings(self.settings)
            self.camera_tick()
            conn = sendprint.Connection(kind, address, entry.get("serial", ""), entry.get("check_code", ""))
            starting = start.get() and not every.get()
            # the toolheads chosen above, for the one file shown; sending every file maps each by colour
            chosen = ({tool: slot_of(var.get()) for tool, var in map_rows}
                      if map_rows and not every.get() else None)
            send.configure(state="disabled")
            if every.get():
                jobs = [(i, None) for i in items]        # every plate of every file
            else:
                jobs = [(current(), int(plate.get() or 1))]

            def gcode_for(it) -> list:
                files = list(it.gcode)
                out = it.output
                # changed in the slicer and saved since its test slice: that g-code is out of date
                now = project_stamp(out)
                changed = it.sliced is not None and now is not None and now != it.sliced
                if files and all(Path(f).is_file() for f in files) and not changed:
                    return files   # kept from the test slice (unless swept away since)
                slicer = self.slicer_for_testing(target)
                if slicer is None:
                    raise sendprint.SendError("Sending needs a slicer that can slice from the command line "
                                              "(Flash Studio or OrcaSlicer).")
                say(f"{out.name} has changed since its test slice: slicing it again in {slicer.label}…" if changed
                    else f"Slicing {out.name} in {slicer.label}…")
                result = test_slice(slicer, out, keep=self.scratch("gcode"))
                if not result.ok:
                    raise sendprint.SendError(f"{out.name} didn't slice: {result.error}")
                it.gcode, it.sliced = list(result.gcode), now
                return it.gcode

            sent_names, notes = [], []

            def work():
                uploads, sent = [], None
                for it, number in jobs:
                    files = gcode_for(it)
                    numbers = [min(number, len(files))] if number else range(1, len(files) + 1)
                    uploads += [(it, n, files) for n in numbers]
                for index, (it, number, files) in enumerate(uploads, start=1):
                    out = it.output
                    name = out.stem + (f" - plate {number}" if len(files) > 1 else "") + ".gcode"
                    upload = self.scratch("send") / name
                    try:
                        shutil.copyfile(files[number - 1], upload)
                        colours, materials = sendprint.gcode_filaments(upload)
                        say("Starting the print…" if starting else
                            f"Sending {index} of {len(uploads)}: {name}…" if len(uploads) > 1 else "Sending…")
                        sent = sendprint.send(conn, upload, starting, colours, materials,
                                              **({"mapping": chosen} if chosen else {}))
                    finally:
                        scratch.remove(upload.parent)   # sent (or not): the copy isn't needed
                    sent_names.append(sent.file)
                    notes.extend(n for n in sent.notes if n not in notes)
                return sent

            def sent_all(sent):
                if len(sent_names) > 1:
                    text = (f"✓ Sent all {len(sent_names)} files to {target.label}, none started. "
                            f"Start each from the printer's screen.")
                elif sent.started:
                    watching = " Watch the start with Camera." if camera.kind_for(target) else ""
                    text = f"✓ Printing {sent.file} on {target.label}.{watching}"
                else:
                    text = f"✓ Sent {sent.file} to {target.label}. Start it from the printer's screen."
                if notes:
                    text += "\n⚠ " + "\n⚠ ".join(notes)
                say(text, OK_COLOUR if not notes else WARN_COLOUR)
                self.write(text.replace("\n", "\n  "))
                sending_over()
                self.after_send()   # then watch it in the printer tab

            def not_sent(exc):  # anything: say so, never leave the window stuck
                problem = str(exc) if isinstance(exc, sendprint.SendError) else pipeline.explain(exc)
                before = f" ({len(sent_names)} sent before it stopped)" if sent_names else ""
                say(f"✗ {problem}{before}", FAIL_COLOUR)
                sending_over()

            def sending_over():
                if send.winfo_exists():
                    send.configure(state="normal")

            self.background(work, done=sent_all, failed=not_sent)
        send.configure(command=go)
        win.bind("<Escape>", lambda e: win.destroy())
        self.send_vars = {"mapping": map_rows, "mapping_choices": map_choices, "mapping_note": map_note,
                          "host": host, "serial": serial, "check": check, "start": start, "plate": plate,
                          "send": go, "status": status, "watch": watch, "file": which,
                          "every": every}  # for tests

    # --- the printer's camera -----------------------------------------------

    def camera_wanted(self):
        """(target, kind, address) when the chosen printer's camera could be shown"""
        target = self.target()
        if not self.settings.get("show_camera", True) or target.key in (self.settings.get("camera_hidden") or []):
            return None
        kind = camera.kind_for(target)
        host = (self.settings.get("printer_hosts", {}).get(target.key) or {}).get("host", "")
        return (target, kind, host) if kind and host else None

    def camera_tick(self):
        """every 15 s, and when the printer changes: show the camera if the printer is on"""
        if self.cam_after is not None:
            self.root.after_cancel(self.cam_after)
        self.cam_after = self.root.after(15000, self.camera_tick)
        want = self.camera_wanted()
        if want is None:
            self.camera_available(None)
            return
        target, kind, host = want
        if self.cam_current == (target.key, host, kind) and (
                (self.cam_stream is not None and self.cam_stream.running)
                or (self.cam_app is not None and self.cam_app.running)
                or (kind == camera.WEBRTC and self.cam_app is None)):
            return   # already showing; a stream that stops is noticed by its own thread
        if self.cam_app is not None and self.cam_current == (target.key, host, kind):
            # its window went away without PlateShift closing it: the user closed it
            self.cam_closed_by_user = (target.key, host)
            self.cam_app = None
        if kind == camera.WEBRTC and self.cam_closed_by_user == (target.key, host):
            return

        def answered(up):
            if want != self.camera_wanted():
                return   # another printer or address since
            if up:
                self.heard[(target.key, host)] = time.time()
                self.camera_available(want)
            else:
                self.printer_silent(want)
        self.background(lambda: camera.online(kind, host), done=answered)

    def printer_silent(self, want):
        """an address is saved but the printer doesn't answer: the tab stays and says why"""
        target, _kind, host = want
        self.cam_want = None
        self.camera_show(None)
        self.screen_stop()
        self.cam_panel.pack_forget()
        self.describe_silence(target, host)
        if not self.silent_panel.winfo_manager():
            self.silent_panel.pack(side="left", anchor="n", fill="x", expand=True)
        if not self.printer_tab_shown():
            self.tabs.add(self.printer_page)

    def describe_silence(self, target, host: str):
        self.silent_title.configure(text=f"{camera.name(target)} isn't answering")
        heard = self.heard.get((target.key, host))
        if heard is None:
            last = "It hasn't answered since PlateShift opened."
        else:
            when = time.localtime(heard)
            same_day = time.localtime()[:3] == when[:3]
            last = "Last answer: " + (time.strftime("today %H:%M", when) if same_day
                                      else time.strftime("%d %b %H:%M", when)) + "."
        self.silent_text.configure(text=f"PlateShift asked {host} every 15 s and heard nothing back. {last}")

    def check_printer_again(self):
        self.cam_current = None
        self.camera_tick()

    def edit_printer(self, target):
        """where the printer is on the network, and (Flashforge) what it needs to let PlateShift in"""
        old = getattr(self, "printer_dialog", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        entry = dict((self.settings.get("printer_hosts") or {}).get(target.key) or {})
        if not entry.get("host") and sendprint.kind_for(target.vendor, target.key) == "flashforge":
            # flash studio may already know where the printer is, and its serial number and check code
            known = sendprint.flash_studio_match(target.label, sendprint.flash_studio_printers()) or {}
            entry = {k: v for k, v in (("host", known.get("host")), ("serial", known.get("serial")),
                                       ("check_code", known.get("check_code"))) if v} | entry
        win = self.printer_dialog = self.popup()
        win.title(f"{target.label}: network")
        win.transient(self.root)
        box = ttk.Frame(win, padding=14)
        box.pack(fill="both", expand=True)
        fields = [("host", "Address (IP or name)")]
        if sendprint.kind_for(target.vendor, target.key) == "flashforge":
            fields += [("serial", "Serial number"), ("check_code", "Check code")]
        win.vars = {}
        for row, (key, label) in enumerate(fields):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=3)
            var = win.vars[key] = tk.StringVar(value=entry.get(key, ""))
            ttk.Entry(box, textvariable=var, width=28).grid(row=row, column=1, sticky="w", padx=(10, 0), pady=3)

        win.problem = ttk.Label(box, foreground=FAIL_COLOUR, wraplength=self.px(360), justify="left")
        win.problem.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="w")

        def save():
            text = win.vars["host"].get().strip()
            try:
                host = camera.clean_host(text) if text else ""
            except camera.CameraError as exc:
                win.problem.configure(text=str(exc))
                return
            win.vars["host"].set(host)
            for key, var in win.vars.items():
                value = var.get().strip()
                if value:
                    entry[key] = value
                else:
                    entry.pop(key, None)
            hosts = self.settings.setdefault("printer_hosts", {})
            if entry.get("host"):
                hosts[target.key] = entry
            else:
                hosts.pop(target.key, None)
            save_settings(self.settings)
            win.destroy()
            if entry.get("host") and self.silent_panel.winfo_manager():
                self.describe_silence(target, entry["host"])
            self.check_printer_again()
        win.save = save
        buttons = ttk.Frame(box, padding=(0, 10, 0, 0))
        buttons.grid(row=len(fields), column=0, columnspan=2, sticky="e")
        self.primary_button(buttons, "Save", save).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right", padx=(0, 6))
        win.bind("<Return>", lambda e: save())
        win.bind("<Escape>", lambda e: win.destroy())

    # --- the printer's screen -----------------------------------------------

    def screen_start(self, target, host: str):
        """a Flashforge reports its status to anyone with its serial number and check code"""
        self.screen_stop()
        self.screen_for = (target.key, host)
        kind = sendprint.kind_for(target.vendor, target.key)
        if kind == "creality":
            # stock Creality firmware reports to anyone on the network: the address is enough
            self.screen_conn = sendprint.Connection("creality", host)
            self.screen_model = camera.name(target)
            self.screen.offline("Asking the printer…", self.screen_model)
            self.screen.frame.pack(side="left", anchor="n", padx=(16, 0), pady=(22, 0))
            self.screen_poll()
            return
        if kind != "flashforge":
            return
        saved = self.settings.get("printer_hosts", {}).get(target.key) or {}
        serial, check = saved.get("serial", ""), saved.get("check_code", "")
        if not (serial and check):
            known = sendprint.flash_studio_match(target.label, sendprint.flash_studio_printers())
            if known:
                serial, check = known["serial"], known["check_code"]
        conn = sendprint.Connection("flashforge", host, serial, check)
        if serial and check:
            self.screen_begin(target, conn)
            return
        # without them only the OpenCreator firmware answers

        def asked(custom):
            if custom and self.screen_for == (target.key, host) and self.screen_conn is None:
                self.screen_begin(target, conn)
                self.fit_window()
        self.background(lambda: sendprint.on_opencreator(conn), done=asked)

    def screen_begin(self, target, conn):
        self.screen_conn = conn
        self.screen_model = camera.name(target)
        self.screen.offline("Asking the printer…", self.screen_model)
        self.screen.frame.pack(side="left", anchor="n", padx=(16, 0), pady=(22, 0))
        self.screen_poll()

    def screen_stop(self):
        self.screen_conn = None
        self.screen_for = None
        self.screen_seen = None        # the last state, to tell when a print ends
        self.screen_thumb_job = None   # whose picture is shown
        self.screen.set_thumbnail(None)
        if self.screen_after is not None:
            self.root.after_cancel(self.screen_after)
            self.screen_after = None
        self.screen.frame.pack_forget()

    def screen_poll(self):
        """ask again every 3 s while it's shown"""
        conn = self.screen_conn
        if conn is None:
            return
        if self.screen_after is not None:
            self.root.after_cancel(self.screen_after)
        # every 3 s while you're watching; with the tab closed, every 10 s is enough to tell you
        self.screen_after = self.root.after(3000 if self.printer_tab_open() else 10000, self.screen_poll)
        shown_job = self.screen_thumb_job

        def work():
            if conn.kind == "creality":
                status = screen.Status.from_k1(sendprint.creality_status(conn), conn.host)
            else:
                status = screen.Status.from_detail(sendprint.flashforge_detail(conn))
            thumb = None
            if status.busy and status.thumb_url and status.job != shown_job:
                thumb = (status.job, sendprint.flashforge_thumbnail(status.thumb_url))
            return status, thumb

        # no reply, wrong check code...: say so, keep asking
        self.background(work, done=lambda found: self.screen_shown(found[0], conn, found[1]),
                        failed=lambda exc: self.screen_shown(str(exc) or type(exc).__name__, conn))

    def screen_clear(self):
        """OK on the printer's "finished" or "cancelled" message, from here: only once
        someone says the bed is clear, as the printer would ask"""
        conn = self.screen_conn
        if conn is None:
            return
        if not messagebox.askyesno(
                "Is the bed clear?",
                "This does what OK does on the printer's screen: the printer takes the bed as clear and "
                "is ready for the next print.\n\nCheck the camera first. A print sent and started on a bed "
                "that isn't clear prints into the old one.\n\nIs the bed clear?",
                icon="warning", parent=self.root):
            return

        self.background(lambda: sendprint.flashforge_clear(conn),
                        done=lambda _: self.screen_conn is conn and self.screen_poll(),
                        failed=lambda exc: self.screen_refused(conn, f"Not cleared: {exc}"))

    _ASK = {
        "pause": ("Pause the print?", "The printer stops where it is and waits. Resume it from here or from the "
                                      "printer's screen.", "question"),
        "resume": ("Resume the print?", "Check nothing has come loose on the bed first: the printer carries on "
                                        "from where it paused.", "question"),
        "cancel": ("Cancel the print?", "The print stops for good and can't be resumed. What's printed so far "
                                        "stays on the bed.", "warning"),
    }

    def screen_action(self, action: str):
        """the light, or pause, resume or cancel: those three only once you've said yes"""
        conn = self.screen_conn
        if conn is None:
            return
        if action in self._ASK:
            title, text, icon = self._ASK[action]
            job = getattr(self, "screen_job", "")
            if not messagebox.askyesno(title, (f"{job}\n\n" if job else "") + text, icon=icon, parent=self.root):
                return

        def work():
            if conn.kind == "creality":
                sendprint.creality_set(conn, **{"light_on": {"lightSw": 1}, "light_off": {"lightSw": 0},
                                                "pause": {"pause": 1}, "resume": {"pause": 0},
                                                "cancel": {"stop": 1}}[action])
            elif action in ("light_on", "light_off"):
                sendprint.flashforge_light(conn, action == "light_on")
            else:
                sendprint.flashforge_job(conn, action)

        # refused or no reply: say so on the screen
        self.background(work, done=lambda _: self.screen_conn is conn and self.screen_poll(),
                        failed=lambda exc: self.screen_refused(conn, f"Not done: {exc}"))

    def screen_refused(self, conn, text: str):
        """the printer said no, or didn't answer: say so on its screen"""
        if self.screen_conn is conn:
            self.screen.offline(text, self.screen_model)

    def screen_shown(self, status, conn, thumb=None):
        """a reply for the printer still shown: draw it, make room for it, and say when a print ends"""
        if self.screen_conn is not conn:
            return
        if thumb is not None:
            self.screen_thumb_job = thumb[0]
            self.screen.set_thumbnail(thumb[1])
        if isinstance(status, str):
            self.screen_status = None
            self.screen.offline(status, self.screen_model)
        else:
            self.screen_status = status
            self.screen_told(status, conn)
            self.screen.show(status)
        self.fit_window()

    def screen_told(self, status, conn):
        """a desktop notification when a print finishes, is cancelled or stops with an error"""
        last = getattr(self, "screen_seen", None)
        seen = last[1] if last and last[0] is conn else None   # another printer: nothing seen yet
        now = (status.raw, status.error)
        if status.busy and status.job:
            self.screen_job = status.job
        self.screen_seen = (conn, now)
        if seen is None or seen == now or not self.settings.get("notify_prints", True):
            return   # the first look isn't news, nor is the same state again
        printer, job = getattr(self, "screen_model", "") or "The printer", getattr(self, "screen_job", "")
        if status.error and status.error != seen[1]:
            notify.show(f"{printer}: {status.error}", f"{status.error_text}. "
                        + ("It needs someone at the printer." if status.needs_someone
                           else "Slice it again, then press OK on the printer."))
        elif status.raw == "completed" and seen[0] != "completed":
            notify.show(f"Print finished on the {printer}", job or "The print is done.")
        elif status.raw in ("cancel", "canceled", "cancelled") and seen[0] not in ("cancel", "canceled", "cancelled"):
            notify.show(f"Print cancelled on the {printer}", job or "The print was cancelled.")

    @staticmethod
    def grown(height: int, top: int, room: int, need: int, screen_height: int) -> tuple[int, int]:
        """the window's height and top once it's tall enough for a panel needing `need`
        beside a log with `room`: never shrunk, never past the screen (80 for the taskbar
        and title bar), moved up rather than running off the bottom"""
        usable = screen_height - 80
        extra = need - room
        if extra <= 0:
            return height, top
        height = min(height + extra, usable)
        if top + height > usable:
            top = max(0, usable - height)
        return height, top

    @staticmethod
    def min_size(want_width: int, want_height: int, screen_width: int, screen_height: int,
                 floor: tuple[int, int] = (800, 600)) -> tuple[int, int]:
        """the smallest the window may go: what its contents ask for, within the screen
        (40 and 80 for the window's edges, title bar and taskbar), and never below the floor,
        800 x 600 at 100%"""
        return (max(floor[0], min(want_width, screen_width - 40)),
                max(floor[1], min(want_height, screen_height - 80)))

    def fit_window(self):
        """the window can't be made smaller than its contents need, and grows when they need
        more (the printer tab, the colour panel, a print's progress), staying on the screen"""
        root = self.root
        root.update_idletasks()
        # the screen it's on, which may be smaller than the main one
        left, top_edge, right, bottom = monitor_box(root)
        min_width, min_height = self.min_size(root.winfo_reqwidth(), root.winfo_reqheight(),
                                              right - left, bottom - top_edge, self.min_floor)
        root.minsize(min_width, min_height)
        if root.state() != "normal":
            return   # maximised or full screen: the user's choice
        # on a screen left of or above the main one Tk gives +-1500+100: the + is only a
        # separator, and a place written back as -1500 would count from the right edge
        match = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", root.geometry())
        if not match:
            return
        width, height, x, top = (int(match.group(i)) for i in range(1, 5))
        new_height, new_top = self.grown(height, top - top_edge, height, min_height, bottom - top_edge)
        new_top += top_edge
        new_width = max(width, min_width)
        if (new_width, new_height, new_top) != (width, height, top):
            root.geometry(f"{new_width}x{new_height}+{x}+{new_top}")

    def camera_app(self, target, host):
        """a K1's camera: the browser's app window, docked in the panel on Windows,
        otherwise beside PlateShift; the browser button if there's no such browser"""
        browser = camera.app_browser()
        if browser is None:
            self.cam_view.configure(text="This printer's camera plays in your browser.")
            self.cam_button.pack(pady=(6, 0))
            return
        self.cam_button.pack_forget()
        try:
            page = camera.write_page(target, host, compact=True)
        except (camera.CameraError, OSError) as exc:
            self.cam_view.configure(text=str(exc))
            return
        self.root.update_idletasks()
        w, h = camera.WIDE_FULL
        if dock.AVAILABLE:
            self.cam_view.pack_forget()
            self.cam_host.pack(pady=(4, 0), after=self.cam_caption)
            self.root.update_idletasks()
            x, y = self.cam_host.winfo_rootx(), self.cam_host.winfo_rooty()
        else:
            self.cam_view.configure(text="The camera is in its own window beside PlateShift.")
            x, y = self.root.winfo_rootx() + self.root.winfo_width() + 8, self.root.winfo_rooty()
        app = self.cam_app = camera.AppWindow(browser, page, x, y, w, h + 40, docking=dock.AVAILABLE).start()
        if not dock.AVAILABLE:
            return
        title, parent = camera.window_title(target), self.cam_host.winfo_id()

        def work():
            hwnd = dock.wait_for_window(title, 20, stopped=lambda: self.cam_app is not app)
            return hwnd if hwnd and self.cam_app is app and dock.embed(hwnd, parent) else None

        def done(hwnd):
            if self.cam_app is not app:
                return
            if hwnd:
                self.cam_hwnd = hwnd
            else:   # it stays a window of its own, beside PlateShift
                self.camera_undocked()

        self.background(work, done=done)

    def camera_undocked(self):
        self.cam_host.pack_forget()
        self.cam_view.pack(pady=(4, 0), after=self.cam_caption)
        self.cam_view.configure(text="The camera is in its own window beside PlateShift.")

    def camera_refit(self):
        hwnd, parent = self.cam_hwnd, self.cam_host.winfo_id()
        if hwnd and dock.alive(hwnd):
            self.background(lambda: dock.fit(hwnd, parent), failed=_ignore)

    def camera_close_app(self):
        app, self.cam_app, self.cam_hwnd = self.cam_app, None, None
        if app is not None:
            self.background(app.close, failed=_ignore)

    def quit(self):
        """closing PlateShift closes its camera window too, and stops a run part way: a test
        slice would otherwise carry on in the background with nobody to see it"""
        stop, worker = getattr(self, "stop", None), getattr(self, "run_thread", None)
        if self.busy and stop is not None and worker is not None:
            stop.set()
            worker.join(timeout=5)
        self.screen_conn = None
        if self.cam_stream is not None:
            self.cam_stream.stop()
        app = self.cam_app
        if app is not None:
            app.close()
        self.clear_scratch()
        self.root.destroy()

    def camera_frame(self, ppm: bytes):
        try:
            if self.cam_zoom == 1:
                self.cam_image.configure(width=0, height=0, data=ppm, format="PPM")
            else:   # a screen at 200% or more: each pixel doubled, still sharp
                frame = tk.PhotoImage(data=ppm, format="PPM")
                self.cam_image.configure(width=0, height=0)
                self.cam_image.blank()
                self.cam_image.tk.call(self.cam_image, "copy", frame, "-zoom", self.cam_zoom, self.cam_zoom)
            self.cam_view.configure(text="")
        except tk.TclError:
            pass   # a damaged frame; the next one will do

    def camera_lost(self, reason: str):
        self.cam_stream = None
        self.cam_view.configure(text="No picture. If Flash Studio or the phone app is showing the camera, "
                                     "close it there." if reason else "Camera stopped.")
        self.cam_image.blank()

    def camera_in_browser(self):
        want = self.camera_wanted()
        if want:
            try:
                camera.open_viewer(want[0], want[2])
            except (camera.CameraError, OSError) as exc:
                self.write(f"✗ {exc}", "fail")
