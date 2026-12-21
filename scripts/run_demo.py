from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from flyboard import config
from flyboard.app import HotkeyManager, OverlayIO, PynputHotkeyBackend
from flyboard.app.build import build
from flyboard.bench import browser_desktop, run_scenarios
from flyboard.core.safety import Cancelled
from flyboard.journal import Journal
from flyboard.kernel import Outcome


def _show(name: str, outcome: Outcome, pause: bool = False) -> None:
    methods = ", ".join(t.method for t in outcome.traces if t.verified)
    print(f"{name} | {outcome.layer} | verificado ({methods})", flush=True)
    if pause:
        time.sleep(1)


def _windows_demo() -> None:
    backend = PynputHotkeyBackend.create()
    if backend is None:
        raise RuntimeError("Teclas globais indisponíveis. Instale pynput antes de rodar a demo nativa.")
    overlay = OverlayIO()
    hotkeys = HotkeyManager(backend, on_ptt=lambda _mode, _pressed: None, on_confirm=overlay.submit_confirm,
                            on_stop=overlay.trigger_stop)
    product = build(overlay, platform="windows", cancel=overlay.cancel)

    def confirm(prompt: str) -> bool:
        print(f"{prompt} Use {config.CONFIRM_YES.upper()} ou {config.CONFIRM_NO.upper()} "
              "sem sair da janela alvo.", flush=True)
        return overlay.confirm(prompt)

    try:
        hotkeys.start()
        run_scenarios(product.platform, Journal(), on_scenario=_show, confirm=confirm, cancel=product.cancel)
    finally:
        hotkeys.stop()
        product.close()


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
