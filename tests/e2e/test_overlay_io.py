import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from flyboard import config
from flyboard.app import (
    FlyboardApp,
    HotkeyManager,
    OverlayIO,
    OverlayState,
    Product,
    PynputHotkeyBackend,
    SyntheticHotkeyBackend,
    TkOverlayView,
)
from flyboard.app.build import build
from flyboard.bench import PAGE
from flyboard.core.io import UserIO
from flyboard.core.safety import CancelToken
from flyboard.speech import COMMAND, COMPOSE, CONTINUOUS, DICTATION, ScriptedSpeech, Utterance


@pytest.mark.parametrize(("chord", "expected"), [
    (config.CONFIRM_YES, True), (config.CONFIRM_NO, False), (config.STOP, False),
])
def test_overlay_confirm_can_be_answered_off_thread_without_focus(chord, expected):
    showing = Event()
    token = CancelToken()
    overlay = OverlayIO(token, listener=lambda state: showing.set() if state == OverlayState.CONFIRMING else None)
    user_io: UserIO = overlay
    backend = SyntheticHotkeyBackend()
    hotkeys = HotkeyManager(backend, on_ptt=lambda *_: None, on_confirm=overlay.submit_confirm,
                            on_stop=overlay.trigger_stop)
    hotkeys.start()
    assert not overlay.submit_confirm(True)
    with ThreadPoolExecutor(max_workers=1) as executor:
        confirmation = executor.submit(user_io.confirm, "Enviar?")
        try:
            assert showing.wait(3)
            assert overlay.pending_prompt == "Enviar?"
            backend.emit(chord, False)
            assert not confirmation.done()
            backend.emit(chord)
            assert confirmation.result(timeout=3) is expected
        finally:
            if not confirmation.done():
                overlay.trigger_stop()
            hotkeys.stop()
    assert not overlay.pending_prompt and not overlay.draft
    assert token.cancelled == (chord == config.STOP)
    assert overlay.state == (OverlayState.STOPPED if token.cancelled else OverlayState.IDLE)
    user_io.notify("Mensagem de teste")
    assert overlay.notifications == ["Mensagem de teste"]
    assert TkOverlayView.create(overlay, gui=False) is None


def test_overlay_aborts_when_the_platform_cancels_its_token():
    showing = Event()
    token = CancelToken()
    overlay = OverlayIO(token, listener=lambda state: showing.set() if state == OverlayState.CONFIRMING else None)
    with ThreadPoolExecutor(max_workers=1) as executor:
        confirmation = executor.submit(overlay.confirm, "Enviar?")
        try:
            assert showing.wait(3)
            token.cancel()
            assert confirmation.result(timeout=3) is False
        finally:
            overlay.trigger_stop()
    assert overlay.confirm("Enviar de novo?") is False
    assert not overlay.submit_confirm(True)


@pytest.mark.parametrize(("phrase", "prefix"), [
    (phrase, prefix) for phrase in ("silêncio", "fica quieto", "pare de ouvir") for prefix in ("", "Flyboard, ")
] + [(phrase, "Flyboard, ") for phrase in ("mute", "silencia", "silenciar")])
def test_continuous_voice_and_hotkey_mute_preserve_push_to_talk(phrase, prefix):
    heard = []
    backend = SyntheticHotkeyBackend()
    product = SimpleNamespace(kernel=SimpleNamespace(handle=heard.append), stt=None, close=lambda: None)
    app = FlyboardApp(lambda *_: product, gui=False, hotkey_backend=backend)
    app.start()
    try:
        def say(text, mode=CONTINUOUS):
            return app.submit(Utterance(text, mode)).result(timeout=3)

        for phrase_for_audio in ("mute", "mudo", "silencie o som"):
            say(phrase_for_audio)
        say(f"{prefix}{phrase}")
        say("ignored")
        say("explicit", COMMAND)
        say(f"{prefix}volta")
        say("heard")
        backend.emit(config.MUTE_LISTENING)
        say("ignored again")
        assert [item.text for item in heard] == ["mute", "mudo", "silencie o som", "explicit", "heard"]
    finally:
        app.close()


def test_console_stop_cancels_and_mutes_continuous_voice(monkeypatch):
    from flyboard.app.__main__ import _console

    heard = []
    product = SimpleNamespace(kernel=SimpleNamespace(handle=heard.append), stt=None, close=lambda: None)
    app = FlyboardApp(lambda *_: product, gui=False)
    app.start()
    try:
        monkeypatch.setattr(sys, "stdin", [":parar"])
        _console(app)
        assert app.cancel.cancelled
        app.submit(Utterance("ignored", CONTINUOUS)).result(timeout=3)
        assert heard == []
    finally:
        app.close()


