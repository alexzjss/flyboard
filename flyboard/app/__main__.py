from __future__ import annotations

import argparse
import sys
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from queue import SimpleQueue
from threading import Thread

from flyboard import config
from flyboard.app import FlyboardApp, OverlayState, PynputHotkeyBackend
from flyboard.app.build import build
from flyboard.kernel import Outcome
from flyboard.speech import COMMAND, COMPOSE, DICTATION, Utterance

DEFAULT_CALIBRATION = Path(__file__).resolve().parents[2] / "configs" / "holo-fly-l9-q4_k_m-calibration.json"


def _print_result(future: Future[Outcome | None]) -> None:
    error = future.exception()
    if error is not None:
        print(f"Falha: {error}", flush=True)
        return
    outcome = future.result()
    if outcome is None:
        print("Pedido não aceito: há outro pedido em andamento ou o Flyboard está parado.", flush=True)
    else:
        print(f"{'Concluído' if outcome.ok else 'Falhou: ' + outcome.reason} | "
              f"{outcome.layer or 'L4'} | {outcome.ms:.1f} ms", flush=True)


def _console(app: FlyboardApp) -> None:
    print("Digite um comando, d: para ditado, c: para composição, :sim/:não para confirmar, "
          ":parar para interromper ou :sair para sair.", flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        if line == ":sair":
            app.request_quit()
            break
        if line == ":parar":
            app.overlay.trigger_stop()
        elif line in {":sim", ":não"}:
            if not app.overlay.submit_confirm(line == ":sim"):
                print("Nenhuma confirmação pendente.", flush=True)
        else:
            mode = {"d:": DICTATION, "c:": COMPOSE}.get(line[:2], COMMAND)
            app.submit(Utterance(line if mode == COMMAND else line[2:].lstrip(), mode)).add_done_callback(_print_result)


def _console_prompts(prompts: SimpleQueue[str]) -> None:
    while True:
        print(prompts.get(), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m flyboard.app", description="Processo residente do Flyboard.")
    parser.add_argument("--platform", default="auto", choices=("auto", "browser", "windows"))
    parser.add_argument("--url", help="Página ou arquivo HTML a abrir no navegador.")
    parser.add_argument("--headed", action="store_true", help="Mostrar a janela do navegador.")
    parser.add_argument("--skills", default=".flyboard/skills", help="Diretório da biblioteca de habilidades.")
    parser.add_argument("--journal", default=".flyboard/journal.jsonl", help="Caminho para o diário local.")
    parser.add_argument("--llama-port", type=int, default=config.LLAMA_PORT, help="Porta do servidor llama.cpp local.")
    parser.add_argument("--stt-model", type=Path, help="Pasta do modelo faster-whisper (CTranslate2).")
    parser.add_argument("--stt-device", choices=("cpu", "cuda"), default="cpu", help="Dispositivo do STT.")
    parser.add_argument("--calibration", type=Path,
                        default=DEFAULT_CALIBRATION if DEFAULT_CALIBRATION.is_file() else None,
                        help="Calibração do modelo local (padrão: L9 Q4_K_M).")
    parser.add_argument("--no-gui", action="store_true", help="Não abrir painel nem bandeja.")
    args = parser.parse_args()
    platform_name = args.platform
    if platform_name == "auto" and (args.url or args.headed):
        platform_name = "browser"
    options = {}
    if platform_name == "browser" or (platform_name == "auto" and sys.platform != "win32"):
        url = args.url and (Path(args.url).resolve().as_uri() if Path(args.url).is_file() else args.url)
        options = {"url": url, "headless": not args.headed}

    assemble = partial(build, platform=platform_name, platform_options=options, skills=args.skills,
                       journal=args.journal, llama_port=args.llama_port, stt_model=args.stt_model,
                       stt_device=args.stt_device, calibration=args.calibration)
    app = FlyboardApp(lambda io, cancel: assemble(io, cancel=cancel), gui=not args.no_gui,
                      hotkey_backend=PynputHotkeyBackend.create())
    try:
        app.start()
        if sys.stdin.isatty():
            prompts: SimpleQueue[str] = SimpleQueue()

            def show_prompt(state: OverlayState) -> None:
                if state == OverlayState.CONFIRMING:
                    prompts.put(app.overlay.pending_prompt)

            app.overlay.listener = show_prompt
            Thread(target=_console_prompts, args=(prompts,), name="flyboard-prompts", daemon=True).start()
            Thread(target=_console, args=(app,), name="flyboard-console", daemon=True).start()
        app.run()
    except KeyboardInterrupt:
        pass
    except NotImplementedError as error:
        parser.exit(1, f"Plataforma indisponível nesta versão: {error}\n")
    finally:
        app.close()


if __name__ == "__main__":
    main()
