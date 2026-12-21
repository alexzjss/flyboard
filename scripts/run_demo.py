from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flyboard import config
from flyboard.app import HotkeyManager, OverlayIO, PynputHotkeyBackend, TkOverlayView
from flyboard.app.build import build
from flyboard.bench import DICTATION_TEXT, browser_desktop, run_scenarios
from flyboard.core.safety import Cancelled
from flyboard.journal import Journal
from flyboard.kernel import Outcome


def _show(name: str, outcome: Outcome, pause: bool = False) -> None:
    methods = ", ".join(t.method for t in outcome.traces if t.verified)
    print(f"{name} | {outcome.layer} | {outcome.ms:.1f} ms | verificado ({methods})", flush=True)
    if pause:
        time.sleep(1)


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

                def open_page(url: str) -> None:
                    page.goto(url)
                    page.bring_to_front()
                    deadline = time.perf_counter() + 5
                    while time.perf_counter() < deadline:
                        product.cancel.check()
                        if any(n.name == "Nome" and n.role == "textbox" for n in product.platform.snapshot()):
                            return
                        time.sleep(0.02)
                    raise RuntimeError("O formulário da demo não apareceu no Edge em primeiro plano.")

                run_scenarios(product.platform, Journal(), on_scenario=_show, confirm=confirm,
                              cancel=product.cancel, open_page=open_page, dictation_text=DICTATION_TEXT.splitlines()[0])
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
