# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer's camera, mainly to watch the start of a print after sending it.

Tk can't show either camera's video (MJPEG needs a JPEG decoder; WebRTC a whole
media stack), so PlateShift writes a small page for the printer and opens it in the
browser, which can. Everything stays on the local network: the page talks only to the
printer.

- Flashforge (stock firmware, and OpenCreator on a Creator 5): an MJPEG stream on port 8080, ?action=stream. It
  serves few viewers at a time, so Flash Studio's or the phone app's camera view can
  keep this one blank.
- Creality K1 series (stock firmware): WebRTC from the webrtc_local service on port
  8000. The offer goes as base64 JSON in a POST to /call/webrtc_local. Browsers hide
  their own address behind an mDNS name (xxxx.local) that the printer can't look up,
  so the page puts this computer's address in its place; the printer also needs an
  RSA certificate rather than the browser's usual ECDSA one."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from . import jpeg

MJPEG, WEBRTC = "mjpeg", "webrtc"

# printers whose camera has been watched this way; others may differ
_WEBRTC_KEYS = ("k1", "k1c", "k1se", "k1max")
_HOST = re.compile(r"[A-Za-z0-9.\-]{1,253}")


class CameraError(Exception):
    pass


def kind_for(target) -> str | None:
    """MJPEG, WEBRTC, or None when PlateShift doesn't know the printer's camera"""
    if target.vendor == "Flashforge" and target.key in ("c5p", "c5", "ad5x", "ad5m", "ad5mpro"):
        return MJPEG
    if target.vendor == "Creality" and any(target.key in (k, k + "cfs") for k in _WEBRTC_KEYS):
        return WEBRTC
    return None


PORTS = {MJPEG: 8080, WEBRTC: 8000}
PREVIEW = (320, 240)   # the size shown in the window: half of a Flashforge camera's 640 x 480
WIDE_PREVIEW = (320, 180)   # a K1's 16:9 camera
FULL = (640, 480)   # in the printer tab: a Flashforge camera's own size
WIDE_FULL = (640, 360)   # and a K1's, 16:9


def frame_rate() -> float:
    """frames a second for the printer tab: Windows' own decoder keeps up with 10,
    Python's takes about a third of a second a frame, so 3 leave the window some time"""
    return 10.0 if jpeg.fast_available() else 3.0


def fit_scale(frame: bytes, scale: int) -> int:
    """how much to shrink a JPEG so it's no wider than FULL: OpenCreator's camera sends 1280 x 720"""
    at = 2
    while at + 9 <= len(frame) and frame[at] == 0xFF:
        if 0xC0 <= frame[at + 1] <= 0xC2:   # the header with its size
            width = int.from_bytes(frame[at + 7:at + 9], "big")
            while scale < 4 and width / scale > FULL[0]:
                scale *= 2
            break
        at += 2 + int.from_bytes(frame[at + 2:at + 4], "big")
    return scale


def online(kind: str, host: str, timeout: float = 1.0) -> bool:
    """whether the printer's camera service answers"""
    try:
        with socket.create_connection((clean_host(host), PORTS[kind]), timeout=timeout):
            return True
    except (OSError, CameraError, KeyError):
        return False


class MjpegStream:
    """reads a Flashforge camera's MJPEG stream in a thread and hands each frame, as a
    small PPM image, to on_frame (from that thread), at most max_fps a second (0: every
    frame). Stops on stop(), or when the stream ends or fails, then calls on_end(reason)."""

    def __init__(self, host: str, on_frame, on_end=lambda reason: None, scale: int = 2,
                 max_fps: float = 3.0, connect=None):
        self.host = clean_host(host)
        self.on_frame, self.on_end, self.scale, self.max_fps = on_frame, on_end, scale, max_fps
        self._connect = connect or (lambda: http.client.HTTPConnection(self.host, PORTS[MJPEG], timeout=5))
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "MjpegStream":
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self.thread.is_alive() and not self._stop.is_set()

    def _run(self) -> None:
        reason = ""
        conn = None
        try:
            conn = self._connect()
            conn.request("GET", "/?action=stream")
            reply = conn.getresponse()
            if reply.status != 200:
                raise CameraError(f"the camera answered HTTP {reply.status}")
            buf, shown = b"", 0.0
            while not self._stop.is_set():
                chunk = reply.read1(65536)
                if not chunk:
                    reason = "the camera stopped sending"
                    break
                buf += chunk
                # keep only the newest whole frame: decoding can fall behind the camera
                end = buf.rfind(b"\xff\xd9")
                start = buf.rfind(b"\xff\xd8", 0, end) if end > 0 else -1
                if start < 0:
                    if len(buf) > 4 << 20:
                        buf = b""   # no frame in 4 MB: not a camera stream
                    continue
                frame, buf = buf[start:end + 2], buf[end + 2:]
                if self.max_fps and time.monotonic() - shown < 1 / self.max_fps:
                    continue
                shown = time.monotonic()
                try:
                    w, h, rgb = jpeg.decode_fast(frame, fit_scale(frame, self.scale))
                except (jpeg.JpegError, IndexError, ValueError):
                    continue   # one damaged frame; the next will do
                self.on_frame(jpeg.ppm(w, h, rgb))
        except (OSError, http.client.HTTPException, CameraError) as exc:
            reason = str(exc) or type(exc).__name__
        finally:
            if conn is not None:
                conn.close()
            self.on_end(reason)


