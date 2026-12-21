from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from threading import Event, RLock

from flyboard.core.safety import CancelToken


class OverlayState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    ACTING = "acting"
    CONFIRMING = "confirming"
    COMPOSING = "composing"
    STOPPED = "stopped"


STATE_LABELS = dict(zip(OverlayState, (
    "Em espera", "Ouvindo", "Agindo", "Confirmação", "Compondo", "Parado",
)))


class RequestCancelToken(CancelToken):
    def reset(self) -> None:
        # Kernel also resets before inserting an approved draft. Only a new request may clear a stop.
        pass

    def begin_request(self) -> bool:
        super().reset()
        return True


@dataclass
class _Confirmation:
    done: Event = field(default_factory=Event)
    approved: bool = False


class OverlayIO:
    def __init__(self, cancel: CancelToken | None = None, *,
                 listener: Callable[[OverlayState], None] | None = None) -> None:
        self.cancel = cancel if cancel is not None else CancelToken()
        self.listener = listener
        self.state = OverlayState.IDLE
        self.draft = ""
        self.pending_prompt = ""
        self.notifications: list[str] = []
        self._lock = RLock()
        self._pending: _Confirmation | None = None

    def _set_state(self, state: OverlayState) -> None:
        if self.state != state:
            self.state = state
            if self.listener:
                self.listener(state)

    def set_state(self, state: OverlayState) -> None:
        with self._lock:
            if not self.cancel.cancelled and self._pending is None:
                self._set_state(state)

    def begin_request(self, state: OverlayState, prepare: Callable[[], bool]) -> bool:
        with self._lock:
            if self._pending is not None or not prepare():
                return False
            self._set_state(state)
            return True

    def confirm(self, prompt: str) -> bool:
        with self._lock:
            if self.cancel.cancelled or self._pending is not None:
                return False
            previous = self.state
            pending = self._pending = _Confirmation()
            self.pending_prompt = prompt
            if previous == OverlayState.COMPOSING:
                _, _, self.draft = prompt.partition("\n")
            self._set_state(OverlayState.CONFIRMING)

        while not pending.done.wait(0.02) and not self.cancel.cancelled:
            pass
        with self._lock:
            approved = pending.approved and not self.cancel.cancelled
            self._pending = None
            self.pending_prompt = self.draft = ""
            self._set_state(OverlayState.STOPPED if self.cancel.cancelled else previous)
            return approved

    def submit_confirm(self, approved: bool) -> bool:
        with self._lock:
            pending = self._pending
            if pending is None or pending.done.is_set() or self.cancel.cancelled:
                return False
            pending.approved = approved
            pending.done.set()
            return True

    def trigger_stop(self) -> None:
        with self._lock:
            self.cancel.cancel()
            if self._pending is not None:
                self._pending.done.set()
            self._set_state(OverlayState.STOPPED)

    def notify(self, message: str) -> None:
        with self._lock:
            self.notifications.append(message)

    def snapshot(self) -> tuple[OverlayState, str, str, str]:
        with self._lock:
            last_message = self.notifications[-1] if self.notifications else ""
            return self.state, self.pending_prompt, self.draft, last_message


