from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Protocol

from flyboard import config

KeyHandler = Callable[[str, bool], None]


class HotkeyBackend(Protocol):
    def start(self, chords: tuple[str, ...], handler: KeyHandler) -> None: ...
    def stop(self) -> None: ...


class SyntheticHotkeyBackend:
    def __init__(self) -> None:
        self.handler: KeyHandler | None = None
        self.chords: tuple[str, ...] = ()

    def start(self, chords: tuple[str, ...], handler: KeyHandler) -> None:
        self.chords, self.handler = chords, handler

    def stop(self) -> None:
        self.handler = None

    def emit(self, chord: str, pressed: bool = True) -> None:
        handler = self.handler
        if handler and chord in self.chords:
            handler(chord, pressed)


class PynputHotkeyBackend:
    def __init__(self, keyboard, platform: str = sys.platform, quartz=None) -> None:
        self.keyboard, self.platform, self.quartz = keyboard, platform, quartz
        self.listener = None

    @classmethod
    def create(cls) -> PynputHotkeyBackend | None:
        if sys.platform not in ("win32", "darwin"):
            return None
        try:
            from pynput import keyboard

            quartz = None
            if sys.platform == "darwin":
                import Quartz as quartz
        except (ImportError, OSError):
            return None
        return cls(keyboard, sys.platform, quartz)

    def start(self, keys: tuple[str, ...], handler: KeyHandler) -> None:
        codes = {getattr(self.keyboard.Key, key).value.vk: key for key in keys
                 if hasattr(self.keyboard.Key, key)}
        down: set[str] = set()

        def dispatch(key: str, pressed: bool) -> None:
            if key == config.STOP:
                if pressed:
                    handler(key, True)
                return
            if pressed and key not in down:
                down.add(key)
                handler(key, True)
            elif not pressed and key in down:
                down.remove(key)
                handler(key, False)

        def win32_filter(message, data):
            key = codes.get(data.vkCode)
            if key is None or message not in (0x100, 0x101, 0x104, 0x105):
                return True
            try:
                if not data.flags & 0x12:
                    dispatch(key, message in (0x100, 0x104))
            finally:
                listener.suppress_event()
            return False

        def darwin_intercept(event_type, event):
            quartz = self.quartz
            key = codes.get(quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventKeycode))
            if key is None or event_type not in (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp):
                return event
            if not quartz.CGEventGetIntegerValueField(event, quartz.kCGEventSourceUnixProcessID):
                dispatch(key, event_type == quartz.kCGEventKeyDown)
            return None

        if self.platform == "win32":
            listener = self.keyboard.Listener(win32_event_filter=win32_filter)
        else:
            listener = self.keyboard.Listener(darwin_intercept=darwin_intercept)
        listener.start()
        self.listener = listener

    def stop(self) -> None:
        if self.listener is not None:
            self.listener.stop()
            self.listener = None


class HotkeyManager:
    def __init__(self, backend: HotkeyBackend, *, on_ptt: KeyHandler,
                 on_confirm: Callable[[bool], bool], on_stop: Callable[[], None],
                 on_mute: Callable[[], None] | None = None) -> None:
        self.backend = backend
        self.on_ptt, self.on_confirm, self.on_stop = on_ptt, on_confirm, on_stop
        self.on_mute = on_mute

    def start(self) -> None:
        keys = (*config.PUSH_TO_TALK, config.CONFIRM_YES, config.CONFIRM_NO, config.STOP)
        self.backend.start((*keys, config.MUTE_LISTENING) if self.on_mute else keys, self._dispatch)

    def stop(self) -> None:
        self.backend.stop()

    def _dispatch(self, key: str, pressed: bool) -> None:
        if key in config.PUSH_TO_TALK:
            self.on_ptt(config.PUSH_TO_TALK[key], pressed)
        elif pressed and key == config.STOP:
            self.on_stop()
        elif pressed and key == config.MUTE_LISTENING and self.on_mute:
            self.on_mute()
        elif pressed and key in (config.CONFIRM_YES, config.CONFIRM_NO):
            self.on_confirm(key == config.CONFIRM_YES)
