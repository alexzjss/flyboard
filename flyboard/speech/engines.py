"""Local Portuguese transcription backends."""
from __future__ import annotations

import io
import json
import wave
from math import ceil
from pathlib import Path
from typing import Protocol
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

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
    def __init__(self, model: str | Path, *, device: str = "cpu", threads: int = 4) -> None:
        import numpy
        from faster_whisper import WhisperModel

        self._numpy = numpy
        self._model = WhisperModel(
            str(model), device=device, cpu_threads=threads, local_files_only=True,
            compute_type="int8" if device == "cpu" else "int8_float16",
        )

    def transcribe(self, pcm: bytes) -> str:
        audio = self._numpy.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        segments, _ = self._model.transcribe(
            audio, language="pt", beam_size=1, temperature=0,
            without_timestamps=True, condition_on_previous_text=False,
        )
        return "".join(segment.text for segment in segments).strip()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WhisperCpp:
    """Client for a persistent whisper-server bound to local IPv4 loopback."""

    def __init__(self, port: int = 8080) -> None:
        self._url = f"http://127.0.0.1:{int(port)}/inference"
        self._http = build_opener(ProxyHandler({}), _NoRedirect())

    def transcribe(self, pcm: bytes) -> str:
        boundary = "flyboard-whisper"
        fields = {
            "language": "pt", "temperature": "0", "temperature_inc": "0", "best_of": "1",
            "beam_size": "1", "no_context": "true", "no_timestamps": "true",
            "audio_ctx": str(min(1500, max(256, ceil(len(pcm) / FRAME_BYTES) + 50))),
            "response_format": "json",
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
