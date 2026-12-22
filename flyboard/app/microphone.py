from __future__ import annotations

from queue import SimpleQueue
from threading import Lock
from time import perf_counter


class MicrophoneSpeech:
    def __init__(self, stt, *, notify=None) -> None:
        import sounddevice
        import webrtcvad

        from flyboard.speech.capture import ContinuousCapture, LocalSpeech, Press, Release
        from flyboard.speech.engines import FRAME_BYTES, SAMPLE_RATE

        self._events = SimpleQueue()
        self._press, self._release = Press, Release
        self._active = False
        self._closed = False
        self._suspended = False
        self._muted = False
        self._generation = 0
        self._notify = notify
        self._lock = Lock()
        self._continuous = ContinuousCapture(webrtcvad.Vad(2), self._events.put)
        self._input_stream = sounddevice.RawInputStream
        self._sample_rate, self._blocksize = SAMPLE_RATE, FRAME_BYTES // 2
        self._speech = LocalSpeech(stt, events=self._capture())
        self._speech.on_error = notify

    def _capture(self):
        with self._input_stream(samplerate=self._sample_rate, blocksize=self._blocksize,
                                channels=1, dtype="int16", callback=self._audio):
            while (event := self._events.get()) is not None:
                yield event

    def _audio(self, data, _frames, _time_info, _status) -> None:
        warn = False
        with self._lock:
            if self._closed or self._suspended:
                return
            if self._active:
                self._events.put(bytes(data))
            else:
                warn = self._continuous.audio(bytes(data), perf_counter(), self._generation) and not self._muted
        if warn and self._notify:
            self._notify("Microfone sem sinal.")

    def _invalidate(self) -> None:
        self._generation += 1
        self._continuous.reset()
        self._continuous.no_signal_frames = 0

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = muted
            self._invalidate()

    def suspend(self, suspended: bool) -> None:
        with self._lock:
            self._suspended = suspended
            self._invalidate()

    def current(self, generation: int | None) -> bool:
        with self._lock:
            return generation == self._generation and not self._suspended

    def on_ptt(self, mode: str, pressed: bool) -> None:
        with self._lock:
            if self._closed:
                return
            if pressed:
                self._invalidate()
                self._events.put(self._press(mode))
                self._active = True
            else:
                self._active = False
                self._events.put(self._release(perf_counter()))

    def utterances(self):
        yield from self._speech.utterances()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._active = False
            self._events.put(None)
