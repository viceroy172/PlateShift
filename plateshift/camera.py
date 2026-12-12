# SPDX-License-Identifier: AGPL-3.0-or-later
"""The printer's camera, mainly to watch the start of a print after sending it.

Tk can't show either camera's video (MJPEG needs a JPEG decoder; WebRTC a whole
media stack), so PlateShift writes a small page for the printer and opens it in the
browser, which can. Everything stays on the local network: the page talks only to the
printer.

- Flashforge (stock firmware): an MJPEG stream on port 8080, ?action=stream. It
  serves few viewers at a time, so Flash Studio's or the phone app's camera view can
  keep this one blank.
- Creality K1 series (stock firmware): WebRTC from the webrtc_local service on port
  8000. The offer goes as base64 JSON in a POST to /call/webrtc_local. Browsers hide
  their own address behind an mDNS name (xxxx.local) that the printer can't look up,
  so the page puts this computer's address in its place; the printer also needs an
  RSA certificate rather than the browser's usual ECDSA one."""

from __future__ import annotations

import json
import re
import socket
import tempfile
import webbrowser
from pathlib import Path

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
</style>
</head>
<body>
<header><span id="dot"></span><b>__TITLE__</b><span id="msg">Connecting…</span>
<button id="full">Full screen</button></header>
<main id="view"></main>
<script>
// written by PlateShift for one printer; it talks to nothing but that printer
const CONFIG = __CONFIG__;
const $ = id => document.getElementById(id);
const view = $('view');
function status(text, colour) { $('msg').textContent = text; $('dot').style.background = colour; }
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


def page(kind: str, host: str, title: str, me: str = "") -> str:
    if kind not in (MJPEG, WEBRTC):
        raise CameraError(f"unknown camera kind {kind!r}")
    config = json.dumps({"kind": kind, "host": clean_host(host), "me": me})
    safe_title = re.sub(r"[<>&\"']", "", title)
    return _PAGE.replace("__CONFIG__", config).replace("__TITLE__", safe_title)


def open_viewer(target, host: str, folder: Path | None = None, opener=webbrowser.open) -> Path:
    """writes the page for this printer and opens it in the browser; returns the page"""
    kind = kind_for(target)
    if kind is None:
        raise CameraError(f"PlateShift doesn't know how to show the {target.label}'s camera yet.")
    host = clean_host(host)
    html = page(kind, host, target.label, local_address(host) if kind == WEBRTC else "")
    folder = Path(folder or tempfile.gettempdir())
    path = folder / f"plateshift-camera-{target.key}.html"
    path.write_text(html, encoding="utf-8")
    opener(path.resolve().as_uri())
    return path
