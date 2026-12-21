from __future__ import annotations

from collections.abc import Callable


class TrayIcon:
    def __init__(self, status: Callable[[], str], toggle: Callable[[], None],
                 stop: Callable[[], None], quit_: Callable[[], None], *, gui: bool = True) -> None:
        self._status, self._toggle, self._stop, self._quit = status, toggle, stop, quit_
        self.gui = gui
        self.icon = None

    def start(self) -> None:
        if not self.gui or self.icon is not None:
            return
        try:
            import pystray
            from PIL import Image, ImageDraw

            image = Image.new("RGB", (64, 64), "#20304a")
            ImageDraw.Draw(image).polygon(((9, 32), (55, 11), (41, 54), (31, 38)), fill="#8eeaff")
            item = pystray.MenuItem
            menu = pystray.Menu(
                item(lambda _: f"Estado: {self._status()}", None, enabled=False),
                item("Mostrar/ocultar painel", lambda: self._toggle()),
                item("Parar", lambda: self._stop()),
                item("Sair", lambda: self._quit()),
            )
            icon = pystray.Icon("flyboard", image, "Flyboard", menu)
            icon.run_detached()
            self.icon = icon
        except (ImportError, OSError, RuntimeError, NotImplementedError):
            return

    def close(self) -> None:
        if self.icon is not None:
            self.icon.stop()
            self.icon = None
