# SPDX-License-Identifier: AGPL-3.0-or-later
"""Find installed slicers and open files in them.

Windows: the registry (desktop installs under Uninstall, store apps under App
Paths with a launcher alias). Linux: commands on PATH, flatpaks, AppImages in
the usual folders. macOS: .app bundles in the Applications folders.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Slicer:
    label: str
    exe: Path
    args: tuple[str, ...] = ()   # e.g. ("run", "<app id>") for a flatpak
    app: Path | None = None      # the .app bundle on macOS

    def command(self, *more: str) -> list[str]:
        return [str(self.exe), *self.args, *more]


# label, exe, uninstall DisplayName pattern
KNOWN = [
    ("Flash Studio", "flash studio.exe", r"^Flash ?Studio"),
    ("OrcaSlicer", "orca-slicer.exe", r"^Orca ?Slicer"),
    ("Creality Print", "CrealityPrint.exe", r"^Creality ?Print"),
]

# label, commands, flatpak app id pattern, AppImage file pattern
LINUX = [
    ("OrcaSlicer", ("orca-slicer", "OrcaSlicer", "orcaslicer"), r"orcaslicer", r"orca.?slicer.*\.appimage$"),
    ("Creality Print", ("CrealityPrint", "creality-print"), r"crealityprint", r"creality.?print.*\.appimage$"),
]

# label, .app name pattern
MAC = [
    ("Flash Studio", r"^flash ?studio"),
    ("OrcaSlicer", r"^orca ?slicer"),
    ("Creality Print", r"^creality ?print"),
]

UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
UNINSTALL_32 = r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
APP_PATHS = r"Software\Microsoft\Windows\CurrentVersion\App Paths"


def _registry_entries(path: str):
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    name = winreg.EnumKey(key, i)
                    with winreg.OpenKey(key, name) as sub:
                        values = {}
                        for j in range(winreg.QueryInfoKey(sub)[1]):
                            vname, value, _ = winreg.EnumValue(sub, j)
                            values[vname] = value
                except OSError:
                    continue
                yield name, values


def _store_alias(exe_name: str) -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        alias = Path(local) / "Microsoft" / "WindowsApps" / exe_name
        if os.path.lexists(alias):
            return alias
    return None


def _exe_from_uninstall(values: dict, exe_name: str) -> Path | None:
    icon = str(values.get("DisplayIcon") or "").split(",")[0].strip('"')
    if icon.lower().endswith(".exe") and Path(icon).is_file():
        return Path(icon)
    location = str(values.get("InstallLocation") or "").strip('"')
    if location:
        candidate = Path(location) / exe_name
        if candidate.is_file():
            return candidate
    return None


def store_profile_roots() -> list[Path]:
    """the profiles inside microsoft store installs (OrcaSlicer from the store). its own
    settings folder only gets the brands chosen in it; the rest stay in the app"""
    if sys.platform != "win32":
        return []
    roots = []
    try:
        entries = list(_registry_entries(APP_PATHS))
    except OSError:
        return []
    for name, values in entries:
        if name.lower() not in {exe.lower() for _, exe, _ in KNOWN}:
            continue
        target = Path(str(values.get("") or "").strip('"'))
        if "WindowsApps" in target.parts:
            profiles = target.parent / "resources" / "profiles"
            if profiles.is_dir() and profiles not in roots:
                roots.append(profiles)
    return roots


def _windows() -> list[Slicer]:
    found: dict[str, Path] = {}
    entries = list(_registry_entries(UNINSTALL)) + list(_registry_entries(UNINSTALL_32))
    app_paths = {name.lower(): values for name, values in _registry_entries(APP_PATHS)}

    for label, exe_name, pattern in KNOWN:
        for _, values in entries:
            if re.search(pattern, str(values.get("DisplayName") or ""), re.IGNORECASE):
                exe = _exe_from_uninstall(values, exe_name)
                if exe:
                    found[label] = exe
                    break
        if label in found:
            continue
        registered = app_paths.get(exe_name.lower())
        if registered:
            target = Path(str(registered.get("") or "").strip('"'))
            # store apps cant be started from their install folder, use the alias
            if "WindowsApps" in target.parts:
                alias = _store_alias(exe_name)
                if alias:
                    found[label] = alias
            elif target.is_file():
                found[label] = target
    return [Slicer(label, found[label]) for label, _, _ in KNOWN if label in found]


def _flatpaks() -> list[str]:
    flatpak = shutil.which("flatpak")
    if not flatpak:
        return []
    try:
        out = subprocess.run([flatpak, "list", "--app", "--columns=application"],
                             capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def _appimage_dirs() -> list[Path]:
    home = Path.home()
    return [home / "Applications", home / "AppImages", home / ".local" / "bin", home / "bin",
            home / "Downloads", home, Path("/opt"), Path("/opt/AppImages")]


def _linux() -> list[Slicer]:
    found = []
    apps = None
    for label, commands, flatpak_id, appimage in LINUX:
        exe = next((shutil.which(c) for c in commands if shutil.which(c)), None)
        if exe:
            found.append(Slicer(label, Path(exe)))
            continue
        if apps is None:
            apps = _flatpaks()
        app = next((a for a in apps if re.search(flatpak_id, a, re.IGNORECASE)), None)
        if app:
            found.append(Slicer(label, Path(shutil.which("flatpak") or "flatpak"), ("run", app)))
            continue
        images = []
        for d in _appimage_dirs():
            try:
                images += [p for p in d.iterdir() if p.is_file() and re.search(appimage, p.name, re.IGNORECASE)]
            except OSError:
                continue
        if images:
            newest = max(images, key=lambda p: p.stat().st_mtime)
            found.append(Slicer(label, newest))
    return found


def mac_apps() -> list[Path]:
    """every .app in the Applications folders, one level of subfolders included"""
    found = []
    for base in (Path("/Applications"), Path.home() / "Applications"):
        for pattern in ("*.app", "*/*.app"):
            try:
                found += sorted(base.glob(pattern))
            except OSError:
                continue
    return found


def bundle_exe(app: Path) -> Path | None:
    """the program inside a .app, as its Info.plist names it"""
    import plistlib
    macos = app / "Contents" / "MacOS"
    try:
        with open(app / "Contents" / "Info.plist", "rb") as fh:
            name = plistlib.load(fh).get("CFBundleExecutable")
        if name and (macos / name).is_file():
            return macos / name
    except (OSError, ValueError):
        pass
    try:
        return next((p for p in sorted(macos.iterdir()) if p.is_file() and os.access(p, os.X_OK)), None)
    except OSError:
        return None


def _mac(apps: list[Path] | None = None) -> list[Slicer]:
    apps = mac_apps() if apps is None else apps
    found = []
    for label, pattern in MAC:
        app = next((a for a in apps if re.search(pattern, a.stem, re.IGNORECASE)), None)
        exe = bundle_exe(app) if app else None
        if exe:
            found.append(Slicer(label, exe, app=app))
    return found


def find_slicers() -> list[Slicer]:
    if sys.platform == "win32":
        return _windows()
    if sys.platform == "darwin":
        return _mac()
    if sys.platform.startswith("linux"):
        return _linux()
    return []


# creality print's command line opens and then sits there, so it can't test slice
CAN_TEST = ("Flash Studio", "OrcaSlicer")


def test_slicer(slicers: dict[str, Slicer], target=None) -> Slicer | None:
    """the slicer used for test slicing: the first of the target's slicers that can
    slice from the command line (flash studio for flashforge printers). None for a
    printer only creality print has profiles for"""
    wanted = target.slicers if target is not None else CAN_TEST
    for name in [n for n in wanted if n in CAN_TEST]:
        if name in slicers:
            return slicers[name]
    return None


def open_in(slicer: Slicer, file: Path) -> subprocess.Popen | None:
    """start the slicer on the file. returns the process, so a second click can tell
    it's still open (none on a mac, where the running copy is reused anyway)"""
    if sys.platform == "darwin" and slicer.app:
        # hands the file to the app like a double-click, reusing a running copy
        subprocess.Popen(["open", "-a", str(slicer.app), str(Path(file).resolve())],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return None
    flags = 0
    extra: dict = {}
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        extra["start_new_session"] = True
    return subprocess.Popen(slicer.command(str(Path(file).resolve())), cwd=str(Path(file).parent),
                     creationflags=flags, close_fds=True, env=outside_env(), **extra,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# set by the AppImage runtime around PlateShift; another AppImage (OrcaSlicer) that
# inherits them looks for its own files in PlateShift's place
_APPIMAGE_VARS = ("APPDIR", "APPIMAGE", "ARGV0", "OWD")


def outside_env() -> dict[str, str] | None:
    """the environment for programs PlateShift starts: as it was before the bundled
    app changed it (pyinstaller points the library paths at its own copies). None:
    nothing to undo"""
    if not getattr(sys, "frozen", False) or sys.platform == "win32":
        return None
    env = dict(os.environ)
    for name in _APPIMAGE_VARS:
        env.pop(name, None)
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        original = env.pop(f"{name}_ORIG", None)
        if original is not None:
            env[name] = original
        else:
            env.pop(name, None)
    return env


def _select_in_explorer(file: Path) -> bool:
    """the shell's own 'show in folder': it reuses an explorer window already open on
    that folder, where explorer /select opens another one every time"""
    import ctypes
    from ctypes import wintypes
    shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
    ole32.CoInitialize(None)   # already done on this thread is fine too
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                                                   wintypes.DWORD]
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    pidl = shell32.ILCreateFromPathW(str(file))
    if not pidl:
        return False
    try:
        return shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0
    finally:
        shell32.ILFree(pidl)


def show_in_folder(file: Path) -> bool:
    file = Path(file).resolve()
    try:
        if sys.platform == "win32":
            try:
                if _select_in_explorer(file):
                    return True
            except (OSError, AttributeError):
                pass
            subprocess.Popen(["explorer", "/select,", str(file)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(file)])
        else:
            subprocess.Popen(["xdg-open", str(file.parent)], start_new_session=True, env=outside_env(),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False  # no file manager helper (e.g. a minimal linux install)
    return True
