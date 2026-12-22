"""Composition root: the only place that assembles platform + kernel + speech + models.

    python -m flyboard.app.build --demo [--wav fala.wav --stt-model DIR] [--json out.json]

Every part is `real`, `dublê` (demo stand-in) or `ausente`; the demo report says which.
"""
from __future__ import annotations

import argparse
import http.client
import json
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from flyboard import config
from flyboard.core.io import ScriptedIO, UserIO
from flyboard.core.safety import CancelToken
from flyboard.journal import Journal
from flyboard.kernel import Kernel, Outcome
from flyboard.platform import Platform, create
from flyboard.router.model import ModelLayer, VisualLayer
from flyboard.router.next_step import Trajectories
from flyboard.router.rules import RuleLayer
from flyboard.skills import SkillLayer, SkillStore
from flyboard.speech import format_dictation

REAL, DOUBLE, ABSENT = "real", "dublê", "ausente"
PAGE = Path(__file__).resolve().parents[2] / "tests" / "pages" / "form.html"
DICTATION_TEXT = "Coração, ação e “aspas” — café, 東京 😀"
FILL = 'preencha Nome com "{}" e E-mail com "{}"'  # quoted values: the form both L1 and the Holo slots read
NEXT = "clique em Próximo"
SEND = "marque Aceito os termos e clique em Enviar"
CALIBRATIONS = Path(__file__).resolve().parent


@dataclass
class Product:
    platform: Platform
    kernel: Kernel
    cancel: CancelToken
    stt: object | None = None  # flyboard.speech.engines.Transcriber, handed to the shell's LocalSpeech
    origin: dict[str, str] = field(default_factory=dict)

    def close(self) -> None:
        self.platform.close()


def _llama_up(port: int, *, single_server: bool = False) -> bool:
    conn = http.client.HTTPConnection(config.HOST, port, timeout=0.3)
    try:
        conn.request("GET", "/lora-adapters")
        response = conn.getresponse()
        if response.status != 200:
            return False
        adapters = json.load(response)
        if not single_server:
            return adapters == []
        return isinstance(adapters, list) and len(adapters) == 2 and all(
            isinstance(adapter, dict) and adapter.get("id") == index and adapter.get("scale") == 0
            for index, adapter in enumerate(adapters)
        )
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _models(port: int, calibration: Path | str | None, visual: bool, *,
            vision_port: int = config.VISION_PORT, single_server: bool = False) -> dict[str, object]:
    try:
        from flyboard.models import Calibration, HoloGrounder, HoloPolicy, HoloWriter, LlamaClient, load_calibrations
    except ImportError:
        return {}
    parts: dict[str, object] = {}
    text_ready = _llama_up(port, single_server=single_server)
    if text_ready:
        from flyboard.models.llama import HoloNextStep

        profile = "holo-per-request-calibration.json" if single_server else "holo-fly-l9-q4_k_m-calibration.json"
        policy, grounder = load_calibrations(calibration or CALIBRATIONS / profile)
        client = LlamaClient(f"http://{config.HOST}:{port}", lora_id=0 if single_server else None)
        parts.update(writer=HoloWriter(client), policy=HoloPolicy(client, policy))
        parts["next_step"] = HoloNextStep(client)
    if visual and single_server and text_ready:
        parts["grounder"] = HoloGrounder(LlamaClient(f"http://{config.HOST}:{port}", lora_id=1), grounder)
    elif visual and text_ready and not single_server and vision_port != port and _llama_up(vision_port):
        parts["grounder"] = HoloGrounder(LlamaClient(f"http://{config.HOST}:{vision_port}"), Calibration())
    return parts


def _stt(model: str | Path | None, device: str, notify: Callable[[str], None]):
    if not model or not Path(model).is_dir():
        return None
    try:
        from flyboard.speech.engines import FasterWhisper
        return FasterWhisper(model, device=device, on_cuda_fallback=notify)
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        notify(f"Reconhecimento de voz indisponível: {error}")
        return None


