# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Creator 5 or 5 Pro running the OpenCreator firmware.

It replaces Flashforge's own network service (port 8898) with Moonraker (port 7125),
which needs no serial number or check code. Its status is put into the form of a
Flashforge /detail reply, so the rest of PlateShift needn't know which firmware the
printer runs.

Which toolhead prints which colour is kept on the printer: T0-T3 in the g-code each
go to a lane (extruder0-3, one per toolhead), changed with SET_MAP. It stays as set
until it's changed again, so a print started from here always sets it first."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from .sendprint import UPLOAD_TIMEOUT, SendError, _multipart, _request, safe_name

PORT = 7125
TIMEOUT = 10
COMMAND_TIMEOUT = 60    # a command waits for the one the printer is on
TOOLS = 4
LANES = [f"extruder{i}" for i in range(TOOLS)]
_WANTED = ["webhooks", "print_stats", "virtual_sdcard", "idle_timeout", "gcode_move", "heater_bed",
           "heater_generic chamber_heater", "led chamber_led", "fan_generic fanM106", "fan_generic chamber_fan",
           "gcode_button frontDoor", "gcode_button topDoor", "AFC",
           *(f"AFC_lane {lane}" for lane in LANES), "extruder", "extruder1", "extruder2", "extruder3"]
_STATES = {"standby": "ready", "complete": "completed"}   # the others are named as Flashforge does


def _call(host: str, method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT):
    """one Moonraker request; its result"""
    data = b"" if body is None else json.dumps(body).encode()
    code, reply = _request(host, PORT, method, path, {"Content-Type": "application/json"}, data, timeout)
    return _result(code, reply)


def _result(code: int, reply: bytes):
    try:
        found = json.loads(reply.decode("utf-8", "replace") or "{}")
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise SendError(f"The printer sent a reply PlateShift can't read (HTTP {code}).")
    error = found.get("error")
    if error or code >= 400:
        message = error.get("message") if isinstance(error, dict) else error
        raise SendError(f"The printer said: {message or f'HTTP {code}'}")
    return found.get("result", found)   # an upload's reply has no "result" around it


def answers(host: str) -> bool:
    """whether the printer at this address runs OpenCreator"""
    try:
        info = _call(host, "GET", "/server/info", timeout=2)
    except SendError:
        return False
    parts = info.get("components") if isinstance(info, dict) else None
    return any(str(part).startswith("opencreator") for part in parts or [])


# --- status --------------------------------------------------------------------

def _query(host: str) -> dict:
    found = _call(host, "GET", "/printer/objects/query?" + "&".join(quote(name) for name in _WANTED))
    status = found.get("status") if isinstance(found, dict) else None
    if not isinstance(status, dict):
        raise SendError("The printer sent a reply PlateShift can't read.")
    return status


_files: dict[str, tuple[tuple, dict]] = {}   # host -> the file last asked about, and its details


def _file(host: str, status: dict) -> dict:
    """what Moonraker knows of the file being printed, asked for once"""
    name = str((status.get("print_stats") or {}).get("filename") or "")
    if not name:
        return {}
    key = (name, (status.get("virtual_sdcard") or {}).get("file_size"))
    if _files.get(host, (None, {}))[0] != key:
        try:
            found = _call(host, "GET", "/server/files/metadata?" + urlencode({"filename": name}))
        except SendError:
            return {}   # still being read, perhaps: asked for again next time
        _files[host] = (key, found if isinstance(found, dict) else {})
    return _files[host][1]


def _stopped(message) -> dict:
    return {"model": "Creator 5", "status": "error",
            "errorMessage": " ".join(str(message or "").split()) or "The printer's firmware has stopped"}


def detail(host: str) -> dict:
    """the printer's status, in the form of a Flashforge /detail reply"""
    try:
        status = _query(host)
    except SendError:
        info = _call(host, "GET", "/printer/info")   # not reachable either: that's the problem to report
        if isinstance(info, dict) and info.get("state") not in (None, "ready"):
            return _stopped(info.get("state_message"))
        raise
    return detail_from(status, host, _file(host, status))


