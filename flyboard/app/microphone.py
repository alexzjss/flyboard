from __future__ import annotations

from queue import SimpleQueue
from threading import Lock
from time import perf_counter


class MicrophoneSpeech:
    def __init__(self, stt, *, notify=None) -> None:
        import sounddevice

        from flyboard.speech.capture import LocalSpeech, Press, Release
        from flyboard.speech.engines import FRAME_BYTES, SAMPLE_RATE

        self._events = SimpleQueue()
        self._press, self._release = Press, Release
        self._active = False
        self._closed = False
        self._lock = Lock()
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
        with self._lock:
            if self._active:
                self._events.put(bytes(data))

    def on_ptt(self, mode: str, pressed: bool) -> None:
        with self._lock:
            if self._closed:
                return
            if pressed:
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