def test_mute_toggle_does_not_cancel_pending_push_to_talk():
    backend = SyntheticHotkeyBackend()
    from threading import Event

    entered, release = Event(), Event()

    def handle(_):
        entered.set()
        release.wait(3)

    product = SimpleNamespace(kernel=SimpleNamespace(handle=handle), stt=None, close=lambda: None)
    app = FlyboardApp(lambda *_: product, gui=False, hotkey_backend=backend)
    app.start()
    try:
        future = app.submit(Utterance("explicit", COMMAND))
        assert entered.wait(3)
        backend.emit(config.MUTE_LISTENING)
        assert app._muted and not app.cancel.cancelled
        backend.emit(config.MUTE_LISTENING)
        assert not app._muted and not app.cancel.cancelled
        release.set()
        future.result(timeout=3)
    finally:
        release.set()
        app.close()


@pytest.mark.parametrize("approved", [True, False])
def test_app_composition_shows_draft_and_only_types_after_approval(approved):
    class Writer:
        def write(self, request, context):
            return "Olá, João! 東京 😀"

    final_text = []

    def factory(io, cancel):
        product = build(io, platform="browser", platform_options={"url": PAGE}, cancel=cancel, llama_port=1,
                        doubles=lambda _: {"writer": Writer()})
        assert isinstance(product, Product)
        platform = product.platform
        platform.page.locator("#next").click()
        platform.page.locator("#msg").focus()
        original_close = platform.close

        def close():
            final_text.append(platform.page.locator("#msg").input_value())
            original_close()

        platform.close = close
        return product

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend)
    showing = Event()
    app.overlay.listener = lambda state: showing.set() if state == OverlayState.CONFIRMING else None
    app.start()
    try:
        compose_key = next(key for key, mode in config.PUSH_TO_TALK.items() if mode == COMPOSE)
        backend.emit(compose_key)
        assert app.overlay.state == OverlayState.LISTENING
        backend.emit(compose_key, False)
        assert app.overlay.state == OverlayState.IDLE
        result = app.submit(Utterance("escreva uma saudação", COMPOSE))
        assert showing.wait(5)
        assert app.overlay.draft == Writer().write("", "")
        assert app.overlay.pending_prompt.startswith("Inserir este rascunho?")
        backend.emit(config.CONFIRM_YES if approved else config.CONFIRM_NO)
        outcome = result.result(timeout=5)
        assert outcome.ok if approved else outcome.reason == "declined"
        assert app.overlay.draft == "" and app.overlay.state == OverlayState.IDLE
    finally:
        app.close()
    assert final_text == [Writer().write("", "") if approved else ""]


def test_dispatch_push_to_talk_modes_and_ignore_release_for_stop():
    events = []
    backend = SyntheticHotkeyBackend()
    manager = HotkeyManager(backend, on_ptt=lambda mode, down: events.append((mode, down)),
                             on_confirm=lambda _: False, on_stop=lambda: events.append("stop"))
    manager.start()
    for key in config.PUSH_TO_TALK:
        backend.emit(key)
        backend.emit(key, False)
    backend.emit(config.STOP, False)
    backend.emit(config.STOP)
    manager.stop()
    backend.emit(config.STOP)
    assert events == [(mode, down) for mode in (DICTATION, COMMAND, COMPOSE) for down in (True, False)] + ["stop"]


def test_app_kill_switch_during_platform_action_and_fresh_request_after_stop():
    entered, resume = Event(), Event()
    values, owners = [], []

    def factory(io, cancel):
        product = build(io, platform="browser", platform_options={"url": PAGE}, cancel=cancel, llama_port=1)
        assert product.cancel is cancel is io.cancel is product.kernel.cancel
        platform = product.platform
        original_set, original_close = platform.set_value, platform.close
        owners.append(get_ident())

        def block_after_first(node, value):
            original_set(node, value)
            values.append(value)
            if len(values) == 1:
                entered.set()
                assert resume.wait(5)

        def close():
            owners.append(get_ident())
            original_close()

        platform.set_value, platform.close = block_after_first, close
        return product

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend)
    assert app.submit(Utterance("comando antes de iniciar")).result() is None
    app.start()
    try:
        active = app.submit(Utterance("preencha Nome com Ana, E-mail com ana@exemplo.com"))
        assert entered.wait(5)
        assert app.submit(Utterance("pedido concorrente")).result() is None
        backend.emit(config.STOP)
        resume.set()
        assert active.result(timeout=5).reason == "cancelled"
        assert values == ["Ana"] and app.overlay.state == OverlayState.STOPPED
        assert app.submit(Utterance("preencha Nome com Bia")).result(timeout=5).ok
        assert values == ["Ana", "Bia"]
    finally:
        resume.set()
        app.close()
    assert len(owners) == 2 and owners[0] == owners[1] != get_ident()
    assert backend.handler is None
    assert app.submit(Utterance("comando após fechar")).result() is None


def test_app_quits_with_a_pending_confirmation_from_speech():
    def factory(io, cancel):
        product = build(io, platform="browser", platform_options={"url": PAGE}, cancel=cancel, llama_port=1)
        product.platform.page.locator("#next").click()
        return product

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend,
                      speech=ScriptedSpeech([Utterance("hipótese", final=False), Utterance("clique em Enviar")]))
    showing = Event()
    app.overlay.listener = lambda state: showing.set() if state == OverlayState.CONFIRMING else None
    app.start()
    try:
        assert showing.wait(5)
        assert "Enviar" in app.overlay.pending_prompt
        backend.emit(config.STOP)
    finally:
        app.close()
    assert app.cancel.cancelled and not app.overlay.pending_prompt and app.overlay.state == OverlayState.STOPPED


