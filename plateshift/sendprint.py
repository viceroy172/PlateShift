# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send sliced G-code to a printer on your network, and optionally start it.

Flashforge (Creator 5, AD5X, Adventurer 5M): the printer's local HTTP API on port
8898, with its serial number and check code, or, on a Creator 5 running the
OpenCreator firmware, Moonraker (opencreator.py). Creality on stock firmware (K1, K2,
SparkX…): an HTTP upload, then a start command over its websocket on port 9999.
Both follow what OrcaSlicer does (src/slic3r/Utils/Flashforge.cpp, CrealityPrint.cpp).
"""

from __future__ import annotations

import base64
import http.client
import itertools
import json
import os
import re
import socket
import struct
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .slicers import CAN_TEST

TIMEOUT = 10          # seconds to wait for a reply
UPLOAD_TIMEOUT = 300  # big files on slow wifi


class SendError(Exception):
    """a problem talking to the printer, said plainly"""


class NeedsCodes(SendError):
    """Flashforge's own firmware, without the serial number and check code it asks for"""


@dataclass
class Connection:
    kind: str              # "flashforge" or "creality"
    host: str
    serial: str = ""       # flashforge only
    check_code: str = ""   # flashforge only


# printers whose network connection hasn't been tried yet, so sending isn't offered
UNTRIED = frozenset({"a5", "g4", "g4pro", "g3u"})


def kind_for(vendor: str, key: str = "") -> str | None:
    """which protocol a printer brand speaks, or None if sending isn't supported"""
    if key in UNTRIED:
        return None
    return {"Flashforge": "flashforge", "Creality": "creality"}.get(vendor)


def offered(target) -> bool:
    """whether a print can be sent to this printer: PlateShift speaks its protocol, and a
    slicer with its profiles can slice in the background, which sending needs first"""
    return kind_for(target.vendor, target.key) is not None and any(s in CAN_TEST for s in target.slicers)


def _host(host: str) -> str:
    host = host.strip()
    host = re.sub(r"^[a-z]+://", "", host, flags=re.IGNORECASE)
    return host.split("/")[0].split(":")[0]


# --- plain http, without extra libraries ------------------------------------

CHUNK = 65536   # a file goes to the printer this much at a time


@dataclass
class _Upload:
    """a multipart body: its opening, the file (read a piece at a time) and its close"""
    head: bytes
    path: Path
    tail: bytes

    def __len__(self) -> int:
        return len(self.head) + self.path.stat().st_size + len(self.tail)

    def __iter__(self):
        yield self.head
        with open(self.path, "rb") as f:
            while piece := f.read(CHUNK):
                yield piece
        yield self.tail


def _request(host: str, port: int, method: str, path: str, headers: dict[str, str], body: bytes | _Upload,
             timeout: float) -> tuple[int, bytes]:
    """send one request; (status, reply). an _Upload body goes out a piece at a time"""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest(method, path, skip_accept_encoding=True)
        for key, value in {"Connection": "close", "Content-Length": str(len(body)), **headers}.items():
            conn.putheader(key, value)
        conn.endheaders()
        for piece in (body if isinstance(body, _Upload) else [body]):
            if piece:
                conn.send(piece)
        reply = conn.getresponse()
        return reply.status, reply.read()
    except TimeoutError:
        raise SendError(f"The printer at {host} didn't answer in time. Is it switched on?") from None
    except http.client.HTTPException as exc:
        raise SendError(f"The printer at {host} gave an answer PlateShift couldn't read "
                        f"({type(exc).__name__}). Is that the printer's address?") from None
    except OSError as exc:
        raise SendError(f"Couldn't reach the printer at {host} ({exc.strerror or exc}). "
                        "Check its address and that it's on the same network.") from None
    finally:
        conn.close()


def _multipart(field_name: str, filename: str, gcode: Path, fields: dict[str, str] | None = None):
    """(body, content type) with the file streamed from disk"""
    boundary = f"----PlateShift{uuid.uuid4().hex}"
    parts = []
    for name, value in (fields or {}).items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
    return (_Upload(b"".join(parts), Path(gcode), f"\r\n--{boundary}--\r\n".encode()),
            f"multipart/form-data; boundary={boundary}")


