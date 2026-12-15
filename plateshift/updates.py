# SPDX-License-Identifier: AGPL-3.0-or-later
"""The optional check for a new PlateShift, off unless switched on in Options.

When it's on, PlateShift asks GitHub's public list of PlateShift releases for the
newest version's number, at most once a day. That's all it sends: a request for that
public page, labelled "PlateShift/<version>". It never downloads or installs anything;
a newer version is only shown, with a link to its release page."""

from __future__ import annotations

import json
import re
import time
import urllib.request

from . import REPO_URL, __version__

LATEST = "https://api.github.com/repos/viceroy172/PlateShift/releases/latest"
DAY = 86400
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def parse(text: str) -> tuple[int, int, int] | None:
    match = _VERSION.fullmatch(str(text).strip())
    if not match:
        return None
    major, minor, patch = (int(n) for n in match.groups())
    return major, minor, patch


def newer(latest: str, current: str = __version__) -> bool:
    a, b = parse(latest), parse(current)
    return a is not None and b is not None and a > b


def due(settings: dict, now: float | None = None) -> bool:
    """switched on, and not asked in the last day"""
    if not settings.get("check_updates"):
        return False
    now = time.time() if now is None else now
    last = settings.get("update_checked")
    if not isinstance(last, (int, float)) or last > now:
        return True   # never asked, or the clock was put back
    return now - last >= DAY


def latest(fetch=urllib.request.urlopen) -> tuple[str, str] | None:
    """(version, release page) of the newest release, or None for no answer. never raises"""
    request = urllib.request.Request(LATEST, headers={"User-Agent": f"PlateShift/{__version__}",
                                                      "Accept": "application/vnd.github+json"})
    try:
        with fetch(request, timeout=8) as reply:
            if getattr(reply, "status", 200) != 200:
                return None
            data = json.loads(reply.read(1 << 20))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    version = parse(data.get("tag_name", ""))
    if version is None:
        return None
    page = str(data.get("html_url") or "")
    if not page.startswith(REPO_URL + "/releases/"):
        page = REPO_URL + "/releases/latest"   # only ever PlateShift's own page
    return ".".join(map(str, version)), page