class TkOverlayView:
    @classmethod
    def create(cls, io: OverlayIO, gui: bool = True) -> TkOverlayView | None:
        if not gui:
            return None
        try:
            import tkinter as tk
        except ImportError:
            return None
        root = None
        try:
            root = tk.Tk()
            return cls(root, tk, io)
        except (tk.TclError, OSError):
            if root is not None:
                root.destroy()
            return None

    def __init__(self, root, tk, io: OverlayIO) -> None:
        self.root, self.io = root, io
        self.visible = False
        root.withdraw()
        root.title("Flyboard")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.geometry("+20+20")
        self.label = tk.Label(root, justify="left", wraplength=440, padx=10, pady=8)
        self.label.pack(fill="x")
        buttons = tk.Frame(root)
        buttons.pack(fill="x")
        self._button_procs = []
        use_native_buttons = sys.platform == "win32"
        self.yes = tk.Button(buttons, text="Sim (Alt+Y)", takefocus=False,
                             command=None if use_native_buttons else lambda: io.submit_confirm(True))
        self.no = tk.Button(buttons, text="Não (Alt+N)", takefocus=False,
                            command=None if use_native_buttons else lambda: io.submit_confirm(False))
        tk.Button(buttons, text="Parar", takefocus=False, command=io.trigger_stop).pack(side="right")
        if use_native_buttons:
            self._prevent_activation()
            self._install_win32_button(self.yes, True)
            self._install_win32_button(self.no, False)

    def _prevent_activation(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        parent = user32.GetParent
        parent.argtypes, parent.restype = (wintypes.HWND,), wintypes.HWND
        get_style, set_style = user32.GetWindowLongW, user32.SetWindowLongW
        get_style.argtypes, get_style.restype = (wintypes.HWND, ctypes.c_int), wintypes.LONG
        set_style.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        set_style.restype = wintypes.LONG
        self.root.update_idletasks()
        child = self.root.winfo_id()
        window = parent(child) or child
        ex_style, no_activate = -20, 0x08000000
        ctypes.set_last_error(0)
        previous = set_style(window, ex_style, get_style(window, ex_style) | no_activate)
        if not previous and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())

    def _install_win32_button(self, button, approved: bool) -> None:
        import ctypes
        from ctypes import wintypes

        hwnd = button.winfo_id()
        pointer = ctypes.c_size_t
        result = ctypes.c_ssize_t
        message_args = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        winproc = ctypes.WINFUNCTYPE(result, *message_args, pointer, pointer)
        comctl = ctypes.WinDLL("comctl32", use_last_error=True)
        install, remove, dispatch = comctl.SetWindowSubclass, comctl.RemoveWindowSubclass, comctl.DefSubclassProc
        install.argtypes, install.restype = (wintypes.HWND, winproc, pointer, pointer), wintypes.BOOL
        remove.argtypes, remove.restype = (wintypes.HWND, winproc, pointer), wintypes.BOOL
        dispatch.argtypes, dispatch.restype = message_args, result
        input_source = ctypes.windll.user32.GetCurrentInputMessageSource
        source = (wintypes.DWORD * 2)()
        button_down, button_up, destroy = 0x0201, 0x0202, 0x0082
        hardware = 1
        held = False

        @winproc
        def on_message(window, message, wparam, lparam, _id, _data):
            nonlocal held
            if message == button_down:
                held = bool(input_source(ctypes.byref(source)) and source[1] == hardware)
            elif message == button_up:
                x = ctypes.c_short(lparam & 0xffff).value
                y = ctypes.c_short((lparam >> 16) & 0xffff).value
                if (held and input_source(ctypes.byref(source)) and source[1] == hardware
                        and 0 <= x < button.winfo_width() and 0 <= y < button.winfo_height()):
                    self.io.submit_confirm(approved)
                held = False
            elif message == destroy:
                remove(window, on_message, 1)
            return dispatch(window, message, wparam, lparam)

        if not install(hwnd, on_message, 1, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        self._button_procs.append(on_message)

    def pump(self, visible: bool) -> None:
        state, prompt, draft, notification = self.io.snapshot()
        detail = (prompt.partition("\n")[0] + "\n" + draft) if draft else (prompt or notification)
        self.label.configure(text=f"Flyboard — {STATE_LABELS[state]}\n{detail}".rstrip())
        for button in (self.yes, self.no):
            if state == OverlayState.CONFIRMING:
                button.pack(side="left")
            else:
                button.pack_forget()
        if visible != self.visible:
            self.root.state("normal" if visible else "withdrawn")
            if visible and sys.platform == "win32":
                self._prevent_activation()
            self.visible = visible
        self.root.update()

    def close(self) -> None:
        self.root.destroy()
