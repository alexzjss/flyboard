from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident

import pytest

from flyboard.app import (
    FlyboardApp,
    HotkeyManager,
    OverlayIO,
    OverlayState,
    SyntheticHotkeyBackend,
    TkOverlayView,
)
from flyboard.app.hotkeys import DEFAULT_BINDINGS
from flyboard.bench import PAGE
from flyboard.core.io import UserIO
from flyboard.core.safety import CancelToken
from flyboard.platform.browser import BrowserPlatform
from flyboard.speech import COMMAND, COMPOSE, DICTATION, ScriptedSpeech, Utterance


@pytest.mark.parametrize(("chord", "expected"), [("alt+y", True), ("alt+n", False), ("ctrl+shift+escape", False)])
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
    assert token.cancelled == (chord == DEFAULT_BINDINGS["stop"])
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


@pytest.mark.parametrize("approved", [True, False])
def test_app_composition_shows_draft_and_only_types_after_approval(approved):
    class Writer:
        def write(self, request, context):
            return "Olá, João! 東京 😀"

    final_text = []

    def factory():
        platform = BrowserPlatform.launch(url=PAGE)
        platform.page.locator("#next").click()
        platform.page.locator("#msg").focus()
        original_close = platform.close

        def close():
            final_text.append(platform.page.locator("#msg").input_value())
            original_close()

        platform.close = close
        return platform

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend, writer=Writer())
    showing = Event()
    app.overlay.listener = lambda state: showing.set() if state == OverlayState.CONFIRMING else None
    app.start()
    try:
        backend.emit(DEFAULT_BINDINGS[COMPOSE])
        assert app.overlay.state == OverlayState.LISTENING
        backend.emit(DEFAULT_BINDINGS[COMPOSE], False)
        assert app.overlay.state == OverlayState.IDLE
        result = app.submit(Utterance("escreva uma saudação", COMPOSE))
        assert showing.wait(5)
        assert app.overlay.draft == Writer().write("", "")
        assert app.overlay.pending_prompt.startswith("Inserir este rascunho?")
        backend.emit(DEFAULT_BINDINGS["yes" if approved else "no"])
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
    for mode in (DICTATION, COMMAND, COMPOSE):
        backend.emit(DEFAULT_BINDINGS[mode])
        backend.emit(DEFAULT_BINDINGS[mode], False)
    backend.emit(DEFAULT_BINDINGS["stop"], False)
    backend.emit(DEFAULT_BINDINGS["stop"])
    manager.stop()
    backend.emit(DEFAULT_BINDINGS["stop"])
    assert events == [(mode, down) for mode in (DICTATION, COMMAND, COMPOSE) for down in (True, False)] + ["stop"]


def test_app_kill_switch_during_platform_action_and_fresh_request_after_stop():
    entered, resume = Event(), Event()
    values, owners = [], []

    def factory():
        platform = BrowserPlatform.launch(url=PAGE)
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
        return platform

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend)
    assert app.submit(Utterance("comando antes de iniciar")).result() is None
    app.start()
    try:
        active = app.submit(Utterance("preencha Nome com Ana, E-mail com ana@exemplo.com"))
        assert entered.wait(5)
        assert app.submit(Utterance("pedido concorrente")).result() is None
        backend.emit(DEFAULT_BINDINGS["stop"])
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
    def factory():
        platform = BrowserPlatform.launch(url=PAGE)
        platform.page.locator("#next").click()
        return platform

    backend = SyntheticHotkeyBackend()
    app = FlyboardApp(factory, gui=False, hotkey_backend=backend,
                      speech=ScriptedSpeech([Utterance("hipótese", final=False), Utterance("clique em Enviar")]))
    showing = Event()
    app.overlay.listener = lambda state: showing.set() if state == OverlayState.CONFIRMING else None
    app.start()
    try:
        assert showing.wait(5)
        assert "Enviar" in app.overlay.pending_prompt
        backend.emit(DEFAULT_BINDINGS["stop"])
    finally:
        app.close()
    assert app.cancel.cancelled and not app.overlay.pending_prompt and app.overlay.state == OverlayState.STOPPED


def test_app_reports_platform_startup_failure_and_can_close():
    def factory():
        raise RuntimeError("plataforma indisponível")

    app = FlyboardApp(factory, gui=False)
    with pytest.raises(RuntimeError, match="plataforma indisponível"):
        app.start()
    assert app.overlay.state == OverlayState.STOPPED
    app.close()