# --- flashforge --------------------------------------------------------------

FLASHFORGE_PORT = 8898

# which firmware each address answered with, so it's asked once
_opencreator: dict[str, bool] = {}


def forget_firmware() -> None:
    _opencreator.clear()


def on_opencreator(conn: Connection) -> bool:
    """whether a Flashforge printer runs the OpenCreator firmware (asks the printer the first time)"""
    from . import opencreator
    host = _host(conn.host)
    if host not in _opencreator:
        _opencreator[host] = opencreator.answers(host)
    return _opencreator[host]


def _on_either(conn: Connection, stock, custom):
    """stock() on Flashforge's firmware, custom(host) on OpenCreator. after a problem the firmware
    is asked again: the printer may have been off, or had its firmware changed"""
    host = _host(conn.host)
    try:
        if on_opencreator(conn):
            return custom(host)
        if not (conn.serial and conn.check_code):
            raise NeedsCodes("Flashforge printers need their serial number and check code, from the printer's "
                             "screen (Settings → Network, LAN mode).")
        return stock()
    except SendError:
        _opencreator.pop(host, None)
        raise


def safe_name(name: str, local_api: bool = True) -> str:
    """the name the printer stores: no <>[]:/\\|?*\" or control characters"""
    base = Path(name).name or "print.gcode"
    return "".join(c if (c.isalnum() and c.isascii()) or c in "._-" or
                   (local_api and ord(c) >= 0x20 and c not in '<>[]:/\\|?*"') else "_" for c in base)


def _flashforge_reply(code: int, data: bytes) -> dict:
    try:
        reply = json.loads(data.decode("utf-8", "replace") or "{}")
    except ValueError:
        raise SendError(f"The printer sent a reply PlateShift can't read (HTTP {code}).") from None
    if not isinstance(reply, dict):
        raise SendError("The printer sent a reply PlateShift can't read.")
    result = reply.get("code", reply.get("err", 0))
    try:
        result = int(result)  # type: ignore[arg-type]  # None and the like: caught below
    except (TypeError, ValueError):
        result = 0
    if result != 0:
        message = reply.get("message") or reply.get("msg") or f"error {result}"
        if "param" in str(message).lower():
            message = f"{message}. Check the serial number and check code"
        raise SendError(f"The printer said: {message}")
    return reply


def flashforge_detail(conn: Connection) -> dict:
    """the printer's status, including what's loaded in each slot"""
    from . import opencreator
    return _on_either(conn, lambda: _stock_detail(conn), opencreator.detail)


def _stock_detail(conn: Connection) -> dict:
    body = json.dumps({"serialNumber": conn.serial, "checkCode": conn.check_code}).encode()
    code, data = _request(_host(conn.host), FLASHFORGE_PORT, "POST", "/detail",
                          {"Content-Type": "application/json"}, body, TIMEOUT)
    reply = _flashforge_reply(code, data)
    return reply.get("detail", reply)


def flashforge_control(conn: Connection, cmd: str, args: dict) -> dict:
    """one of the printer's control commands"""
    body = json.dumps({"serialNumber": conn.serial, "checkCode": conn.check_code,
                       "payload": {"cmd": cmd, "args": args}}).encode()
    code, data = _request(_host(conn.host), FLASHFORGE_PORT, "POST", "/control",
                          {"Content-Type": "application/json"}, body, TIMEOUT)
    return _flashforge_reply(code, data)


def flashforge_light(conn: Connection, on: bool) -> None:
    from . import opencreator
    _on_either(conn, lambda: flashforge_control(conn, "lightControl_cmd", {"status": "open" if on else "close"}),
               lambda host: opencreator.light(host, on))


_JOB = {"pause": "pause", "resume": "continue", "cancel": "cancel"}


def flashforge_job(conn: Connection, action: str) -> None:
    """pause, resume or cancel the print under way"""
    if action not in _JOB:
        raise ValueError(f"unknown job action {action!r}")
    from . import opencreator
    _on_either(conn, lambda: flashforge_control(conn, "jobCtl_cmd", {"jobID": "", "action": _JOB[action]}),
               lambda host: opencreator.job(host, action))


