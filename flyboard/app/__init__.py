from typing import TYPE_CHECKING

from flyboard.app.hotkeys import (
    HotkeyManager,
    PynputHotkeyBackend,
    SyntheticHotkeyBackend,
)
from flyboard.app.overlay import OverlayIO, OverlayState, TkOverlayView
from flyboard.app.shell import FlyboardApp
from flyboard.app.tray import TrayIcon

if TYPE_CHECKING:
    from flyboard.app.build import Product

__all__ = [
    "FlyboardApp", "HotkeyManager", "OverlayIO", "OverlayState", "Product", "PynputHotkeyBackend",
    "SyntheticHotkeyBackend", "TkOverlayView", "TrayIcon",
]


def __getattr__(name: str):
    if name == "Product":
        from flyboard.app.build import Product

        return Product
    raise AttributeError(name)
