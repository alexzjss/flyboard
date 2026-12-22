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
    win.is_app_window = lambda hwnd: True
    win.app_windows = lambda exe: [2]
    monkeypatch.setattr("flyboard.platform.windows_system._until", lambda cancel, check: check())

    assert app_action(SimpleNamespace(_win=win, cancel=CancelToken()), "chrome", False) is SystemResult.VERIFIED
    assert attempts == [2, 2]
    assert [(key.data.keyboard.vk, key.data.keyboard.flags) for key in win.send.call_args.args[0]] == [
        (0x12, 0), (0x12, 2),
    ]