def test_app_reports_platform_startup_failure_and_can_close():
    def factory(_io, _cancel):
        raise RuntimeError("plataforma indisponível")

    app = FlyboardApp(factory, gui=False)
    with pytest.raises(RuntimeError, match="plataforma indisponível"):
        app.start()
    assert app.overlay.state == OverlayState.STOPPED
    app.close()


def test_win32_hook_swallows_only_bound_keys_and_does_not_dispatch_injected_input():
    class Suppressed(Exception):
        pass

    class Listener:
        def __init__(self, *, win32_event_filter):
            self.filter = win32_event_filter

        def start(self):
            pass

        def suppress_event(self):
            raise Suppressed

    bound = {key: 100 + i for i, key in enumerate((*config.PUSH_TO_TALK, config.CONFIRM_YES, config.STOP))}
    keys = SimpleNamespace(**{key: SimpleNamespace(value=SimpleNamespace(vk=code)) for key, code in bound.items()})
    backend = PynputHotkeyBackend(SimpleNamespace(Key=keys, Listener=Listener), "win32")
    events = []
    backend.start(tuple(bound), lambda key, pressed: events.append((key, pressed)))
    ptt = next(iter(config.PUSH_TO_TALK))
    for key, message, flags in (
        (ptt, 0x100, 0), (ptt, 0x100, 0), (ptt, 0x101, 0),
        (config.CONFIRM_YES, 0x100, 0x10), (config.CONFIRM_YES, 0x101, 0x10),
        (config.STOP, 0x100, 0), (config.STOP, 0x100, 0),
    ):
        with pytest.raises(Suppressed):
            backend.listener.filter(message, SimpleNamespace(vkCode=bound[key], flags=flags))
    assert backend.listener.filter(0x100, SimpleNamespace(vkCode=65, flags=0)) is True
    assert events == [(ptt, True), (ptt, False), (config.STOP, True), (config.STOP, True)]


def test_darwin_hook_removes_reserved_events_from_the_stream():
    class Listener:
        def __init__(self, *, darwin_intercept):
            self.intercept = darwin_intercept

        def start(self):
            pass

    key, down, up = next(iter(config.PUSH_TO_TALK)), 10, 11
    keys = SimpleNamespace(**{key: SimpleNamespace(value=SimpleNamespace(vk=100))})
    quartz = SimpleNamespace(CGEventGetIntegerValueField=lambda event, field: event[field],
                            kCGKeyboardEventKeycode="vk", kCGEventSourceUnixProcessID="pid",
                            kCGEventKeyDown=down, kCGEventKeyUp=up)
    backend = PynputHotkeyBackend(SimpleNamespace(Key=keys, Listener=Listener), "darwin", quartz)
    events = []
    backend.start((key,), lambda *entry: events.append(entry))
    ordinary = {"vk": 65, "pid": 0}
    assert backend.listener.intercept(down, ordinary) is ordinary
    assert backend.listener.intercept(down, {"vk": 100, "pid": 12}) is None
    assert backend.listener.intercept(down, {"vk": 100, "pid": 0}) is None
    assert backend.listener.intercept(up, {"vk": 100, "pid": 0}) is None
    assert events == [(key, True), (key, False)]


def test_product_stt_gets_shell_push_to_talk_and_is_closed(monkeypatch):
    stt = object()
    received = []
    listening, closed = Event(), Event()

    class Stream:
        def __init__(self, *, samplerate, blocksize, channels, dtype, callback):
            assert (samplerate, blocksize, channels, dtype) == (16000, 320, 1, "int16")
            self.callback = callback

        def __enter__(self):
            listening.set()

        def __exit__(self, *_):
            closed.set()

    class LocalSpeech:
        def __init__(self, engine, *, events):
            assert engine is stt
            self.events = events

        def utterances(self):
            received.extend(self.events)
            return iter(())

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawInputStream=Stream))
    monkeypatch.setitem(sys.modules, "webrtcvad", SimpleNamespace(Vad=lambda _: None))
    monkeypatch.setitem(sys.modules, "flyboard.speech.capture",
                        SimpleNamespace(LocalSpeech=LocalSpeech, ContinuousCapture=lambda *_: SimpleNamespace(
                            reset=lambda: None), Press=lambda mode: (mode, True),
                                        Release=lambda _: "release"))
    monkeypatch.setitem(sys.modules, "flyboard.speech.engines", SimpleNamespace(SAMPLE_RATE=16000, FRAME_BYTES=640))

    def factory(io, cancel):
        product = build(io, platform="browser", cancel=cancel, llama_port=1)
        product.stt = stt
        return product

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend)
    app.start()
    try:
        assert listening.wait(5)
        assert app.overlay.state == OverlayState.LISTENING
        key, mode = next(iter(config.PUSH_TO_TALK.items()))
        backend.emit(key)
        backend.emit(key, False)
    finally:
        app.close()
    assert closed.wait(5)
    assert received == [(mode, True), "release"]