def flashforge_thumbnail(url: str) -> bytes | None:
    """the picture of the job the printer is on (its printFileThumbUrl), or None"""
    match = re.match(r"http://([^/:]+)(?::(\d+))?(/[^\s]*)$", url or "")
    if not match:
        return None
    try:
        code, data = _request(match.group(1), int(match.group(2) or 80), "GET", match.group(3), {}, b"", TIMEOUT)
    except (SendError, OSError, ValueError):
        return None
    return data if code == 200 and data.startswith(b"\x89PNG\r\n\x1a\n") else None


def flashforge_clear(conn: Connection) -> None:
    """what pressing OK on the printer's "print finished" or "cancelled" message does:
    the printer takes the bed as clear and is ready for the next print"""
    from . import opencreator
    _on_either(conn, lambda: flashforge_control(conn, "stateCtrl_cmd", {"action": "setClearPlatform"}),
               opencreator.clear)


@dataclass
class Slot:
    slot: int
    material: str = ""
    colour: str = ""
    loaded: bool = True


def flashforge_slots(detail: dict) -> list[Slot]:
    """the slots (or toolheads) the printer reports, read leniently as orca does"""
    station = detail.get("matlStationInfo") or detail.get("MatlStationInfo") or {}
    infos = station.get("slotInfos") or station.get("SlotInfos") or []
    slots = []
    for i, info in enumerate(infos, start=1):
        if not isinstance(info, dict):
            continue
        try:
            number = int(info.get("slotId", i))
        except (TypeError, ValueError):
            number = i
        loaded = str(info.get("hasFilament", 1)) not in ("0", "False", "false")
        slots.append(Slot(number, str(info.get("materialName") or ""), str(info.get("materialColor") or ""), loaded))
    return slots


# a Flashforge waiting for OK on its screen after the last print takes no new file
WAITING = {"completed": "finished", "cancel": "cancelled", "canceled": "cancelled", "cancelled": "cancelled"}


# two filament colours this far apart (CIE76 in Lab) look clearly different: yellow and red are
# about 60 apart, two makers' yellows under 15
POOR_MATCH = 30.0


def _lab(colour: str):
    from .colour import srgb_to_lab
    text = (colour or "").strip().lstrip("#")
    if len(text) < 6:
        return None
    try:
        return srgb_to_lab((int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)))
    except ValueError:
        return None


def _difference(a: str, b: str) -> float:
    from .colour import delta_e76
    la, lb = _lab(a), _lab(b)
    return delta_e76(la, lb) if la is not None and lb is not None else POOR_MATCH * 4


def poor_match(wanted: str, loaded: str) -> bool:
    """the filament loaded looks clearly different from the colour the print wants"""
    return _difference(wanted, loaded) > POOR_MATCH


def suggest_slots(tool_colours: list[str], slots: list, used: list[bool] | None = None) -> dict[int, int]:
    """g-code filament (from 0) -> the printer's slot (from 1) whose loaded colour is closest, each
    slot used once while there are enough; equally good, the same number. filaments the print never
    uses, and empty slots, are left out"""
    tools = [t for t in range(len(tool_colours)) if not used or (t < len(used) and used[t])]
    loaded = [s for s in slots if s.loaded]
    if not tools or not loaded:
        return {}

    def cost(tool: int, slot) -> float:
        return _difference(tool_colours[tool], slot.colour) + 0.001 * abs(tool + 1 - slot.slot)
    if len(tools) <= len(loaded) <= 8:
        best = min(itertools.permutations(loaded, len(tools)),
                   key=lambda chosen: sum(cost(t, s) for t, s in zip(tools, chosen)))
        return {t: s.slot for t, s in zip(tools, best)}
    found = {}
    for t in tools:     # more filaments than slots: each to its nearest, shared
        found[t] = min(loaded, key=lambda slot: cost(t, slot)).slot   # noqa: B023  (used at once)
    return found


@dataclass
class Mapping:
    tool: int          # the g-code's filament, from 0
    slot: int          # the printer's slot, from 1
    material: str
    tool_colour: str
    slot_colour: str


