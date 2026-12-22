from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from flyboard import config
from flyboard.app import HotkeyManager, OverlayIO, PynputHotkeyBackend, TkOverlayView
from flyboard.app.build import build
from flyboard.bench import browser_desktop, run_scenarios
from flyboard.core.safety import Cancelled
from flyboard.journal import Journal
from flyboard.kernel import Outcome


def _show(name: str, outcome: Outcome, pause: bool = False) -> None:
    methods = ", ".join(t.method for t in outcome.traces if t.verified)
    status = f"verificado ({methods})" if outcome.ok and methods else "não verificado"
    print(f"{name} | {outcome.layer} | {outcome.ms:.1f} ms | {status}", flush=True)
    if pause:
        time.sleep(1)


def _foreground_title() -> str:
    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32
    foreground = user.GetForegroundWindow
    foreground.restype, foreground.argtypes = wintypes.HWND, ()
    get_title = user.GetWindowTextW
    get_title.restype, get_title.argtypes = ctypes.c_int, (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    title = ctypes.create_unicode_buffer(512)
    get_title(foreground(), title, len(title))
    return title.value


def _activate_demo_window(title: str) -> bool:
    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32
    user.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    handles = []

    @callback
    def collect(hwnd, _):
        caption = ctypes.create_unicode_buffer(512)
        if (user.IsWindowVisible(hwnd) and user.GetWindowTextW(hwnd, caption, len(caption))
                and caption.value.startswith(title + " - ")):
            handles.append(hwnd)
        return True

    user.EnumWindows(collect, 0)
    if len(handles) != 1:
        return False
    user.SetForegroundWindow(handles[0])
    if title not in _foreground_title():
        user.keybd_event(0x12, 0, 0, 0)
        user.keybd_event(0x12, 0, 2, 0)
        user.SetForegroundWindow(handles[0])
    return True


def _open_edge_form(page, platform, cancel, url: str, title: str, *, timeout: float = 30) -> None:
    page.goto(url)
    page.evaluate("(title) => { document.title = title; }", title)
    page.bring_to_front()
    deadline = time.perf_counter() + timeout
    attempted = prompted = False
    while time.perf_counter() < deadline:
        cancel.check()
        if title in _foreground_title():
            ready = any(n.name == "Nome" and n.role == "textbox" for n in platform.snapshot())
            if ready and title in _foreground_title():
                return
        elif not attempted and _activate_demo_window(title):
            attempted = True
        elif not prompted and attempted:
            print(f'Traga a janela do Edge com o título "{title}" para o primeiro plano.', flush=True)
            prompted = True
        time.sleep(0.02)
    raise RuntimeError("O formulário da demo não apareceu no Edge em primeiro plano.")


def _windows_demo() -> None:
    backend = PynputHotkeyBackend.create()
    if backend is None:
        raise RuntimeError("Teclas globais indisponíveis. Instale pynput antes de rodar a demo nativa.")
    overlay = OverlayIO()
    view = TkOverlayView.create(overlay)
    hotkeys = HotkeyManager(backend, on_ptt=lambda _mode, _pressed: None, on_confirm=overlay.submit_confirm,
                            on_stop=overlay.trigger_stop)

    def confirm(prompt: str) -> bool:
        print(f"{prompt} Use {config.CONFIRM_YES.upper()} ou {config.CONFIRM_NO.upper()} "
              "sem sair da janela alvo.", flush=True)
        return overlay.confirm(prompt)

    def run() -> None:
        from playwright.sync_api import sync_playwright

        product = build(overlay, platform="windows", cancel=overlay.cancel)
        try:
            with sync_playwright() as playwright, playwright.chromium.launch(
                channel="msedge", headless=False,
                args=["--force-renderer-accessibility", "--disable-features=Translate,msEdgeTranslate"],
            ) as browser:
                page = browser.new_page(no_viewport=True)
                title = f"Flyboard Demo · {uuid4().hex[:8]}"

                def open_page(url: str) -> None:
                    _open_edge_form(page, product.platform, product.cancel, url, title)

                run_scenarios(product.platform, Journal(), on_scenario=_show, confirm=confirm,
                              cancel=product.cancel, open_page=open_page)
        finally:
            product.close()

    try:
        hotkeys.start()
        with ThreadPoolExecutor(max_workers=1) as worker:
            result = worker.submit(run)
            try:
                while not result.done():
                    if view:
                        view.pump(True)
                    time.sleep(0.02)
            finally:
                overlay.trigger_stop()
            result.result()
    finally:
        hotkeys.stop()
        if view:
            view.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Executa os quatro cenários da demo com dublês locais.")
    parser.add_argument("--platform", choices=("browser", "windows"), default="browser")
    parser.add_argument("--headed", action="store_true", help="Mostrar o Chromium (modo browser).")
    parser.add_argument("--record-video", type=Path, metavar="DIR", help="Salvar vídeo WebM do Chromium em DIR.")
    args = parser.parse_args()
    if args.platform == "windows":
        if sys.platform != "win32":
            parser.error("O backend nativo requer Windows.")
        if args.record_video:
            parser.error("No modo nativo, grave com o Windows conforme scripts/DEMO_SCRIPT.md.")
        try:
            _windows_demo()
        except Cancelled:
            parser.exit(1, "Demo interrompida pelo usuário.\n")
        except (NotImplementedError, RuntimeError) as error:
            parser.exit(1, f"Não foi possível concluir a demo nativa: {error}\n")
        return

    with browser_desktop(args.headed, args.record_video) as platform:
        run_scenarios(platform, Journal(), on_scenario=lambda name, outcome: _show(
            name, outcome, pause=args.headed or args.record_video is not None))
    if args.record_video:
        print(f"Vídeo do Chromium salvo em {args.record_video.resolve()}.")


if __name__ == "__main__":
    main()