def detail_from(status: dict, host: str, file: dict) -> dict:
    def part(name: str) -> dict:
        found = status.get(name)
        return found if isinstance(found, dict) else {}

    hooks, stats = part("webhooks"), part("print_stats")
    if hooks.get("state") not in (None, "ready"):
        return _stopped(hooks.get("state_message"))
    state = str(stats.get("state") or "standby")
    name = str(stats.get("filename") or "")
    progress = float(part("virtual_sdcard").get("progress") or 0)
    nozzles = [part("extruder" + (str(i) if i else "")) for i in range(TOOLS)]
    lanes = [part(f"AFC_lane {lane}") for lane in LANES]
    info = stats.get("info") or {}
    light = (part("led chamber_led").get("color_data") or [None])[0]
    doors = [part(f"gcode_button {door}").get("state") for door in ("frontDoor", "topDoor")]
    offset = part("gcode_move").get("homing_origin") or []
    found = {
        "model": "Creator 5 Pro" if part("heater_generic chamber_heater") else "Creator 5",
        "status": _STATES.get(state, state),
        "nozzleTemps": [n.get("temperature") for n in nozzles],
        "nozzleTargetTemps": [n.get("target") for n in nozzles],
        "platTemp": part("heater_bed").get("temperature"), "platTargetTemp": part("heater_bed").get("target"),
        "matlStationInfo": {
            "currentSlot": next((i for i, lane in enumerate(lanes, start=1) if lane.get("tool_loaded")), 0),
            "slotInfos": [{"slotId": i, "materialName": lane.get("material") or "",
                           "materialColor": lane.get("color") or "",
                           "hasFilament": bool(lane.get("load") or lane.get("prep") or lane.get("tool_loaded"))}
                          for i, lane in enumerate(lanes, start=1)]},
        "printFileName": name.rsplit("/", 1)[-1], "printProgress": progress,
        "printLayer": info.get("current_layer"),
        "targetPrintLayer": info.get("total_layer") or file.get("layer_count"),
        "estimatedTime": _left(file.get("estimated_time"), float(stats.get("print_duration") or 0), progress),
        "estimatedRightWeight": float(file.get("filament_weight_total") or 0) * (1 - progress),
        "printFileThumbUrl": _picture(host, name, file),
        "coolingFanSpeed": _percent(part("fan_generic fanM106").get("speed")),
        "chamberFanSpeed": _percent(part("fan_generic chamber_fan").get("speed")),
        "printSpeedAdjust": _percent(part("gcode_move").get("speed_factor")),
        "zAxisCompensation": offset[2] if len(offset) > 2 else None,
    }
    if part("heater_generic chamber_heater"):
        chamber = part("heater_generic chamber_heater")
        found.update(chamberTemp=chamber.get("temperature"), chamberTargetTemp=chamber.get("target"))
    if light:
        found["lightStatus"] = "open" if any(light) else "close"
    if any(doors):
        found["doorStatus"] = "open" if "RELEASED" in doors else "close"
    if state == "error":
        found["errorMessage"] = " ".join(str(stats.get("message") or "The print stopped with an error").split())
    return found


def _percent(value) -> int | None:
    return None if value is None else round(float(value) * 100)


def _left(estimate, elapsed: float, progress: float) -> int | None:
    """seconds to go: the slicer's estimate, or the rate so far once that has run out"""
    if estimate and estimate > elapsed:
        return round(estimate - elapsed)
    return round(elapsed / progress - elapsed) if progress > 0.02 else None


def _picture(host: str, name: str, file: dict) -> str:
    pictures = [p for p in file.get("thumbnails") or [] if isinstance(p, dict) and p.get("relative_path")]
    if not pictures:
        return ""
    biggest = max(pictures, key=lambda p: p.get("width") or 0)["relative_path"]
    folder = name.rpartition("/")[0]
    return f"http://{host}:{PORT}/server/files/gcodes/" + quote(f"{folder}/{biggest}" if folder else biggest)


# --- its buttons -----------------------------------------------------------------

def _script(host: str, *lines: str) -> None:
    _call(host, "POST", "/printer/gcode/script", {"script": "\n".join(lines)}, COMMAND_TIMEOUT)


def light(host: str, on: bool) -> None:
    _script(host, f"SET_LED LED=chamber_led WHITE={int(on)}")


def job(host: str, action: str) -> None:
    """pause, resume or cancel"""
    _call(host, "POST", f"/printer/print/{action}", {}, COMMAND_TIMEOUT)