def flashforge_upload(conn: Connection, gcode: Path, start: bool, mappings: Sequence[Mapping] = (),
                      leveling: bool = False, progress=None) -> None:
    gcode = Path(gcode)
    listed = [{"toolId": m.tool, "slotId": m.slot, "materialName": m.material,
               "toolMaterialColor": m.tool_colour, "slotMaterialColor": m.slot_colour} for m in mappings]
    body, content_type = _multipart("gcodeFile", safe_name(gcode.name), gcode)
    headers = {
        "Content-Type": content_type,
        "serialNumber": conn.serial, "checkCode": conn.check_code, "fileSize": str(gcode.stat().st_size),
        "printNow": "true" if start else "false", "levelingBeforePrint": "true" if leveling else "false",
        "flowCalibration": "false", "firstLayerInspection": "false", "timeLapseVideo": "false",
        "useMatlStation": "true" if listed else "false", "gcodeToolCnt": str(len(listed)),
        "materialMappings": base64.b64encode(json.dumps(listed).encode()).decode(),
    }
    code, data = _request(_host(conn.host), FLASHFORGE_PORT, "POST", "/uploadGcode", headers, body, UPLOAD_TIMEOUT)
    _flashforge_reply(code, data)


# --- creality (stock firmware) -----------------------------------------------

CREALITY_WS_PORT = 9999
# where stock k1-family firmware keeps g-code; others use /mnt/UDISK
_USR_DATA_MODELS = {"K1", "K1 Max", "K1C", "K1 SE", "K1_CFS-C", "K1 Max_CFS-C", "K1C_CFS-C", "K1 SE_CFS-C",
                    "F001", "F002", "F003", "F004", "F005", "F016"}


def creality_info(conn: Connection) -> dict:
    code, data = _request(_host(conn.host), 80, "GET", "/info", {}, b"", TIMEOUT)
    try:
        return json.loads(data.decode("utf-8", "replace") or "{}")
    except ValueError:
        return {}


def creality_upload(conn: Connection, gcode: Path) -> str:
    """upload, and return the name the printer stores it under"""
    gcode = Path(gcode)
    name = safe_name(gcode.name, local_api=False)
    body, content_type = _multipart("file", name, gcode)
    code, data = _request(_host(conn.host), 80, "POST", f"/upload/{_url_quote(name)}",
                          {"Content-Type": content_type}, body, UPLOAD_TIMEOUT)
    if code >= 300 or code == 0:
        raise SendError(f"The printer refused the file (HTTP {code}).")
    return name


def _url_quote(name: str) -> str:
    from urllib.parse import quote
    return quote(name)


def creality_start(conn: Connection, name: str, model: str = "") -> None:
    folder = "/usr/data" if model in _USR_DATA_MODELS or not model else "/mnt/UDISK"
    path = f"{folder}/printer_data/gcodes/{name}"
    ws = _WebSocket(_host(conn.host), CREALITY_WS_PORT)
    try:
        ws.send(json.dumps({"method": "set", "params": {"opGcodeFile": f"printprt:{path}"}}))
        ws.read_quietly()   # k1 firmware closes right after accepting; a read keeps the close apart
    finally:
        ws.close()


def creality_status(conn: Connection, seconds: float = 1.5) -> dict:
    """what a Creality printer on stock firmware reports on its port 9999: it sends its
    state in parts, so the parts that arrive in `seconds` are put together"""
    ws = _WebSocket(_host(conn.host), CREALITY_WS_PORT)
    try:
        ws.send(json.dumps({"method": "get", "params": {"ReqPrinterPara": 1}}))
        status = {}
        for text in ws.messages(seconds):
            try:
                part = json.loads(text)
            except ValueError:
                continue   # its "ok" and the like
            if isinstance(part, dict) and "ModeCode" not in part:
                status.update(part)
        return status
    finally:
        ws.close()


def creality_set(conn: Connection, **params) -> None:
    """one of a Creality printer's settings: lightSw=1, pause=1 (pause=0 resumes), stop=1"""
    ws = _WebSocket(_host(conn.host), CREALITY_WS_PORT)
    try:
        ws.send(json.dumps({"method": "set", "params": params}))
        ws.messages(1.0)   # let it take the command in before the connection closes
    finally:
        ws.close()


