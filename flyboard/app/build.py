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
from flyboard.skills import SkillStore
from flyboard.speech import format_dictation

REAL, DOUBLE, ABSENT = "real", "dublê", "ausente"
PAGE = Path(__file__).resolve().parents[2] / "tests" / "pages" / "form.html"
DICTATION_TEXT = "Coração, ação e “aspas” — café, 東京 😀"
FILL = "preencha Nome com {} e E-mail com {} e clique em Próximo"
SEND = "marque Aceito os termos e clique em Enviar"


@dataclass
class Product:
    platform: Platform
    kernel: Kernel
    cancel: CancelToken
    stt: object | None = None  # flyboard.speech.engines.Transcriber, handed to the shell's LocalSpeech
    origin: dict[str, str] = field(default_factory=dict)

    def close(self) -> None:
        self.platform.close()


def _llama_up(port: int) -> bool:
    conn = http.client.HTTPConnection(config.HOST, port, timeout=0.3)
    try:
        conn.request("GET", "/health")
        return conn.getresponse().status == 200
    except OSError:
        return False
    finally:
        conn.close()


def _models(port: int) -> dict[str, object]:
    try:
        from flyboard.models import HoloGrounder, HoloPolicy, HoloWriter, LlamaClient
    except ImportError:
        return {}
    if not _llama_up(port):
        return {}
    client = LlamaClient(f"http://{config.HOST}:{port}")
    return {"policy": HoloPolicy(client), "grounder": HoloGrounder(client), "writer": HoloWriter(client)}


def _stt(model: str | Path | None, device: str):
    if not model or not Path(model).is_dir():
        return None
    try:
        from flyboard.speech.engines import FasterWhisper
        return FasterWhisper(model, device=device)
    except (ImportError, RuntimeError, ValueError):
        return None


def build(io: UserIO, *, platform: str = "auto", platform_options: dict | None = None,
          skills: Path | str | None = None, journal: Path | str | None = None,
          llama_port: int = config.LLAMA_PORT, stt_model: Path | str | None = None,
          stt_device: str = "cpu", cancel: CancelToken | None = None,
          doubles: Callable[[Platform], dict[str, object]] | None = None) -> Product:
    """Assemble the product. `doubles(platform)` may supply stand-ins for absent model parts."""
    cancel = cancel or CancelToken()
    desktop = create(platform, cancel=cancel, **(platform_options or {}))
    try:
        parts = _models(llama_port)
        origin = {name: REAL if name in parts else ABSENT for name in ("policy", "grounder", "writer")}
        for name, part in (doubles(desktop) if doubles else {}).items():
            if name not in parts:
                parts[name], origin[name] = part, DOUBLE
        stt = _stt(stt_model, stt_device)
        origin["stt"] = REAL if stt else ABSENT
        kernel = Kernel(desktop, io, store=SkillStore(skills), journal=Journal(journal), cancel=cancel, **parts)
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
    """Stand-in for the Holo grounder: points at the page's canvas."""

    def __init__(self, platform: Platform) -> None:
        self.platform = platform

    def ground(self, description: str, png: bytes, size: tuple[int, int]):
        canvas = next((n for n in self.platform.snapshot() if n.role == "canvas"), None)
        return (canvas.bbox.left + 30, canvas.bbox.top + 30, 0.9) if canvas else None


def _text(platform: Platform, role: str, name: str = "") -> str:
    return next((n.value or n.name or "" for n in platform.snapshot()
                 if n.role == role and (not name or n.name == name)), "")


def _row(scenario: str, outcome: Outcome, ok: bool, parts: str, **extra) -> dict:
    return {"cenario": scenario, "ok": bool(ok), "camada": outcome.layer or "L4", "ms": round(outcome.ms, 1),
            "motivo": outcome.reason, "pecas": parts, **extra}


def demo(*, url: str | None = None, wav: Path | str | None = None, stt_model: Path | str | None = None,
         llama_port: int = config.LLAMA_PORT, headless: bool = True) -> list[dict]:
    if url is None:
        if not PAGE.exists():  # the page lives in the repository's tests, not in the wheel
            raise SystemExit(f"página da demo não encontrada em {PAGE}; rode do repositório ou passe --url")
        url = PAGE.as_uri()
    elif Path(url).exists():
        url = Path(url).resolve().as_uri()
    io = ScriptedIO()
    io.confirm = lambda prompt: io.prompts.append(prompt) or True
    with TemporaryDirectory() as skills:
        product = build(io, platform="browser", platform_options={"url": url, "headless": headless},
                        skills=skills, llama_port=llama_port, stt_model=stt_model,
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

    # D2: multi-step form, confirmation before sending.
    platform.open(url)
    first = kernel.command(FILL.format("João Ávila", "joao@exemplo.com.br"))
    before = len(io.prompts)
    send = kernel.command(SEND)
    sent = _text(platform, "status") == "Enviado: João Ávila <joao@exemplo.com.br>"
    verified = all(t.verified for o in (first, send) for t in o.traces if t.method)
    d2 = _row("D2 formulário", first, first.ok and send.ok and sent and verified and len(io.prompts) == before + 1,
              "sem modelo (L1)" if first.layer == "L1" else f"política {product.origin['policy']}",
              ms_envio=round(send.ms, 1), confirmacoes=len(io.prompts) - before)
    rows.append(d2)

    # D3: same request again -> compiled skill, no model call.
    platform.open(url)
    second = kernel.command(FILL.format("Zoë Müller", "zoe@exemplo.de"))
    replay = kernel.command(SEND)
    sent = _text(platform, "status") == "Enviado: Zoë Müller <zoe@exemplo.de>"
    rows.append(_row("D3 repetição", second, second.ok and replay.ok and sent and second.layer == "L0",
                     "skill compilada", ms_primeira=round(first.ms, 1),
                     ganho=round(first.ms / second.ms, 1) if second.ms else None))

    # D4: a control that exists only as pixels.
    platform.open(url)
    d4 = kernel.command("clique em gravar")
    rows.append(_row("D4 visual", d4, d4.ok and d4.layer == "L2v" and _text(platform, "status") == "Gravando",
                     f"localizador {product.origin['grounder']}"))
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
    parser.add_argument("--json", help="Grava o relatório em JSON.")
    args = parser.parse_args()
    rows = demo(url=args.url, wav=args.wav, stt_model=args.stt_model, llama_port=args.llama_port,
                headless=not args.headed)
    print(report(rows))
    if args.json:
        Path(args.json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(0 if all(row["ok"] for row in rows) else 1)


if __name__ == "__main__":
    main()
