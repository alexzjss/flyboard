"""Platform abstraction: everything OS-specific lives behind this one protocol.

Threading: a Platform instance is used from a single thread (the kernel thread). Backends that
need their own threads (UIA event pump, audio) keep them internal and hand out immutable snapshots.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from flyboard.core.graph import Node, Rect, UIGraph


class ActionUnavailable(Exception):
    """The semantic route does not exist for this node (no pattern, stale id). Caller falls back."""


@runtime_checkable
class KillSwitch(Protocol):
    """Optional capability of a Platform that watches physical input (ticket B1).

    The stop key cancels the token at any time. Physical pointer movement cancels it only while
    armed: the interpreter arms around its own actions and disarms while the user answers a
    confirmation, so reaching for the mouse when idle, speaking or confirming is never a stop.
    """

    def arm(self, active: bool) -> None: ...


@runtime_checkable
class Platform(Protocol):
    name: str

    # --- perception -------------------------------------------------------------------------
    def snapshot(self) -> UIGraph:
        """Current graph of the foreground window. Must be cheap when nothing changed."""
        ...

    def wait_settled(self, quiet_ms: int = 30, timeout_ms: int = 1500) -> bool:
        """Block until no UI event arrived for `quiet_ms`. False if `timeout_ms` passed first."""
        ...

    def screenshot(self, region: Rect | None = None) -> bytes:
        """PNG of the foreground window (or a region of it, in graph coordinates)."""
        ...

    # --- semantic actions: no pointer, no focus stealing where the OS allows ------------------
    def open(self, target: str) -> None: ...
    def invoke(self, node: Node) -> None: ...
    def set_value(self, node: Node, text: str) -> None: ...
    def focus(self, node: Node) -> None: ...

    # --- synthesized input: the fallback, and the only route for dictation at the caret --------
    def insert_text(self, text: str) -> None:
        """Insert exact Unicode at the caret in one operation (never key by key)."""
        ...

    def press(self, keys: str) -> None:
        """Key chord in Fly notation: lower-case, `+`-joined, e.g. `ctrl+enter`."""
        ...

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> None: ...
    def scroll(self, x: int, y: int, dy: int) -> None: ...

    def close(self) -> None: ...
