from __future__ import annotations

import argparse
import io
import json
import math
import platform as host
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from flyboard.core.graph import UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import CancelToken
from flyboard.dsl import loads_program
from flyboard.executor import Interpreter
from flyboard.journal import Journal
from flyboard.kernel import Kernel, Outcome
from flyboard.platform.base import Platform
from flyboard.platform.browser import BrowserPlatform
from flyboard.router import ModelLayer, RuleLayer, VisualLayer
from flyboard.skills import SkillLayer, SkillStore
from flyboard.speech import DICTATION, Utterance

PAGE = (Path(__file__).resolve().parent.parent / "tests" / "pages" / "form.html").as_uri()
DICTATION_TEXT = "Coração, ação e “aspas” — café, 東京 😀; {chaves}.\nSegunda linha."
FORM_NAME = "João Ávila"
FORM_EMAIL = "joao@exemplo.com.br"
FORM_REQUEST = f"Faça o cadastro de {FORM_NAME}, avance e envie"
FORM_STATUS = f"Enviado: {FORM_NAME} <{FORM_EMAIL}>"
FORM_STEPS = (
    'set textbox "Nome" = "{name}"',
    'invoke button "Próximo" => exists button "Enviar"',
    'invoke button "Enviar"',
)


def _form_steps(platform: Platform) -> tuple[str, ...]:
    status = f"Enviado: {{name}} <{FORM_EMAIL}>"
    sent = f'exists any "{status}"' if platform.name == "windows" else f'value status id "status" == "{status}"'
    return (*FORM_STEPS[:-1], f"{FORM_STEPS[-1]} => {sent}")


class RecordedPolicy:
    def __init__(self, steps: tuple[str, ...] = FORM_STEPS) -> None:
        self.calls = 0
        self.steps = steps

    def plan(self, request: str, graph: UIGraph) -> tuple[str, float, dict[str, str]] | None:
        self.calls += 1
        if request == FORM_REQUEST:
            name = request.removeprefix("Faça o cadastro de ").removesuffix(", avance e envie")
            return "\n".join(self.steps), 1.0, {"name": name}
        return None


