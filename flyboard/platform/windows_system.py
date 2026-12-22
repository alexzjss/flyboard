"""Windows system actions. Native clients are loaded only when used."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

from flyboard.core.graph import norm
from flyboard.core.system import APPS, SystemResult
from flyboard.platform.base import ActionUnavailable

_APP_PATHS = {
    "edge": ("Microsoft/Edge/Application/msedge.exe",),
    "chrome": ("Google/Chrome/Application/chrome.exe",),
    "firefox": ("Mozilla Firefox/firefox.exe",),
    "brave": ("BraveSoftware/Brave-Browser/Application/brave.exe",),
}
_SPOTIFY_PACKAGE = r"shell:AppsFolder\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"
_SEARCH_PROCESSES = {"searchhost.exe", "searchapp.exe", "searchui.exe"}


def _launch_target(app: str) -> str | None:
    import winreg

    exe = APPS[app]
    if app in {"explorer", "notepad"}:
        return str(Path(os.environ["SystemRoot"]) / exe)
    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    path = Path(os.path.expandvars(winreg.QueryValue(handle, None).strip('"')))
                if path.is_absolute() and path.name.lower() == exe and path.is_file():
                    return str(path)
            except OSError:
                pass
    for root in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if root in os.environ:
            for relative in _APP_PATHS.get(app, ()):
                path = Path(os.environ[root]) / relative
                if path.is_file():
                    return str(path)
    if app == "spotify":
        if root := os.environ.get("APPDATA"):
            path = Path(root) / "Spotify" / "Spotify.exe"
            if path.is_file():
                return str(path)
        return _SPOTIFY_PACKAGE
    return None


def _until(cancel, predicate, seconds: float = 3):
    deadline = time.monotonic() + seconds
    while True:
        cancel.check()
        if found := predicate():
            return found
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


def app_action(platform, app: str, launch: bool) -> SystemResult:
    win = platform._win
    exe = APPS[app]

    def active():
        hwnd, _ = win.window()
        if win.process_name(hwnd) == exe and win.is_app_window(hwnd):
            return hwnd
        return None

    platform.cancel.check()
    if active():
        return SystemResult.VERIFIED
    candidates = win.app_windows(exe)
    if len(candidates) > 1:
        return SystemResult.UNAVAILABLE
    if candidates:
        win.activate(candidates[0])
    elif launch and (target := _launch_target(app)):
        try:
            os.startfile(target)
        except OSError:
            return SystemResult.UNAVAILABLE
    else:
        return SystemResult.UNAVAILABLE
    return SystemResult.VERIFIED if _until(platform.cancel, active) else SystemResult.UNVERIFIED


def search(platform, query: str) -> SystemResult:
    def searchbox():
        graph = platform.snapshot()
        box = graph.focused
        hwnd, _ = platform._win.window()
        if box and box.role == "textbox" and "editable" in box.states and "password" not in box.states \
                and platform._win.process_name(hwnd) in _SEARCH_PROCESSES:
            return box
        return None

    platform.press("win+s")
    if not _until(platform.cancel, searchbox):
        return SystemResult.UNVERIFIED
    try:
        platform.press("ctrl+a")
        if not searchbox():
            return SystemResult.UNVERIFIED
        platform.insert_text(query)
    except ActionUnavailable:
        return SystemResult.UNVERIFIED
    return (SystemResult.VERIFIED if _until(platform.cancel, lambda: (
        (box := searchbox()) is not None and box.value is not None and norm(box.value) == norm(query)
    )) else SystemResult.UNVERIFIED)


@contextmanager
def _audio_endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        yield AudioUtilities.GetSpeakers().EndpointVolume
    finally:
        comtypes.CoUninitialize()


def volume(value: int | str) -> SystemResult:
    dispatched = False
    try:
        with _audio_endpoint() as endpoint:
            if isinstance(value, int):
                scalar = value / 100
                endpoint.SetMasterVolumeLevelScalar(scalar, None)
                dispatched = True
                verified = abs(endpoint.GetMasterVolumeLevelScalar() - scalar) <= 0.005
            else:
                muted = value == "mute"
                endpoint.SetMute(muted, None)
                dispatched = True
                verified = bool(endpoint.GetMute()) == muted
    except (ImportError, AttributeError, OSError):
        return SystemResult.UNVERIFIED if dispatched else SystemResult.UNAVAILABLE
    return SystemResult.VERIFIED if verified else SystemResult.UNVERIFIED
