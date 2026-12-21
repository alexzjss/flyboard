from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from queue import SimpleQueue
from threading import Event, Lock, Thread

from flyboard.app.hotkeys import (
    HotkeyBackend,
    HotkeyManager,
    KeyHandler,
    SyntheticHotkeyBackend,
)
from flyboard.app.overlay import (
    STATE_LABELS,
    OverlayIO,
    OverlayState,
    RequestCancelToken,
    TkOverlayView,
)
from flyboard.app.tray import TrayIcon
from flyboard.executor import Grounder
from flyboard.journal import Journal
from flyboard.kernel import Kernel, Outcome, Writer
from flyboard.platform.base import Platform
from flyboard.router import PolicyModel
from flyboard.skills import SkillStore
from flyboard.speech import COMPOSE, SpeechSource, Utterance


class FlyboardApp:
    """Owns the platform on its action thread; GUI, hotkeys and speech never call it."""

    def __init__(self, platform_factory: Callable[[], Platform], *, gui: bool = True,
                 hotkey_backend: HotkeyBackend | None = None, speech: SpeechSource | None = None,
                 on_ptt: KeyHandler | None = None, store: SkillStore | None = None,
                 journal: Journal | None = None, policy: PolicyModel | None = None,
                 grounder: Grounder | None = None, writer: Writer | None = None) -> None:
        self.gui, self.speech, self.on_ptt = gui, speech, on_ptt
        self.cancel = RequestCancelToken()
        self.overlay = OverlayIO(self.cancel)
        self.hotkeys = HotkeyManager(hotkey_backend if hotkey_backend is not None else SyntheticHotkeyBackend(),
                                     on_ptt=self._push_to_talk, on_confirm=self.overlay.submit_confirm,
                                     on_stop=self.overlay.trigger_stop)
        self.tray = TrayIcon(self.status, self.toggle_overlay, self.overlay.trigger_stop, self.request_quit, gui=gui)
        self._visible = True
        self._view: TkOverlayView | None = None
        self._quit = Event()
        self._started = False
        self._lock = Lock()
        self._held: str | None = None
        self._active: Future[Outcome | None] | None = None
        self._ready: Future[None] = Future()
        self._queue: SimpleQueue[tuple[Utterance, Future[Outcome | None]] | None] = SimpleQueue()
        self._worker = Thread(target=self._work, args=(platform_factory,), name="flyboard-actions")
        self._kernel_options = {"store": store, "journal": journal, "policy": policy,
                                "grounder": grounder, "writer": writer}

    def status(self) -> str:
        return STATE_LABELS[self.overlay.snapshot()[0]]

    def toggle_overlay(self) -> None:
        with self._lock:
            self._visible = not self._visible

    def _push_to_talk(self, mode: str, pressed: bool) -> None:
        with self._lock:
            if self._quit.is_set():
                return
            if pressed:
                if self._held is not None or self._active is not None:
                    return
                self._held = mode
                self.overlay.begin_request(OverlayState.LISTENING, self.cancel.begin_request)
            else:
                if self._held != mode:
                    return
                self._held = None
                if self._active is None:
                    self.overlay.set_state(OverlayState.IDLE)
        if self.on_ptt is not None:
            self.on_ptt(mode, pressed)

    def submit(self, utterance: Utterance, *, from_speech: bool = False) -> Future[Outcome | None]:
        result: Future[Outcome | None] = Future()
        state = OverlayState.COMPOSING if utterance.mode == COMPOSE else OverlayState.ACTING
        with self._lock:
            if (not self._started or self._quit.is_set() or self._active is not None or not utterance.final
                    or (from_speech and self.cancel.cancelled)):
                result.set_result(None)
                return result
            prepare = (lambda: not self.cancel.cancelled) if from_speech else self.cancel.begin_request
            if not self.overlay.begin_request(state, prepare):
                result.set_result(None)
                return result
            self._active = result
            self._queue.put((utterance, result))
        return result

    def _work(self, factory: Callable[[], Platform]) -> None:
        try:
            platform = factory()
        except Exception as error:  # noqa: BLE001
            self._ready.set_exception(error)
            return
        try:
            kernel = Kernel(platform, self.overlay, cancel=self.cancel, **self._kernel_options)
            self._ready.set_result(None)
            while (item := self._queue.get()) is not None:
                utterance, result = item
                outcome, error = None, None
                if result.set_running_or_notify_cancel():
                    try:
                        outcome = (Outcome(False, utterance.mode, reason="cancelled") if self.cancel.cancelled
                                   else kernel.handle(utterance))
                    except Exception as exc:  # noqa: BLE001
                        error = exc
                        self.overlay.notify(f"Falha ao executar o pedido: {exc}")
                with self._lock:
                    self._active = None
                    self.overlay.set_state(OverlayState.LISTENING if self._held else OverlayState.IDLE)
                if result.running():
                    if error is not None:
                        result.set_exception(error)
                    else:
                        result.set_result(outcome)
        except Exception as error:
            if not self._ready.done():
                self._ready.set_exception(error)
            else:
                raise
        finally:
            platform.close()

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
            self._ready.result()
            self._view = TkOverlayView.create(self.overlay, self.gui)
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
            self.tray.close()
            if self._view is not None:
                self._view.close()
                self._view = None
            self._worker.join()
            self._started = False