class RecordedGrounder:
    """Fixture-only grounder: locate the solid red canvas control in the screenshot."""

    def __init__(self) -> None:
        self.calls = 0

    def ground(self, description: str, png: bytes, size: tuple[int, int]) -> tuple[int, int, float] | None:
        from PIL import Image

        self.calls += 1
        if description != "gravar":
            return None
        with Image.open(io.BytesIO(png)) as image:
            image = image.convert("RGB")
            pixels = image.tobytes()
            red = []
            position = pixels.find(b"\xc6\x28\x28")
            while position >= 0:
                if position % 3 == 0:
                    red.append(position // 3)
                position = pixels.find(b"\xc6\x28\x28", position + 1)
            if not red:
                return None
            x = round(sum(i % image.width for i in red) / len(red) * size[0] / image.width)
            y = round(sum(i // image.width for i in red) / len(red) * size[1] / image.height)
            return x, y, 1.0


class _FormIO(ScriptedIO):
    def __init__(self, platform: Platform, confirm: Callable[[str], bool] | None = None) -> None:
        super().__init__()
        self.platform, self.answer = platform, confirm

    def confirm(self, prompt: str) -> bool:
        self.prompts.append(prompt)
        _require("Enviar" in prompt and not _has_text(self.platform, FORM_STATUS), "confirmação antes do envio")
        return True if self.answer is None else self.answer(prompt)


def _require(condition: bool, check: str) -> None:
    if not condition:
        raise RuntimeError(f"Verificação da demo falhou: {check}.")


def _has_text(platform: Platform, text: str) -> bool:
    return any(text in (node.name, node.value) for node in platform.snapshot())


def _prepare_form(platform: Platform, cancel: CancelToken | None = None,
                  open_page: Callable[[str], None] | None = None) -> None:
    if cancel is not None:
        cancel.check()
    (open_page or platform.open)(PAGE)
    setup = Interpreter(platform, ScriptedIO(), cancel=cancel).run(
        loads_program('set textbox "E-mail" = "{email}"'), {"email": FORM_EMAIL})
    _require(setup.ok, "preparar e-mail fixo do formulário")


def _verified_form(outcome: Outcome) -> bool:
    actions = [trace for trace in outcome.traces if trace.method]
    return outcome.ok and len(actions) == len(FORM_STEPS) and all(
        trace.verified and trace.method == "semantic" for trace in actions
    )


def run_scenarios(platform: Platform, journal: Journal, *,
                  on_scenario: Callable[[str, Outcome], None] | None = None,
                  confirm: Callable[[str], bool] | None = None,
                  cancel: CancelToken | None = None,
                  open_page: Callable[[str], None] | None = None,
                  dictation_text: str = DICTATION_TEXT) -> dict[str, Outcome]:
    outcomes = {}
    open_page = open_page or platform.open

    def record(name: str, outcome: Outcome) -> None:
        outcomes[name] = outcome
        if on_scenario:
            on_scenario(name, outcome)

    if cancel is not None:
        cancel.check()
    open_page(PAGE)
    setup = Interpreter(platform, ScriptedIO(), cancel=cancel).run(loads_program(
        'invoke button "Próximo" => exists textbox "Mensagem"\nfocus textbox "Mensagem"'))
    _require(setup.ok, "focar o campo de ditado")
    direct = Kernel(platform, ScriptedIO(), journal=journal, cancel=cancel).handle(
        Utterance(dictation_text, DICTATION))
    focused = platform.snapshot().focused
    _require(direct is not None and direct.ok and direct.layer == "direct" and not direct.attempts
             and bool(direct.traces) and all(trace.verified for trace in direct.traces)
             and focused is not None and focused.value == dictation_text, "D1: ditado Unicode exato")
    record("D1", direct)

    store, policy = SkillStore(), RecordedPolicy(_form_steps(platform))
    form_io = _FormIO(platform, confirm)
    kernel = Kernel(platform, form_io, store=store, journal=journal, cancel=cancel,
                    layers=[SkillLayer(store), RuleLayer(), ModelLayer(policy)])
    _prepare_form(platform, cancel, open_page)
    first = kernel.command(FORM_REQUEST)
    _require(first.layer == "L2" and first.compiled and policy.calls == 1 and _verified_form(first)
             and len(form_io.prompts) == 1 and _has_text(platform, FORM_STATUS), "D2: plano e envio aprovado")
    record("D2", first)

    _prepare_form(platform, cancel, open_page)
    replay = kernel.command(FORM_REQUEST)
    _require(replay.layer == "L0" and replay.skill == first.skill and policy.calls == 1 and _verified_form(replay)
             and len(form_io.prompts) == 2 and _has_text(platform, FORM_STATUS), "D3: skill sem modelo")
    record("D3", replay)

    if cancel is not None:
        cancel.check()
    open_page(PAGE)
    grounder = RecordedGrounder()
    visual = Kernel(platform, ScriptedIO(), journal=journal, grounder=grounder, cancel=cancel,
                    layers=[RuleLayer(), VisualLayer()]).command("clique em gravar")
    _require(not visual.ok and visual.reason == "unverified" and visual.layer == "L2v" and grounder.calls == 1
             and bool(visual.traces) and all(t.method == "pixel" and not t.verified for t in visual.traces)
             and _has_text(platform, "Gravando"), "D4: clique visual com verificação independente")
    record("D4", visual)
    return outcomes


class _RecordedStepPolicy:
    def __init__(self, steps: tuple[str, ...]) -> None:
        self.calls = 0
        self.steps = steps

    def next_step(self, request: str, graph: UIGraph) -> str:
        step = self.steps[self.calls]
        self.calls += 1
        return step


def _baseline(platform: Platform) -> tuple[float, int]:
    _prepare_form(platform)
    policy, form_io = _RecordedStepPolicy(_form_steps(platform)), _FormIO(platform)
    interpreter = Interpreter(platform, form_io)
    began = time.perf_counter()
    for _ in FORM_STEPS:
        source = policy.next_step(FORM_REQUEST, platform.snapshot())
        run = interpreter.run(loads_program(source), {"name": FORM_NAME})
        _require(run.ok and run.traces[0].verified, "passo da comparação por passo")
    ms = (time.perf_counter() - began) * 1000
    _require(len(form_io.prompts) == 1 and _has_text(platform, FORM_STATUS), "envio na comparação por passo")
    return ms, policy.calls


def aggregate_journal(path: Path) -> dict[str, dict[str, float | int]]:
    groups = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                groups.setdefault(row["layer"] or "L4", []).append(row)
    result = {}
    for layer, rows in groups.items():
        samples = sorted(row["ms"] for row in rows)
        count = len(samples)
        result[layer] = {
            "count": count,
            "p50_ms": median(samples),
            "p95_ms": samples[math.ceil(count * 0.95) - 1],
            "max_ms": samples[-1],
            "ok_rate": sum(row["ok"] for row in rows) / count,
        }
    return result


@contextmanager
def browser_desktop(headed: bool = False, record_video: Path | None = None) -> Iterator[BrowserPlatform]:
    if record_video is None:
        with BrowserPlatform.launch(headless=not headed) as platform:
            yield platform
        return
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, playwright.chromium.launch(headless=not headed) as browser:
        context = browser.new_context(viewport={"width": 1024, "height": 768}, record_video_dir=record_video)
        try:
            yield BrowserPlatform(context.new_page())
        finally:
            context.close()


def run_benchmark(runs: int = 5, per_step_model_ms: float = 600.0) -> dict:
    _validate_options(runs, per_step_model_ms)
    samples = {"baseline": [], "first_run": [], "replay": []}
    with TemporaryDirectory(prefix="flyboard-bench-") as directory, browser_desktop() as platform:
        journal_path = Path(directory) / "journal.jsonl"
        journal = Journal(journal_path)
        for _ in range(runs):
            outcomes = run_scenarios(platform, journal)
            ms, calls = _baseline(platform)
            samples["baseline"].append((ms, calls))
            samples["first_run"].append((outcomes["D2"].ms, 1))
            samples["replay"].append((outcomes["D3"].ms, 0))
        layers = aggregate_journal(journal_path)
    comparison = {}
    for key, values in samples.items():
        measured = median(ms for ms, _ in values)
        calls = values[0][1]
        comparison[key] = {"model_calls": calls, "measured_p50_ms": measured,
                           "simulated_p50_ms": measured + calls * per_step_model_ms}
    cpu = host.processor() or host.machine()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        cpu = next((line.split(":", 1)[1].strip() for line in cpuinfo.read_text().splitlines()
                    if line.startswith("model name")), cpu)
    conditions = (f"browser (Chromium headless), {host.system()} {host.release()}, CPU {cpu}; "
                  "dublês roteirizados, sem STT, GPU de inferência ou espera humana. "
                  "Simulação = p50 medido + chamadas × custo configurado (não é medição de modelo).")
    return {"conditions": conditions, "runs": runs, "per_step_model_ms": per_step_model_ms,
            "layers": layers, "comparison": comparison}


def format_report(report: dict) -> str:
    lines = [
        "# Flyboard — latências de D1–D4",
        report["conditions"],
        f"Repetições: {report['runs']}; custo simulado: {report['per_step_model_ms']:g} ms/chamada.",
        "",
        "| Camada | N | p50 (ms) | p95 (ms) | Máx (ms) | Sucesso |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, row in report["layers"].items():
        lines.append(f"| {name} | {row['count']} | {row['p50_ms']:.2f} | {row['p95_ms']:.2f} | "
                     f"{row['max_ms']:.2f} | {row['ok_rate']:.0%} |")
    lines += [
        "", "Mesma tarefa: preencher Nome (e-mail pré-preenchido), avançar e enviar com confirmação.",
        "",
        "| Estratégia | Chamadas | p50 medido (ms) | p50 simulado (ms) |",
        "| --- | ---: | ---: | ---: |",
    ]
    labels = {"baseline": "Modelo por passo (estilo PR #1)", "first_run": "Flyboard: 1 plano (L2)",
              "replay": "Flyboard: reexecução (L0)"}
    for key, row in report["comparison"].items():
        lines.append(f"| {labels[key]} | {row['model_calls']} | {row['measured_p50_ms']:.2f} | "
                     f"{row['simulated_p50_ms']:.2f} |")
    return "\n".join(lines)


def _validate_options(runs: int, per_step_model_ms: float) -> None:
    if runs < 1:
        raise ValueError("--runs deve ser maior que zero.")
    if not math.isfinite(per_step_model_ms) or per_step_model_ms < 0:
        raise ValueError("--per-step-model-ms deve ser finito e não negativo.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Executa D1–D4 e agrega as latências do diário local.")
    parser.add_argument("--runs", type=int, default=5, help="Número de repetições por cenário.")
    parser.add_argument("--json", action="store_true", help="Emitir JSON em vez de Markdown.")
    parser.add_argument("--out", type=Path, help="Também salvar o relatório em um arquivo.")
    parser.add_argument("--per-step-model-ms", type=float, default=600.0, help="Custo simulado por chamada de modelo.")
    args = parser.parse_args()
    try:
        _validate_options(args.runs, args.per_step_model_ms)
    except ValueError as error:
        parser.error(str(error))
    report = run_benchmark(args.runs, args.per_step_model_ms)
    output = json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_report(report)
    print(output)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
