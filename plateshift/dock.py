# SPDX-License-Identifier: AGPL-3.0-or-later
"""Windows only: put another program's window inside one of PlateShift's, so the
camera's browser app window sits in the camera panel. Browsers don't promise to
behave when docked like this, so everything here can fail, and callers then leave
the window where it is, beside PlateShift."""

from __future__ import annotations

import sys
import time

AVAILABLE = sys.platform == "win32"

if AVAILABLE:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
    _user32.SetParent.restype = wintypes.HWND
    _user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.BOOL]
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.EnumChildWindows.argtypes = [wintypes.HWND, _EnumProc, wintypes.LPARAM]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _set_awareness = getattr(_user32, "SetThreadDpiAwarenessContext", None)
    if _set_awareness is not None:
        _set_awareness.argtypes = [ctypes.c_void_p]
        _set_awareness.restype = ctypes.c_void_p
    _long_ptr = ctypes.c_ssize_t
    _get_style = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
    _set_style = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    _get_style.restype = _long_ptr
    _set_style.argtypes = [wintypes.HWND, ctypes.c_int, _long_ptr]
    _set_style.restype = _long_ptr

GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CHILD, WS_POPUP, WS_CAPTION, WS_THICKFRAME = 0x40000000, 0x80000000, 0x00C00000, 0x00040000
WS_SYSMENU, WS_MINIMIZEBOX, WS_MAXIMIZEBOX = 0x00080000, 0x00020000, 0x00010000
WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = 0x00040000, 0x00000080
SW_SHOW = 5


def find_window(title: str) -> int | None:
    """a visible top-level window with exactly this title"""
    if not AVAILABLE:
        return None
    found = []

    def check(hwnd, _):
        if _user32.IsWindowVisible(hwnd):
            n = _user32.GetWindowTextLengthW(hwnd)
            if n == len(title):
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value == title:
                    found.append(hwnd)
                    return False
        return True
    _user32.EnumWindows(_EnumProc(check), 0)
    return found[0] if found else None


def wait_for_window(title: str, timeout: float = 15.0, stopped=lambda: False) -> int | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end and not stopped():
        hwnd = find_window(title)
        if hwnd:
            return hwnd
        time.sleep(0.25)
    return None


class _Aware:
    """measure and move in real screen pixels. PlateShift's window may be scaled by
    Windows while the browser isn't, and then the two disagree about sizes"""

    def __enter__(self):
        self.old = _set_awareness(ctypes.c_void_p(-4)) if _set_awareness else None   # per monitor v2
        return self

    def __exit__(self, *exc):
        if self.old:
            _set_awareness(ctypes.c_void_p(self.old))


def _rect(hwnd, client=False):
    r = wintypes.RECT()
    (_user32.GetClientRect if client else _user32.GetWindowRect)(hwnd, ctypes.byref(r))
    return r


def _page_area(hwnd) -> int | None:
    """the child window Chromium draws the page in"""
    found = []

    def check(child, _):
        buf = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(child, buf, 64)
        if buf.value == "Chrome_RenderWidgetHostHWND":
            found.append(child)
            return False
        return True
    _user32.EnumChildWindows(hwnd, _EnumProc(check), 0)
    return found[0] if found else None


def fit(hwnd: int, parent: int) -> None:
    """move hwnd so its page area exactly covers parent's inside; the browser's own
    title bar ends up above the top, where the parent cuts it off. Measured in real
    screen pixels, moved in parent's own (maybe scaled) units, a few times over: the
    browser lays itself out again after each move"""
    if not (AVAILABLE and _user32.IsWindow(hwnd) and _user32.IsWindow(parent)):
        return
    inside = _rect(parent, client=True)           # parent's units
    x, y, w, h = 0, 0, inside.right, inside.bottom
    _user32.MoveWindow(hwnd, x, y, w, h, True)
    for _ in range(6):
        time.sleep(0.08)
        with _Aware():
            want = _rect(parent)                   # real pixels, on screen
            page = _page_area(hwnd)
            got = _rect(page) if page else None
        if got is None or want.right <= want.left:
            return
        scale = (want.right - want.left) / max(1, inside.right)
        dl, dt = (got.left - want.left) / scale, (got.top - want.top) / scale
        dr, db = (got.right - want.right) / scale, (got.bottom - want.bottom) / scale
        if max(abs(dl), abs(dt), abs(dr), abs(db)) < 0.75:
            return
        x, y = round(x - dl), round(y - dt)
        w, h = round(w - (dr - dl)), round(h - (db - dt))
        _user32.MoveWindow(hwnd, x, y, max(1, w), max(1, h), True)


def embed(hwnd: int, parent: int) -> bool:
    """make hwnd a borderless child of parent, filling it; False if that didn't work"""
    if not AVAILABLE or not _user32.IsWindow(hwnd):
        return False
    style = _get_style(hwnd, GWL_STYLE)
    style &= ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
    _set_style(hwnd, GWL_STYLE, style | WS_CHILD)
    ex = _get_style(hwnd, GWL_EXSTYLE)
    _set_style(hwnd, GWL_EXSTYLE, (ex & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW)   # off the taskbar
    if not _user32.SetParent(hwnd, parent):
        return False
    _user32.ShowWindow(hwnd, SW_SHOW)
    fit(hwnd, parent)
    return True


def alive(hwnd: int) -> bool:
    return AVAILABLE and bool(_user32.IsWindow(hwnd))
