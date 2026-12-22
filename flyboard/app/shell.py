from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from concurrent.futures import Future
from queue import SimpleQueue
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING

from flyboard.app.hotkeys import (
    HotkeyBackend,
    HotkeyManager,
    KeyHandler,
    SyntheticHotkeyBackend,
)
from flyboard.app.microphone import MicrophoneSpeech
from flyboard.app.overlay import STATE_LABELS, OverlayIO, OverlayState, TkOverlayView
from flyboard.app.tray import TrayIcon
from flyboard.core.safety import CancelToken
from flyboard.kernel import Outcome
from flyboard.speech import COMPOSE, CONTINUOUS, SpeechSource, Utterance

if TYPE_CHECKING:
    from flyboard.app.build import Product


class FlyboardApp:
    """Owns the platform on its action thread; GUI, hotkeys and speech never call it."""

    def __init__(self, build_product: Callable[[OverlayIO, CancelToken], Product], *, gui: bool = True,
                 hotkey_backend: HotkeyBackend | None = None, speech: SpeechSource | None = None,
                 on_ptt: KeyHandler | None = None) -> None:
        self.gui, self.speech, self.on_ptt = gui, speech, on_ptt
        self.cancel = CancelToken()
        self.overlay = OverlayIO(self.cancel)
        self._microphone: MicrophoneSpeech | None = None
        self.hotkeys = HotkeyManager(hotkey_backend if hotkey_backend is not None else SyntheticHotkeyBackend(),
                                     on_ptt=self._push_to_talk, on_confirm=self.overlay.submit_confirm,
                                     on_stop=self.stop, on_mute=self._toggle_mute)
        self.tray = TrayIcon(self.status, self.toggle_overlay, self.stop, self.request_quit, gui=gui)
        self._visible = True
        self._view: TkOverlayView | None = None
        self._quit = Event()
        self._started = False
        self._lock = Lock()
        self._held: str | None = None
        self._muted = False
        self._speech_checkpoint = (0, False)
        self._active: Future[Outcome | None] | None = None
        self._active_mode: str | None = None
        self._ready: Future[Product] = Future()
        self._queue: SimpleQueue[tuple[Utterance, Future[Outcome | None], tuple[int, bool]] | None] = SimpleQueue()
        self._worker = Thread(target=self._work, args=(build_product,), name="flyboard-actions")

    def status(self) -> str:
        return STATE_LABELS[self.overlay.snapshot()[0]]

    def _idle_state(self) -> OverlayState:
        if self._held:
            return OverlayState.LISTENING
        if self._microphone:
            return OverlayState.MUTED if self._muted else OverlayState.LISTENING
        return OverlayState.IDLE

    def _set_muted(self, muted: bool) -> None:
        self._muted = muted
        if self._microphone:
            self._microphone.set_muted(muted)
        if self._active is None:
            self.overlay.set_state(self._idle_state())

    def _toggle_mute(self) -> None:
        with self._lock:
            self._set_muted(not self._muted)
            if self._muted and self._active_mode == CONTINUOUS:
                self.overlay.trigger_stop()

    def stop(self) -> None:
        with self._lock:
            self._set_muted(True)
            self.overlay.trigger_stop()

    def toggle_overlay(self) -> None:
        with self._lock:
            self._visible = not self._visible

    def _checkpoint(self) -> tuple[int, bool]:
        return self.overlay.stop_generation, self.cancel.cancelled

    def _stopped_since(self, checkpoint: tuple[int, bool]) -> bool:
        generation, cancelled = checkpoint
        return generation != self.overlay.stop_generation or (not cancelled and self.cancel.cancelled)

    def _push_to_talk(self, mode: str, pressed: bool) -> None:
        with self._lock:
            if self._quit.is_set():
                return
            if pressed:
                if self._held is not None or self._active is not None:
                    return
                self._held = mode
                self._speech_checkpoint = self._checkpoint()
                self.overlay.set_state(OverlayState.LISTENING, generation=self._speech_checkpoint[0])
            else:
                if self._held != mode:
                    return
                self._held = None
                if self._active is None:
                    self.overlay.set_state(self._idle_state(), stopped=self._stopped_since(self._speech_checkpoint))
            if self._microphone is not None:
                self._microphone.on_ptt(mode, pressed)
        if self.on_ptt is not None:
            self.on_ptt(mode, pressed)

    def submit(self, utterance: Utterance, *, from_speech: bool = False) -> Future[Outcome | None]:
        result: Future[Outcome | None] = Future()
        state = OverlayState.COMPOSING if utterance.mode == COMPOSE else OverlayState.ACTING
        with self._lock:
            if (not self._started or self._quit.is_set() or self._active is not None or not utterance.final
                    or (utterance.mode == CONTINUOUS and self._held is not None)
                    or (from_speech and utterance.mode != CONTINUOUS and self._stopped_since(self._speech_checkpoint))):
                result.set_result(None)
                return result
            if utterance.mode == CONTINUOUS:
                if self._microphone and not self._microphone.current(utterance.capture_generation):
                    result.set_result(None)
                    return result
                spoken = "".join(char for char in unicodedata.normalize("NFD", utterance.text.casefold())
                                 if not unicodedata.combining(char))
                spoken = spoken.strip()
                resume = re.fullmatch(r"(?:flyboard[\s,]+)?volta[.!]?", spoken)
                silence = re.fullmatch(
                    r"(?:flyboard[\s,]+)?(?:silencio|fica quieto|pare de ouvir)[.!]?|"
                    r"flyboard[\s,]+(?:mute|silencia|silenciar)[.!]?", spoken)
                if resume or silence:
                    self._set_muted(bool(silence))
                if resume or silence or self._muted:
                    result.set_result(None)
                    return result
            checkpoint = self._checkpoint()
            self.overlay.set_state(state, generation=checkpoint[0])
            self._active = result
            self._active_mode = utterance.mode
            if self._microphone:
                self._microphone.suspend(True)
            self._queue.put((utterance, result, checkpoint))
        return result

    def _work(self, build_product: Callable[[OverlayIO, CancelToken], Product]) -> None:
        try:
            product = build_product(self.overlay, self.cancel)
        except Exception as error:  # noqa: BLE001
            self._ready.set_exception(error)
            return
        try:
            self._ready.set_result(product)
            while (item := self._queue.get()) is not None:
                utterance, result, checkpoint = item
                outcome, error = None, None
                if result.set_running_or_notify_cancel():
                    try:
                        outcome = (Outcome(False, utterance.mode, reason="cancelled") if self._stopped_since(checkpoint)
                                   else product.kernel.handle(utterance))
                    except Exception as exc:  # noqa: BLE001
                        error = exc
                        self.overlay.notify(f"Falha ao executar o pedido: {exc}")
                with self._lock:
                    self._active = None
                    self._active_mode = None
                    if self._microphone:
                        self._microphone.suspend(False)
                    self.overlay.set_state(self._idle_state(), stopped=self.cancel.cancelled)
                if result.running():
                    if error is not None:
                        result.set_exception(error)
                    else:
                        result.set_result(outcome)
        finally:
            product.close()

    def _read_speech(self) -> None:
        assert self.speech is not None
        try:
            for utterance in self.speech.utterances():
                if self._quit.is_set():
                    return
                self.submit(utterance, from_speech=True)
        except Exception as error:  # noqa: BLE001
            self.overlay.notify(f"Entrada de voz indisponível: {error}")

    def start(self) -> None:
        if self._started or self._quit.is_set():
            return
        self._worker.start()
        self._started = True
        try:
            product = self._ready.result()
            if self.speech is None and product.stt is not None:
                try:
                    self.speech = self._microphone = MicrophoneSpeech(product.stt, notify=self.overlay.notify)
                    self.overlay.set_state(self._idle_state())
                except (ImportError, OSError, RuntimeError) as error:
                    self.overlay.notify(f"Microfone indisponível: {error}")
            self._view = TkOverlayView.create(self.overlay, self.gui)
            if self._view:
                self._view.stop.configure(command=self.stop)
            self.hotkeys.start()
            self.tray.start()
            if self.speech is not None:
                Thread(target=self._read_speech, name="flyboard-speech", daemon=True).start()
        except BaseException:
            self.close()
            raise

    def run(self) -> None:
        try:
            self.start()
            while not self._quit.is_set():
                if self._view is not None:
                    self._view.pump(self._visible)
                self._quit.wait(0.02)
        finally:
            self.close()

    def request_quit(self) -> None:
        with self._lock:
            if not self._quit.is_set():
                self._quit.set()
                self.overlay.trigger_stop()
                self._queue.put(None)

    def close(self) -> None:
        self.request_quit()
        if self._started:
            self.hotkeys.stop()
            if self._microphone is not None:
                self._microphone.close()
            self.tray.close()
            if self._view is not None:
                self._view.close()
                self._view = None
            self._worker.join()
            self._started = False
