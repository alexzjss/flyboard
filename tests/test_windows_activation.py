from types import SimpleNamespace
from unittest.mock import Mock

from flyboard.core.safety import CancelToken
from flyboard.core.system import SystemResult
from flyboard.platform.windows import _Win32
from flyboard.platform.windows_system import app_action


def test_focus_retries_after_foreground_lock(monkeypatch):
    win = _Win32.__new__(_Win32)
    foreground = 1
    attempts = []

    def set_foreground(hwnd):
        nonlocal foreground
        attempts.append(hwnd)
        if win.send.called:
            foreground = hwnd
        return foreground == hwnd

    win.user = SimpleNamespace(IsIconic=lambda hwnd: False, GetForegroundWindow=lambda: foreground,
                               SetForegroundWindow=set_foreground)
    win.send = Mock()
    win.window = lambda: (foreground, None)
    win.process_name = lambda hwnd: {1: "explorer.exe", 2: "chrome.exe"}[hwnd]
    win.is_app_window = lambda hwnd, exe: win.process_name(hwnd) == exe
    win.app_windows = lambda exe: [2]
    monkeypatch.setattr("flyboard.platform.windows_system._until", lambda cancel, check: check())

    assert app_action(SimpleNamespace(_win=win, cancel=CancelToken()), "chrome", False) is SystemResult.VERIFIED
    assert attempts == [2, 2]
    assert [(key.data.keyboard.vk, key.data.keyboard.flags) for key in win.send.call_args.args[0]] == [
        (0x12, 0), (0x12, 2),
    ]


def test_app_focus_accepts_enabled_modal_of_the_requested_root_owner():
    win = _Win32.__new__(_Win32)
    win.window = lambda: (2, None)
    win.user = SimpleNamespace(IsWindowVisible=lambda hwnd: True, IsWindowEnabled=lambda hwnd: hwnd == 2,
                               GetWindow=lambda hwnd, relation: 1 if hwnd == 2 else 0,
                               GetAncestor=lambda hwnd, relation: 1)
    win.window_class = lambda hwnd: {1: "Notepad", 2: "#32770"}[hwnd]
    win.process_name = lambda hwnd: {1: "notepad.exe", 2: "dialoghost.exe"}[hwnd]
    win.app_windows = lambda exe: []
    platform = SimpleNamespace(_win=win, cancel=CancelToken())

    assert app_action(platform, "notepad", False) is SystemResult.VERIFIED
    win.user.IsWindowEnabled = lambda hwnd: False
    assert app_action(platform, "notepad", False) is SystemResult.UNAVAILABLE
