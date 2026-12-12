# SPDX-License-Identifier: AGPL-3.0-or-later
"""A desktop notification by each system's own means: a Windows toast, macOS
Notification Centre, or notify-send on Linux. Nothing is sent anywhere else, and
a system that can't show one is simply skipped."""

from __future__ import annotations

import os
import subprocess
import sys

# Windows shows toasts only for a registered app; PowerShell's own id is always there
_POWERSHELL_APP = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_TOAST = """[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:PLATESHIFT_TITLE)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:PLATESHIFT_TEXT)) > $null
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('APP').Show([Windows.UI.Notifications.ToastNotification]::new($t))"""


def _quiet(command: list[str], env: dict | None = None) -> None:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, env=env)


def show(title: str, text: str, platform: str | None = None, runner=_quiet) -> None:
    platform = platform or sys.platform
    env = None
    if platform == "win32":
        # the words go in as environment variables, so nothing in them is ever read as script
        env = dict(os.environ, PLATESHIFT_TITLE=title, PLATESHIFT_TEXT=text)
        command = ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command",
                   _TOAST.replace("APP", _POWERSHELL_APP)]
    elif platform == "darwin":
        command = ["osascript", "-e", "on run argv", "-e",
                   "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                   title, text]
    else:
        command = ["notify-send", "--app-name=PlateShift", title, text]
    try:
        runner(command, env)
    except (OSError, ValueError):
        pass   # no way to show one here: the window still says it
