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
            app.stop()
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
    parser.add_argument("--trajectories", type=Path, help="Ativa o registro redigido de trajetórias em JSONL.")
    parser.add_argument("--llama-port", type=int, default=config.LLAMA_PORT, help="Porta do servidor de texto.")
    parser.add_argument("--vision-port", type=int, default=config.VISION_PORT, help="Porta do servidor de visão.")
    parser.add_argument("--single-server", action="store_true", help="Usa um único servidor com LoRAs por requisição.")
    parser.add_argument("--stt-model", type=Path, help="Pasta do modelo faster-whisper (CTranslate2).")
    parser.add_argument("--stt-device", choices=("cpu", "cuda"), default="cpu", help="Dispositivo do STT.")
    parser.add_argument("--calibration", type=Path,
                        help="Sobrescreve a calibração padrão do modo de servidor escolhido.")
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
                       stt_device=args.stt_device, calibration=args.calibration,
                       vision_port=args.vision_port, single_server=args.single_server,
                       trajectories=args.trajectories)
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
