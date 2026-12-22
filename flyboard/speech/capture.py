"""Push-to-talk capture and streaming hypotheses."""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from queue import SimpleQueue
from time import perf_counter
from typing import Protocol

from flyboard.speech import COMMAND, COMPOSE, DICTATION, Utterance, format_dictation
from flyboard.speech.engines import FRAME_BYTES, FRAME_MS, SAMPLE_RATE, Transcriber


@dataclass(frozen=True)
class Press:
    mode: str


@dataclass(frozen=True)
class Release:
    at: float


CaptureEvent = Press | bytes | Release


class VoiceActivity(Protocol):
    def is_speech(self, frame: bytes, sample_rate: int) -> bool: ...


class PushToTalk:
    def __init__(self) -> None:
        self.events: SimpleQueue[CaptureEvent] = SimpleQueue()
        self._lock = threading.Lock()
        self._active: str | None = None
        self._held: set[str] = set()

    def on_ptt(self, mode: str, pressed: bool) -> None:
        if mode not in (DICTATION, COMMAND, COMPOSE):
            return
        at = perf_counter()
        with self._lock:
            if pressed:
                if mode in self._held:
                    return
                self._held.add(mode)
                if self._active is None:
                    self._active = mode
                    self.events.put(Press(mode))
            else:
                self._held.discard(mode)
                if mode == self._active:
                    self._active = None
                    self.events.put(Release(at))

    def audio(self, frame: bytes) -> None:
        with self._lock:
            if self._active is not None:
                self.events.put(frame)

    def __iter__(self) -> Iterator[CaptureEvent]:
        import sounddevice

        def capture(data, frames, time_info, status) -> None:
            self.audio(bytes(data))

        with sounddevice.RawInputStream(
            samplerate=SAMPLE_RATE, blocksize=FRAME_BYTES // 2, channels=1, dtype="int16",
            callback=capture,
        ):
            while True:
                yield self.events.get()


class _VoiceBuffer:
    def __init__(self, vad: VoiceActivity) -> None:
        self.vad = vad
        self.audio = bytearray()
        self.first: int | None = None
        self.last = 0

    def append(self, frame: bytes) -> None:
        if len(frame) != FRAME_BYTES:
            raise ValueError("Expected a single 20 ms PCM frame")
        if self.vad.is_speech(frame, SAMPLE_RATE):
            if self.first is None:
                self.first = len(self.audio)
            self.last = len(self.audio) + FRAME_BYTES
        self.audio.extend(frame)

    def voiced(self) -> bytes:
        if self.first is None:
            return b""
        padding = 240 // FRAME_MS * FRAME_BYTES
        return bytes(self.audio[max(0, self.first - padding):self.last + padding])

    @property
    def ms(self) -> float:
        return len(self.audio) / FRAME_BYTES * FRAME_MS


class LocalSpeech:
    def __init__(
        self, engine: Transcriber, *, events: Iterable[CaptureEvent],
        spoken_punctuation: bool = False, partial_ms: int = 1200, vad: VoiceActivity | None = None,
    ) -> None:
        if partial_ms <= 0:
            raise ValueError("partial_ms must be positive")
        if vad is None:
            import webrtcvad

            self._vad = lambda: webrtcvad.Vad(2)
        else:
            self._vad = lambda: vad
        self.engine = engine
        self.events = events
        self.spoken_punctuation = spoken_punctuation
        self.partial_ms = partial_ms
        self.on_error: Callable[[str], None] | None = None

    def _transcribe(self, pcm: bytes) -> str:
        try:
            return self.engine.transcribe(pcm)
        except (RuntimeError, OSError, ValueError) as error:
            if self.on_error is None:
                raise
            self.on_error(f"Falha ao transcrever este áudio: {error}")
            return ""

    def utterances(self) -> Iterator[Utterance]:
        mode = ""
        buffer = _VoiceBuffer(self._vad())
        partial: Future[str] | None = None
        partial_audio = b""
        partial_duration = 0.0
        last_text = ""
        last_audio = b""
        last_decoded = ""
        next_partial = self.partial_ms
        with ThreadPoolExecutor(max_workers=1) as worker:
            for event in self.events:
                if isinstance(event, Press):
                    mode = event.mode
                    buffer = _VoiceBuffer(self._vad())
                    next_partial = self.partial_ms
                    last_audio, last_decoded, last_text = b"", "", ""
                elif isinstance(event, Release) and mode:
                    pcm = buffer.voiced()
                    if partial is not None:
                        if _is_silent_extension(pcm, partial_audio):
                            last_audio, last_decoded = partial_audio, partial.result()
                        else:
                            partial.cancel()
                        partial = None
                    if pcm:
                        raw = (
                            last_decoded if _is_silent_extension(pcm, last_audio)
                            else worker.submit(self._transcribe, pcm).result()
                        )
                        formatted = self._text(raw, mode)
                        if formatted:
                            yield Utterance(
                                formatted, mode, audio_ms=buffer.ms,
                                stt_ms=(perf_counter() - event.at) * 1000,
                                spoken_punctuation=mode == DICTATION and self.spoken_punctuation,
                            )
                    mode = ""
                elif isinstance(event, bytes) and mode:
                    buffer.append(event)
                    if partial is not None and partial.done():
                        last_audio, last_decoded = partial_audio, partial.result()
                        partial = None
                        formatted = self._text(last_decoded, mode)
                        if formatted and formatted != last_text:
                            last_text = formatted
                            yield Utterance(
                                formatted, mode, final=False, audio_ms=partial_duration,
                                spoken_punctuation=mode == DICTATION and self.spoken_punctuation,
                            )
                    if partial is None and buffer.ms >= next_partial:
                        pcm = buffer.voiced()
                        if pcm and not _is_silent_extension(pcm, last_audio):
                            partial_audio, partial_duration = pcm, buffer.ms
                            partial = worker.submit(self._transcribe, pcm)
                        next_partial = buffer.ms + self.partial_ms

    def _text(self, text: str, mode: str) -> str:
        if mode == DICTATION:
            return format_dictation(text, spoken_punctuation=self.spoken_punctuation)
        return text.strip()


def _is_silent_extension(current: bytes, previous: bytes) -> bool:
    return bool(previous) and current.startswith(previous) and not any(current[len(previous):])