def _frames(buf: bytes) -> tuple[list[str], bytes]:
    """the whole text frames at the start of buf (a server's, so unmasked), and what's left"""
    texts = []
    while len(buf) >= 2:
        opcode, n, at = buf[0] & 15, buf[1] & 127, 2
        if n == 126:
            if len(buf) < 4:
                break
            n, at = int.from_bytes(buf[2:4], "big"), 4
        elif n == 127:
            if len(buf) < 10:
                break
            n, at = int.from_bytes(buf[2:10], "big"), 10
        if buf[1] & 128:
            at += 4   # masked, which a server shouldn't do; skip the mask
        if len(buf) < at + n:
            break
        if opcode == 1:
            texts.append(buf[at:at + n].decode("utf-8", "replace"))
        buf = buf[at + n:]
    return texts, buf


class _WebSocket:
    """just enough of a websocket client to send a command and read what comes back
    (RFC 6455, text frames)"""

    def __init__(self, host: str, port: int):
        try:
            self.sock = socket.create_connection((host, port), timeout=TIMEOUT)
        except OSError as exc:
            raise SendError(f"Couldn't reach the printer at {host} to start the print ({exc.strerror or exc}).") \
                from None
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        reply = b""
        try:
            while b"\r\n\r\n" not in reply:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                reply += chunk
        except OSError:
            pass
        if b" 101 " not in reply.split(b"\r\n", 1)[0]:
            self.sock.close()
            raise SendError("The printer didn't accept the start command connection.")
        self.pending = reply.split(b"\r\n\r\n", 1)[1]   # frames that came with the handshake

    def messages(self, seconds: float) -> list[str]:
        """the text messages that arrive within `seconds`"""
        texts, buf = [], self.pending
        end = time.monotonic() + seconds
        while True:
            got, buf = _frames(buf)
            texts += got
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                self.sock.settimeout(left)
                chunk = self.sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
        self.pending = buf
        return texts

    def send(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else
                                bytes([0x80 | 127]) + struct.pack(">Q", n))
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def read_quietly(self) -> bytes:
        try:
            self.sock.settimeout(3)
            return self.sock.recv(65536)
        except OSError:
            return b""

    def close(self) -> None:
        try:
            self.sock.sendall(bytes([0x88, 0x80]) + os.urandom(4))
        except OSError:
            pass
        self.sock.close()


# --- the whole job -----------------------------------------------------------

@dataclass
class Sent:
    printer: str
    file: str
    started: bool
    notes: list[str] = field(default_factory=list)


def send(conn: Connection, gcode: Path, start: bool, tool_colours: list[str] | None = None,
         tool_materials: list[str] | None = None, mapping: dict[int, int] | None = None) -> Sent:
    """upload gcode and start it if asked. tool_colours/tool_materials: the g-code's filaments,
    for the flashforge slot mapping. mapping: g-code filament (from 0) -> slot (from 1), as
    chosen in the send window; without it each goes to the slot with the closest colour.
    a printer sent a file this way never asks for a mapping itself"""
    if conn.kind == "flashforge":
        notes, mappings = [], []
        chosen = mapping is not None
        tools = tool_colours or []
        used = gcode_used(gcode)
        detail = flashforge_detail(conn)
        custom = on_opencreator(conn)
        # OpenCreator takes a new file whatever its screen shows
        waiting = None if custom else WAITING.get(str(detail.get("status", "")).lower())
        if waiting:
            raise SendError(f"The printer is still showing a {waiting} print and takes no new file until it's "
                            "cleared. Once the bed is clear, press OK on its screen, or use Clear and set to "
                            "Ready in PlateShift's Printer tab.")
        if len(tools) > 1 or start:
            found = flashforge_slots(detail)
            slots = {s.slot: s for s in found}
            if mapping is None:
                mapping = suggest_slots(tools, found, used)
                # a filament no loaded slot could take still goes to its own number, to be told about
                for tool in range(len(tools)):
                    if tool not in mapping and not (used and tool < len(used) and not used[tool]):
                        mapping[tool] = tool + 1
            for tool, colour in enumerate(tools):
                if used and tool < len(used) and not used[tool]:
                    continue   # a filament the print never uses needs no slot
                slot = slots.get(mapping.get(tool, tool + 1))
                if slot is None:
                    continue
                mappings.append(Mapping(tool, slot.slot, slot.material, colour, slot.colour))
                wanted = (tool_materials or [""] * len(tools))[tool] if tool_materials else ""
                if not slot.loaded:
                    notes.append(f"slot {slot.slot} has no filament loaded")
                    continue
                if wanted and slot.material and wanted.upper() != slot.material.upper():
                    notes.append(f"slot {slot.slot} has {slot.material}, the print wants {wanted}")
                if slot.colour and colour and poor_match(colour, slot.colour):
                    notes.append(f"slot {slot.slot} holds {slot.colour.upper()}, the print wants "
                                 f"{colour.upper()} there")
        if custom:
            from . import opencreator
            name, more = opencreator.send(_host(conn.host), Path(gcode), start, {m.tool: m.slot for m in mappings},
                                          chosen)
            return Sent(_host(conn.host), name, start, notes + more)
        flashforge_upload(conn, gcode, start, mappings)
        return Sent(_host(conn.host), safe_name(Path(gcode).name), start, notes)
    if conn.kind == "creality":
        info = creality_info(conn) if start else {}
        name = creality_upload(conn, gcode)
        if start:
            creality_start(conn, name, str(info.get("model", "")))
        return Sent(_host(conn.host), name, start)
    raise SendError("PlateShift can't send to this printer yet.")


