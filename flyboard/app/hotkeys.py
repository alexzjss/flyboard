from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from flyboard.speech import COMMAND, COMPOSE, DICTATION

DEFAULT_BINDINGS = {
    DICTATION: "ctrl+alt+d",
    COMMAND: "ctrl+alt+c",
    COMPOSE: "ctrl+alt+w",
    "yes": "alt+y",
    "no": "alt+n",
    "stop": "ctrl+shift+escape",
}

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
    def __init__(self, keyboard) -> None:
        self.keyboard = keyboard
        self.listener = None

    @classmethod
    def create(cls) -> PynputHotkeyBackend | None:
        try:
            from pynput import keyboard
        except (ImportError, OSError):
            return None
        return cls(keyboard)

    def start(self, chords: tuple[str, ...], handler: KeyHandler) -> None:
        keyboard = self.keyboard
        aliases = {"ctrl": "<ctrl>", "alt": "<alt>", "shift": "<shift>", "escape": "<esc>"}
        bindings = {
            chord: frozenset(keyboard.HotKey.parse("+".join(aliases.get(k, k) for k in chord.split("+"))))
            for chord in chords
        }
        down, active = set(), set()

        def update(key, pressed):
            key = listener.canonical(key)
            (down.add if pressed else down.discard)(key)
            for chord, keys in bindings.items():
                held = keys <= down
                if held and chord not in active:
                    active.add(chord)
                    handler(chord, True)
                elif not held and chord in active:
                    active.remove(chord)
                    handler(chord, False)

        def physical_only(_message, data):
            return not data.flags & 0x12

        listener = keyboard.Listener(on_press=lambda key: update(key, True),
                                     on_release=lambda key: update(key, False),
                                     win32_event_filter=physical_only)
        listener.start()
        self.listener = listener

    def stop(self) -> None:
        if self.listener is not None:
            self.listener.stop()
            self.listener = None


class HotkeyManager:
    def __init__(self, backend: HotkeyBackend, *, on_ptt: KeyHandler,
                 on_confirm: Callable[[bool], bool], on_stop: Callable[[], None],
                 bindings: Mapping[str, str] | None = None) -> None:
        self.backend = backend
        self.on_ptt, self.on_confirm, self.on_stop = on_ptt, on_confirm, on_stop
        self.bindings = dict(DEFAULT_BINDINGS if bindings is None else bindings)
        self._actions = {chord: action for action, chord in self.bindings.items()}

    def start(self) -> None:
        self.backend.start(tuple(self._actions), self._dispatch)

    def stop(self) -> None:
        self.backend.stop()

    def _dispatch(self, chord: str, pressed: bool) -> None:
        action = self._actions.get(chord)
        if action in (DICTATION, COMMAND, COMPOSE):
            self.on_ptt(action, pressed)
        elif pressed and action == "stop":
            self.on_stop()
        elif pressed and action in ("yes", "no"):
            self.on_confirm(action == "yes")