def build(io: UserIO, *, platform: str = "auto", platform_options: dict | None = None,
          skills: Path | str | None = None, journal: Path | str | None = None,
          llama_port: int = config.LLAMA_PORT, stt_model: Path | str | None = None,
          stt_device: str = "cpu", calibration: Path | str | None = None, visual: bool = True,
          vision_port: int = config.VISION_PORT, single_server: bool = False,
          rules: bool = True, paraphrase: bool = False, cancel: CancelToken | None = None,
          trajectories: Path | str | None = None,
          doubles: Callable[[Platform], dict[str, object]] | None = None) -> Product:
    """Assemble the product. `doubles(platform)` may supply stand-ins for absent model parts.

    `visual` enables the model grounder (L2v); `paraphrase` lets L2 act on a control the request
    did not name. `rules=False` drops L1, to measure L2 alone.
    """
    cancel = cancel or CancelToken()
    desktop = create(platform, cancel=cancel, **(platform_options or {}))
    try:
        if hasattr(desktop, "system_action"):
            desktop.app_notice = io.notify
        parts = _models(llama_port, calibration, visual, vision_port=vision_port, single_server=single_server)
        origin = {name: REAL if name in parts else ABSENT for name in ("policy", "grounder", "writer")}
        for name, part in (doubles(desktop) if doubles else {}).items():
            if name not in parts:
                parts[name], origin[name] = part, DOUBLE
        stt = _stt(stt_model, stt_device, io.notify)
        origin["stt"] = REAL if stt else ABSENT
        store = SkillStore(skills)
        layers: list = [SkillLayer(store)] + ([RuleLayer(system=hasattr(desktop, "system_action"))] if rules else [])
        if "policy" in parts:
            layers.append(ModelLayer(parts["policy"], named_targets=not paraphrase))
        if "grounder" in parts:
            layers.append(VisualLayer())
        kernel = Kernel(desktop, io, store=store, journal=Journal(journal), cancel=cancel, layers=layers,
                        grounder=parts.get("grounder"), writer=parts.get("writer"), next_step=parts.get("next_step"),
                        trajectories=Trajectories(trajectories) if trajectories else None)
    except BaseException:
        desktop.close()
        raise
    return Product(desktop, kernel, cancel, stt, origin)


def transcribe_wav(stt, path: Path | str) -> tuple[str, float]:
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16_000):
            raise ValueError("o WAV deve ser mono, PCM16, 16 kHz")
        pcm = wav.readframes(wav.getnframes())
    began = time.perf_counter()
    text = stt.transcribe(pcm)
    return text, (time.perf_counter() - began) * 1000


# --- demo D1–D4 on the browser backend -------------------------------------------------------------

class _CanvasGrounder:
    """Stand-in for the Holo grounder: finds the record button drawn on the page's canvas."""

    def __init__(self, platform: Platform) -> None:
        self.platform = platform

    def ground(self, description: str, png: bytes, size: tuple[int, int]):
        if "gravar" not in description.lower():  # the one control it stands in for
            return None
        canvas = next((n for n in self.platform.snapshot() if n.role == "canvas"), None)
        return (canvas.bbox.left + 30, canvas.bbox.top + 30, 0.9) if canvas else None


def _text(platform: Platform, role: str, name: str = "") -> str:
    return next((n.value or n.name or "" for n in platform.snapshot()
                 if n.role == role and (not name or n.name == name)), "")


def _row(scenario: str, outcome: Outcome, ok: bool, parts: str, **extra) -> dict:
    return {"cenario": scenario, "ok": bool(ok), "camada": outcome.layer or "L4", "ms": round(outcome.ms, 1),
            "motivo": outcome.reason, "pecas": parts, **extra}


def demo(*, url: str | None = None, wav: Path | str | None = None, stt_model: Path | str | None = None,
         llama_port: int = config.LLAMA_PORT, headless: bool = True, calibration: Path | str | None = None,
         vision_port: int = config.VISION_PORT, single_server: bool = False,
         visual: bool = True, rules: bool = True, paraphrase: bool = False) -> list[dict]:
    if url is None:
        if not PAGE.exists():  # the page lives in the repository's tests, not in the wheel
            raise SystemExit(f"página da demo não encontrada em {PAGE}; rode do repositório ou passe --url")
        url = PAGE.as_uri()
    elif Path(url).exists():
        url = Path(url).resolve().as_uri()
    io = ScriptedIO()
    # The demo approves the send, never a plan that leaves out part of the request.
    io.confirm = lambda prompt: io.prompts.append(prompt) or not prompt.startswith("O plano não cobre")
    with TemporaryDirectory() as skills:
        product = build(io, platform="browser", platform_options={"url": url, "headless": headless},
                        skills=skills, llama_port=llama_port, stt_model=stt_model,
                        calibration=calibration, visual=visual, rules=rules, paraphrase=paraphrase,
                        vision_port=vision_port, single_server=single_server,
                        doubles=lambda platform: {"grounder": _CanvasGrounder(platform)})
        try:
            return _scenarios(product, io, url, wav)
        finally:
            product.close()