def clean_host(host: str) -> str:
    host = re.sub(r"^[a-z]+://", "", host.strip(), flags=re.IGNORECASE).split("/")[0].split(":")[0]
    if not _HOST.fullmatch(host):
        raise CameraError("That doesn't look like a printer address; use its IP address, e.g. 192.168.1.50.")
    return host


def local_address(host: str) -> str:
    """this computer's address on the way to `host` (nothing is sent: a UDP socket only
    picks its route when connected)"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>__TITLE__ camera</title>
<style>
  :root { --ok: #2da44e; --warn: #bf8700; --err: #cf222e; }
  html, body { margin: 0; height: 100%; background: #111; color: #ddd; font: 14px system-ui, sans-serif; }
  header { display: flex; align-items: center; gap: 10px; padding: 8px 12px; background: #1b1b1b; }
  #dot { width: 10px; height: 10px; border-radius: 50%; background: var(--warn); }
  #msg { flex: 1; }
  button { background: #2b2b2b; color: #ddd; border: 1px solid #444; border-radius: 6px; padding: 4px 10px; cursor: pointer; }
  main { height: calc(100% - 42px); display: flex; align-items: center; justify-content: center; }
  img, video { width: 100%; height: 100%; object-fit: contain; background: #000; }
  body.compact header { display: none; }
  body.compact main { height: 100%; }
  #note { display: none; position: fixed; left: 0; right: 0; bottom: 0; padding: 6px 8px;
          background: rgba(0, 0, 0, .65); font-size: 12px; }
  body.compact #note { display: block; }
  body.compact.live #note { display: none; }
</style>
</head>
<body>
<header><span id="dot"></span><b>__TITLE__</b><span id="msg">Connecting…</span>
<button id="full">Full screen</button></header>
<main id="view"></main>
<div id="note"></div>
<script>
// written by PlateShift for one printer; it talks to nothing but that printer
const CONFIG = __CONFIG__;
const $ = id => document.getElementById(id);
const view = $('view');
if (CONFIG.compact) document.body.classList.add('compact');
function status(text, colour) {
  $('msg').textContent = text; $('note').textContent = text; $('dot').style.background = colour;
  document.body.classList.toggle('live', text === 'Live');
}
let retry = null;

function mjpeg() {
  const img = document.createElement('img');
  view.replaceChildren(img);
  img.onload = () => status('Live', 'var(--ok)');
  img.onerror = () => {
    status('No picture. If Flash Studio or the phone app is showing the camera, close it there. Trying again…',
           'var(--warn)');
    clearTimeout(retry); retry = setTimeout(mjpeg, 5000);
  };
  img.src = `http://${CONFIG.host}:8080/?action=stream&t=${Date.now()}`;
  // an MJPEG stream never finishes loading, so the first frame is the sign it works
  const check = setInterval(() => { if (img.naturalWidth) { status('Live', 'var(--ok)'); clearInterval(check); } }, 500);
}

let pc = null;
async function webrtc() {
  clearTimeout(retry);
  if (pc) { pc.close(); pc = null; }
  const video = document.createElement('video');
  video.autoplay = true; video.muted = true; video.playsInline = true;
  view.replaceChildren(video);
  status('Connecting…', 'var(--warn)');
  try {
    const cert = await RTCPeerConnection.generateCertificate({
      name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256'});
    pc = new RTCPeerConnection({ iceServers: [], certificates: [cert] });
    pc.addTransceiver('video', { direction: 'sendrecv' });
    pc.ontrack = ev => { video.srcObject = ev.streams[0] || new MediaStream([ev.track]); };
    pc.oniceconnectionstatechange = () => {
      const s = pc.iceConnectionState;
      if (s === 'connected' || s === 'completed') status('Live', 'var(--ok)');
      else if (s === 'failed' || s === 'disconnected' || s === 'closed') again('Disconnected');
    };
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise(done => {
      if (pc.iceGatheringState === 'complete') return done();
      pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && done();
      setTimeout(done, 3000);
    });
    let sdp = pc.localDescription.sdp;
    if (CONFIG.me) sdp = sdp.replace(/^(a=candidate:\\S+ \\d+ \\S+ \\d+ )\\S+\\.local( )/gm, `$1${CONFIG.me}$2`);
    const reply = await fetch(`http://${CONFIG.host}:8000/call/webrtc_local`, {
      method: 'POST', headers: { 'Content-Type': 'plain/text' }, body: btoa(JSON.stringify({ type: 'offer', sdp }))});
    if (!reply.ok) throw new Error(`the printer answered HTTP ${reply.status}`);
    const answer = JSON.parse(atob(await reply.text()));
    if (answer.type !== 'answer') throw new Error('unexpected answer from the printer');
    await pc.setRemoteDescription(answer);
  } catch (err) {
    again('No picture (' + err.message + ')');
  }
}
function again(why) {
  status(why + '. Trying again…', 'var(--warn)');
  clearTimeout(retry); retry = setTimeout(webrtc, 5000);
}

$('full').onclick = () => document.fullscreenElement ? document.exitFullscreen()
                                                     : (view.firstChild || view).requestFullscreen();
CONFIG.kind === 'webrtc' ? webrtc() : mjpeg();
</script>
</body>
</html>
"""