def gcode_used(gcode: Path) -> list[bool]:
    """which of the g-code's filaments it actually prints with (from '; filament used [g]')"""
    try:
        with open(gcode, "rb") as fh:
            head = fh.read(200_000)              # flash studio puts its summary first
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 400_000))
            text = (head + b"\n" + fh.read()).decode("utf-8", "replace")   # orca at the end
    except OSError:
        return []
    m = re.search(r"^; filament used \[g\] = (.+)$", text, re.MULTILINE)
    if not m:
        return []
    used = []
    for part in m.group(1).split(","):
        try:
            used.append(float(part) > 0)
        except ValueError:
            used.append(True)
    return used


def gcode_filaments(gcode: Path) -> tuple[list[str], list[str]]:
    """(colours, materials) of the g-code's filaments, from the settings the slicer
    writes into it (at the end for orca and flash studio)"""
    colours: list[str] = []
    materials: list[str] = []
    try:
        with open(gcode, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 400_000))
            tail = fh.read().decode("utf-8", "replace")
            fh.seek(0)
            head = fh.read(200_000).decode("utf-8", "replace")
    except OSError:
        return [], []
    for text in (tail, head):
        if not colours and (m := re.search(r"^; filament_colour = (.+)$", text, re.MULTILINE)):
            colours = [c.strip() for c in m.group(1).split(";") if c.strip()]
        if not materials and (m := re.search(r"^; filament_type = (.+)$", text, re.MULTILINE)):
            materials = [c.strip() for c in m.group(1).split(";") if c.strip()]
    return colours, materials


# --- what flash studio already knows -------------------------------------------

def flash_studio_printers(config_dirs: list[Path] | None = None) -> list[dict]:
    """the flashforge printers flash studio has connected to: serial, check code,
    name and address (often empty), read from its settings file on this computer"""
    from .profiles import _config_dirs
    found = []
    for base in config_dirs if config_dirs is not None else _config_dirs():
        path = Path(base) / "Orca-Flashforge" / "Orca-Flashforge.conf"
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            conf, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])  # an md5 line follows the json
        except (OSError, ValueError):
            continue
        machines = conf.get("local_machines") or {}
        codes = conf.get("user_access_code") or {}
        for serial, code in codes.items():
            raw = machines.get(serial)
            info: dict = raw if isinstance(raw, dict) else {}
            found.append({"serial": serial, "check_code": str(code), "name": str(info.get("dev_name") or ""),
                          "host": str(info.get("dev_ip") or "")})
    return found


def flash_studio_match(label: str, printers: list[dict]) -> dict | None:
    """the saved printer for a target, by name ("Creator 5 Pro" in "Flashforge Creator 5 Pro");
    the only one when there's just one"""
    named = [p for p in printers if p["name"] and p["name"].lower() in label.lower()]
    if len(named) == 1:
        return named[0]
    return printers[0] if len(printers) == 1 else None