def clear(host: str) -> None:
    """put a finished or cancelled print away"""
    _script(host, "SDCARD_RESET_FILE")


# --- sending -----------------------------------------------------------------------

def file_name(name: str) -> str:
    """; and # start a comment in g-code, and quotes end the name"""
    return re.sub(r"[;#'\"]", "_", safe_name(name))


def upload(host: str, gcode: Path) -> str:
    """upload, and return the name the printer stores it under"""
    name = file_name(Path(gcode).name)
    body, content_type = _multipart("file", name, gcode, {"root": "gcodes"})
    code, reply = _request(host, PORT, "POST", "/server/files/upload", {"Content-Type": content_type}, body,
                           UPLOAD_TIMEOUT)
    _result(code, reply)
    return name


def _busy(status: dict) -> str:
    """why a print can't be started (or the mapping changed) now, or nothing"""
    def part(name: str) -> dict:
        return status.get(name) or {}
    if part("webhooks").get("state") not in (None, "ready"):
        return "the printer's firmware has stopped"
    if part("print_stats").get("state") in ("printing", "paused"):
        return "the printer is busy with another print"
    if part("idle_timeout").get("state") == "Printing":
        return "the printer is busy"
    if part("AFC").get("error_state"):
        return "the printer's filament system reports an error, to be cleared on the printer first"
    return ""


def _tool_of(gcode: Path, filament: int) -> int:
    """the tool number the g-code prints a filament with: the same number, unless the
    slicer put it on another toolhead (orca's filament_nozzle_map)"""
    with open(gcode, "rb") as fh:
        head = fh.read(200_000)
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 400_000))
        text = (head + b"\n" + fh.read()).decode("utf-8", "replace").replace("\r\n", "\n")
    listed = re.findall(r"^; filament_nozzle_map = ([\d, ]+)$", text, re.MULTILINE)
    tools = [int(n) for n in listed[-1].split(",") if n.strip()] if listed else []
    return tools[filament] if filament < len(tools) else filament


def _set_mapping(host: str, wanted: dict[int, int]) -> None:
    """tool in the g-code -> toolhead (from 1), checked afterwards: SET_MAP only logs a refusal"""
    _script(host, *(f"SET_MAP LANE={LANES[head - 1]} MAP=T{tool}" for tool, head in wanted.items()))
    now = _query(host)
    for tool, head in wanted.items():
        if f"T{tool}" not in ((now.get(f"AFC_lane {LANES[head - 1]}") or {}).get("map") or []):
            raise SendError(f"The file was sent but wasn't started: the printer didn't take toolhead {head} "
                            f"for T{tool}. Set the colours and start it on the printer.")


def send(host: str, gcode: Path, start: bool, heads: dict[int, int], chosen: bool) -> tuple[str, list[str]]:
    """upload gcode, set which toolhead prints which of its filaments and start it if asked.
    heads: g-code filament (from 0) -> toolhead (from 1). chosen: someone picked them for this file
    (when only sending, the printer's mapping is left alone otherwise). (stored name, notes)"""
    wanted: dict[int, int] = {}
    for filament, head in heads.items():
        tool = _tool_of(gcode, filament)
        if not (0 <= tool < TOOLS and 1 <= head <= TOOLS):
            raise SendError(f"Filament {filament + 1} has no toolhead to print from: this printer has {TOOLS}.")
        if head in wanted.values() and wanted.get(tool) != head:
            raise SendError(f"Two of the print's colours go to toolhead {head}. Give each its own.")
        wanted[tool] = head
    busy = _busy(_query(host))
    if start and busy:
        raise SendError(f"Not sent: {busy}.")
    name = upload(host, gcode)
    notes = []
    if wanted and (start or chosen) and not busy:
        _set_mapping(host, wanted)
        if not start:
            notes.append("the printer keeps this colour mapping until it's changed, so start this file next")
    elif len(wanted) > 1:
        notes.append((f"{busy}, so its colour mapping wasn't changed" if busy and chosen
                      else "check the colour mapping on the printer before you start it"))
    if start:
        _call(host, "POST", "/printer/print/start?" + urlencode({"filename": name}, quote_via=quote), {},
              COMMAND_TIMEOUT)
    return name, notes
