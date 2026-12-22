"""Local Portuguese transcription backends."""
from __future__ import annotations

import io
import json
import wave
from collections.abc import Callable
from math import ceil
from pathlib import Path
from typing import Protocol
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from flyboard.config import WHISPER_CPP_PORT

SAMPLE_RATE = 16_000
FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * 2


def wav_bytes(pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buffer.getvalue()


class Transcriber(Protocol):
    def transcribe(self, pcm: bytes) -> str:
        """Transcribe 16 kHz mono signed PCM16-LE as Portuguese."""
        ...


class FasterWhisper:
    def __init__(
        self, model: str | Path, *, device: str = "cpu", threads: int = 4,
        compute_type: str | None = None,
        on_cuda_fallback: Callable[[str], None] | None = None,
    ) -> None:
        import numpy
        from faster_whisper import WhisperModel

        self._numpy = numpy
        self._device = device
        self._on_cuda_fallback = on_cuda_fallback
        self._cpu_model = lambda: WhisperModel(str(model), device="cpu", cpu_threads=threads,
                                               local_files_only=True, compute_type="int8")
        try:
            self._model = WhisperModel(
                str(model), device=device, cpu_threads=threads, local_files_only=True,
                compute_type=compute_type or ("int8" if device == "cpu" else "int8_float16"),
            )
        except (RuntimeError, OSError, ValueError) as error:
            self._fallback(error)

    def transcribe(self, pcm: bytes) -> str:
        audio = self._numpy.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        try:
            return self._decode(audio)
        except (RuntimeError, OSError, ValueError) as error:
            self._fallback(error)
            return self._decode(audio)

    def _fallback(self, error: Exception) -> None:
        if self._device != "cuda" or self._on_cuda_fallback is None:
            raise error
        self._on_cuda_fallback(f"Falha no reconhecimento por CUDA: {error}. Tentando CPU (int8).")
        self._model = self._cpu_model()
        self._device = "cpu"

    def _decode(self, audio) -> str:
        segments, _ = self._model.transcribe(
            audio, language="pt", beam_size=1, temperature=0,
            without_timestamps=True, condition_on_previous_text=False,
        )
        return "".join(segment.text for segment in segments).strip()


class Vosk:
    """Offline PT-BR Kaldi model."""

    def __init__(self, model: Path) -> None:
        from vosk import KaldiRecognizer, Model

        self._recognizer = KaldiRecognizer
        self._model = Model(str(model))

    def start(self) -> VoskSession:
        return VoskSession(self._recognizer(self._model, SAMPLE_RATE))

    def transcribe(self, pcm: bytes) -> str:
        session = self.start()
        for offset in range(0, len(pcm), 4000):
            session.feed(pcm[offset:offset + 4000])
        return session.finish()


class VoskSession:
    def __init__(self, recognizer) -> None:
        self._recognizer = recognizer
        self._segments: list[str] = []
        self._closed: str | None = None

    def feed(self, pcm: bytes) -> None:
        self._closed = None
        if self._recognizer.AcceptWaveform(pcm):
            self._remember(json.loads(self._recognizer.Result())["text"])

    def partial(self) -> str:
        result = json.loads(self._recognizer.PartialResult())
        self._remember(result.get("text", ""))
        return " ".join(filter(None, (*self._segments, result.get("partial", ""))))

    def finish(self) -> str:
        tail = json.loads(self._recognizer.FinalResult())["text"]
        return " ".join(filter(None, (*self._segments, tail)))

    def _remember(self, text: str) -> None:
        if text and text != self._closed:
            self._segments.append(text)
            self._closed = text


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WhisperCpp:
    """Client for a persistent whisper-server bound to local IPv4 loopback."""

    def __init__(self, port: int = WHISPER_CPP_PORT, *, full_audio_ctx: bool = False) -> None:
        self._url = f"http://127.0.0.1:{int(port)}/inference"
        self._http = build_opener(ProxyHandler({}), _NoRedirect())
        self._full_audio_ctx = full_audio_ctx

    def transcribe(self, pcm: bytes) -> str:
        boundary = "flyboard-whisper"
        audio_ctx = 0 if self._full_audio_ctx else min(1500, max(512, ceil(len(pcm) / FRAME_BYTES) + 50))
        fields = {
            "language": "pt", "temperature": "0", "temperature_inc": "0", "best_of": "1",
            "beam_size": "1", "no_context": "true", "no_timestamps": "true", "suppress_nst": "true",
            "audio_ctx": str(audio_ctx), "response_format": "json",
        }
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            .encode("ascii")
            for name, value in fields.items()
        ]
        parts.extend((
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            'Content-Type: audio/wav\r\n\r\n'.encode("ascii"),
            wav_bytes(pcm),
            f"\r\n--{boundary}--\r\n".encode("ascii"),
        ))
        request = Request(
            self._url, data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with self._http.open(request, timeout=60) as response:
            return json.load(response)["text"].strip()