def _scenarios(product: Product, io: ScriptedIO, url: str, wav) -> list[dict]:
    kernel, platform, rows = product.kernel, product.platform, []

    # D1: speech (or fixed text) -> exact Unicode in the focused field, no router, no model.
    text, stt_ms, stt = DICTATION_TEXT, None, DOUBLE
    if product.stt is not None and wav:
        text, stt_ms = transcribe_wav(product.stt, wav)
        stt = REAL
    field_node = next(n for n in platform.snapshot() if n.role == "textbox" and n.name == "Nome")
    platform.focus(field_node)
    d1 = kernel.dictate(text)
    typed = _text(platform, "textbox", "Nome")
    # ok = the transcript reached the field exactly; transcript accuracy is B2's WER, not judged here.
    rows.append(_row("D1 ditado", d1, d1.ok and typed == format_dictation(text),
                     f"STT {stt}" + (f" ({stt_ms:.0f} ms)" if stt_ms is not None else ""),
                     stt_ms=None if stt_ms is None else round(stt_ms, 1), texto=typed))

    def form(name: str, mail: str) -> tuple[list[Outcome], bool, int]:
        platform.open(url)
        before = len(io.prompts)
        outcomes: list[Outcome] = []
        for text in (FILL.format(name, mail), NEXT, SEND):
            outcomes.append(kernel.command(text))
            if not outcomes[-1].ok:  # never go on to send a form whose earlier request failed
                break
        return outcomes, _text(platform, "status") == f"Enviado: {name} <{mail}>", len(io.prompts) - before

    def summary(outcomes: list[Outcome]) -> dict:
        return {"camada": "/".join(o.layer or "L4" for o in outcomes), "ms": round(sum(o.ms for o in outcomes), 1),
                "motivo": next((o.reason for o in outcomes if not o.ok), "formulário não enviado")}

    # D2: multi-step form, confirmation before sending.
    first, sent, asked = form("João Ávila", "joao@exemplo.com.br")
    verified = all(t.verified for o in first for t in o.traces if t.method)
    modelled = any("L2" in o.layer for o in first)
    rows.append({**_row("D2 formulário", first[0], all(o.ok for o in first) and sent and verified and asked == 1,
                        f"política {product.origin['policy']}" if modelled else "regras (L1), sem modelo",
                        confirmacoes=asked), **summary(first)})

    # D3: same requests again -> compiled skills, no model call.
    second, sent, _ = form("Zoë Müller", "zoe@exemplo.de")
    replayed = all(o.layer == "L0" for o in second)
    gain = sum(o.ms for o in first) / max(sum(o.ms for o in second), 1e-9)
    rows.append({**_row("D3 repetição", second[0], all(o.ok for o in second) and sent and replayed,
                        f"skills compiladas ({gain:.1f}× mais rápido que o D2)", ganho=round(gain, 1)), **summary(second)})

    # D4: a control that exists only as pixels.
    platform.open(url)
    d4 = kernel.command("clique em gravar")
    clicked = bool(d4.traces and d4.traces[-1].method == "pixel")
    verified = clicked and _text(platform, "status") == "Gravando"
    rows.append(_row("D4 visual", d4, d4.layer == "L2v" and verified,
                     f"localizador {product.origin['grounder']}; verificação pela demo",
                     verificado=verified, verificado_executor=bool(d4.traces and d4.traces[-1].verified),
                     confirmacoes=sum(bool(trace.confirmed) for trace in d4.traces),
                     tentativas=[attempt.layer for attempt in d4.attempts], compilada=d4.compiled))
    return rows


def report(rows: list[dict]) -> str:
    lines = ["| Cenário | OK | Camada | ms | Peças |", "|---|---|---|---:|---|"]
    lines += [f"| {r['cenario']} | {'sim' if r['ok'] else 'NÃO: ' + r['motivo']} | {r['camada']} | {r['ms']} | {r['pecas']} |"
              for r in rows]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m flyboard.app.build", description="Monta o Flyboard e roda D1–D4.")
    parser.add_argument("--demo", action="store_true", required=True, help="Roda D1–D4 no backend de navegador.")
    parser.add_argument("--url", help="Página do formulário (padrão: tests/pages/form.html).")
    parser.add_argument("--wav", help="Fala para o D1 (mono, PCM16, 16 kHz).")
    parser.add_argument("--stt-model", help="Pasta do modelo faster-whisper (CTranslate2).")
    parser.add_argument("--llama-port", type=int, default=config.LLAMA_PORT)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--vision-port", type=int, default=config.VISION_PORT)
    parser.add_argument("--single-server", action="store_true", help="Usa um único servidor com LoRAs por requisição.")
    parser.add_argument("--calibration", help="Sobrescreve a calibração de texto (e da visão no servidor único).")
    parser.add_argument("--visual", action=argparse.BooleanOptionalAction, default=True,
                        help="Usa o localizador visual real no D4 quando disponível.")
    parser.add_argument("--no-rules", action="store_true", help="Desliga a L1, para medir a L2 sozinha.")
    parser.add_argument("--paraphrase", action="store_true", help="Deixa a L2 agir em controle não nomeado no pedido.")
    parser.add_argument("--json", help="Grava o relatório em JSON.")
    args = parser.parse_args()
    rows = demo(url=args.url, wav=args.wav, stt_model=args.stt_model, llama_port=args.llama_port,
                headless=not args.headed, calibration=args.calibration, visual=args.visual,
                vision_port=args.vision_port, single_server=args.single_server,
                rules=not args.no_rules, paraphrase=args.paraphrase)
    print(report(rows))
    if args.json:
        Path(args.json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(0 if all(row["ok"] for row in rows) else 1)


if __name__ == "__main__":
    main()
