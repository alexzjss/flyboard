"""`python -m flyboard`: a text REPL over the kernel, for trying things without a microphone.

    python -m flyboard --url tests/pages/form.html --skills .flyboard/skills
    > preencha Nome com João, E-mail com joao@exemplo.com.br e clique em Enviar
    > d: Olá, coração!          (dictation into the focused field)
    > :skills                    (list the library)   :tree  (print the UI graph)   :q
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from flyboard import platform as platforms
from flyboard.core.io import ConsoleIO
from flyboard.core.safety import CancelToken
from flyboard.dsl import dumps
from flyboard.journal import Journal
from flyboard.kernel import Kernel
from flyboard.skills import SkillStore


def main() -> None:
    parser = argparse.ArgumentParser(prog="flyboard", description=__doc__.splitlines()[0])
    parser.add_argument("--platform", default="auto", choices=("auto", "browser", "windows"))
    parser.add_argument("--url", help="browser platform: page or local HTML file to open")
    parser.add_argument("--headed", action="store_true", help="browser platform: show the window")
    parser.add_argument("--skills", default=".flyboard/skills")
    parser.add_argument("--journal", default=".flyboard/journal.jsonl")
    parser.add_argument("--doctor", action="store_true", help="print a snapshot timing and exit")
    args = parser.parse_args()

    options = {}
    if args.platform != "windows" and (args.platform == "browser" or args.url):
        args.platform = "browser"
        url = args.url and (Path(args.url).resolve().as_uri() if Path(args.url).exists() else args.url)
        options = {"url": url, "headless": not args.headed}
    cancel = CancelToken()
    platform = platforms.create(args.platform, cancel=cancel, **options)
    try:
        if args.doctor:
            began = time.perf_counter()
            graph = platform.snapshot()
            print(f"platform={platform.name} nodes={len(graph)} snapshot_ms={(time.perf_counter() - began) * 1000:.1f}")
            focused = graph.focused
            print(f"focus={focused.role} {focused.name!r}" if focused else "focus=none")
            for node in graph:
                print(f"{node.id} {node.role} {node.name!r} {sorted(node.states)}")
            return
        kernel = Kernel(platform, ConsoleIO(), store=SkillStore(args.skills), journal=Journal(args.journal),
                        cancel=cancel)
        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                break
            if line in {":q", ":quit"}:
                break
            if line == ":skills":
                print("\n".join(dumps(skill) for skill in kernel.store.skills.values()) or "(vazio)")
            elif line == ":tree":
                for node in platform.snapshot():
                    print(f"{node.id:>5} {node.role:<9} {node.name!r} {node.value!r} {sorted(node.states)}")
            elif line:
                outcome = kernel.dictate(line[2:]) if line.startswith("d:") else kernel.command(line)
                print(f"{'ok' if outcome.ok else 'falhou: ' + outcome.reason} | camada={outcome.layer or 'L4'} "
                      f"| {outcome.ms:.1f} ms (rota {outcome.route_ms:.2f} ms)"
                      + (f" | skill={outcome.skill}{' (nova)' if outcome.compiled else ''}" if outcome.skill else ""))
                for trace in outcome.traces:
                    print(f"   {'✓' if trace.ok else '✗'} {trace.ms:6.1f} ms  {trace.method:<8} {trace.source}")
    finally:
        platform.close()


if __name__ == "__main__":
    main()