def name(target) -> str:
    """the printer's name without notes such as (single colour)"""
    return re.sub(r"\s*\([^)]*\)\s*$", "", target.label)


def page(kind: str, host: str, title: str, me: str = "", compact: bool = False) -> str:
    """compact: no title bar, for a small window that only shows the picture"""
    if kind not in (MJPEG, WEBRTC):
        raise CameraError(f"unknown camera kind {kind!r}")
    config = json.dumps({"kind": kind, "host": clean_host(host), "me": me, "compact": compact})
    safe_title = re.sub(r"[<>&\"']", "", title)
    return _PAGE.replace("__CONFIG__", config).replace("__TITLE__", safe_title)


def window_title(target) -> str:
    """the camera page's title, by which its window is found to dock it"""
    return f"{name(target)} camera · PlateShift"


def write_page(target, host: str, folder: Path | None = None, compact: bool = False) -> Path:
    kind = kind_for(target)
    if kind is None:
        raise CameraError(f"PlateShift doesn't know how to show the {target.label}'s camera yet.")
    host = clean_host(host)
    title = window_title(target) if compact else name(target)
    html = page(kind, host, title, local_address(host) if kind == WEBRTC else "", compact)
    if compact:   # the window's title is the page's: keep it exactly window_title
        html = html.replace(f"<title>{title} camera</title>", f"<title>{title}</title>")
    folder = Path(folder or tempfile.gettempdir())
    path = folder / f"plateshift-camera-{target.key}{'-small' if compact else ''}.html"
    path.write_text(html, encoding="utf-8")
    return path


def open_viewer(target, host: str, folder: Path | None = None, opener=webbrowser.open) -> Path:
    """writes the page for this printer and opens it in the browser; returns the page"""
    path = write_page(target, host, folder)
    opener(path.resolve().as_uri())
    return path


# --- a small browser window with only the camera in it ---------------------
# Chromium browsers (Edge, Chrome...) can open a page as an app: a plain window with
# no tabs or address bar. With its own profile folder it's a browser of its own,
# separate from any the user has open, so PlateShift can place it and close it.

def _candidates() -> list[str]:
    if sys.platform == "win32":
        roots = [os.environ.get(v, "") for v in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
        tails = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                 r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
        return [os.path.join(r, t) for t in tails for r in roots if r]
    if sys.platform == "darwin":
        return [f"/Applications/{app}.app/Contents/MacOS/{exe}" for app, exe in (
            ("Google Chrome", "Google Chrome"), ("Microsoft Edge", "Microsoft Edge"),
            ("Chromium", "Chromium"), ("Brave Browser", "Brave Browser"))]
    return [p for n in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                        "microsoft-edge", "brave-browser") if (p := shutil.which(n))]


def app_browser() -> str | None:
    """a Chromium browser that can open a page as an app window, or None"""
    return next((p for p in _candidates() if os.path.isfile(p)), None)


def profile_folder() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    return base / "PlateShift" / "camera-browser"


# keep the browser quiet: it's only there to show the printer's camera
_QUIET = ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
          "--disable-background-networking", "--disable-component-update", "--disable-default-apps",
          "--disable-features=Translate,MediaRouter,OptimizationHints", "--autoplay-policy=no-user-gesture-required")


class AppWindow:
    """the camera page in a browser app window of PlateShift's own"""

    def __init__(self, browser: str, page_path: Path, x: int, y: int, width: int, height: int,
                 popen=subprocess.Popen, docking: bool = False):
        self.args = [browser, f"--app={page_path.resolve().as_uri()}", f"--user-data-dir={profile_folder()}",
                     f"--window-position={x},{y}", f"--window-size={width},{height}", *_QUIET]
        if docking:
            # drawn by the GPU the window freezes once it's inside another program's,
            # and DirectComposition draws only into a top-level window
            self.args += ["--disable-gpu", "--disable-direct-composition"]
        self._popen = popen
        self.process = None

    def start(self) -> "AppWindow":
        profile_folder().mkdir(parents=True, exist_ok=True)
        self.process = self._popen(self.args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return self

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def close(self) -> None:
        process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        self.process = None
