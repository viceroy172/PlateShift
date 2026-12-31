# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetching a design's font from Google Fonts, when it isn't on this computer.

Only ever after a yes to a question that says PlateShift is about to go online. What's
sent is the font's name, in a request labelled "PlateShift/<version>"; nothing about the
design. The files are kept in PlateShift's own folder and not installed."""

from __future__ import annotations

import http.client
import re
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

SHEET = "https://fonts.googleapis.com/css2?family="
STYLES = ":ital,wght@0,400;0,700;1,400;1,700"    # google leaves out the ones a font hasn't got
MOST_FILES = 8
MOST_BYTES = 30_000_000
_FILE = re.compile(r"url\((https://fonts\.gstatic\.com/[^\s)'\"]+\.ttf)\)")


class _StayPut(urllib.request.HTTPRedirectHandler):
    """no being sent on to a site the question didn't name"""

    def redirect_request(self, *args, **kwargs):
        return None


def _open(request, timeout):
    return urllib.request.build_opener(_StayPut).open(request, timeout=timeout)


def _get(url: str, web, most: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": f"PlateShift/{__version__}"})
    try:
        with web(request, timeout=20) as reply:
            data = reply.read(most + 1)
    except http.client.HTTPException as exc:
        raise OSError(f"the download broke off ({exc})") from None
    if len(data) > most:
        raise OSError("the file is too big to be a font")
    return data


def fetch(name: str, web=_open, most: int = MOST_BYTES) -> list[bytes]:
    """the files of the font called `name`: regular, bold and so on. empty when google
    hasn't got it; OSError when it can't be reached"""
    for styles in (STYLES, ""):
        try:
            sheet = _get(SHEET + urllib.parse.quote(name, safe="") + styles, web, 1 << 20)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):    # no such font, or not in those styles
                continue
            raise
        urls = list(dict.fromkeys(_FILE.findall(sheet.decode("utf-8", "replace"))))
        return [_get(url, web, most) for url in urls[:MOST_FILES]]
    return []
