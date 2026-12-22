from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from flyboard.app.build import build
from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import CancelToken, Envelope, Risk
from flyboard.core.system import SystemAction, SystemResult
from flyboard.dsl import FlySyntaxError, Skill, Step, loads_program, render
from flyboard.kernel import Kernel
from flyboard.platform import windows_system
from flyboard.router.base import Request
from flyboard.router.model import ModelLayer
from flyboard.router.rules import RuleLayer
from flyboard.skills.store import SkillStore


class Desktop:
    def __init__(self, result=SystemResult.VERIFIED):
        self.result = result
        self.actions = []

    def snapshot(self):
        return UIGraph({})

    def system_action(self, action):
        self.actions.append(action)
        return self.result


@pytest.mark.parametrize(("command", "fly"), [
    ("ajuste o volume para 35%", 'volume "35"'),
    ("set volume to 10", 'volume "10"'),
    ("silencie o som", 'volume "mute"'),
    ("próxima faixa", 'media "next"'),
    ("play/pause", 'media "play_pause"'),
    ("abra o Spotify", 'open_app "spotify"'),
    ("foque o Explorador de Arquivos", 'focus_app "explorer"'),
    ("search for Calculadora", 'search "Calculadora"'),
    ("abra as Configurações de Wi-Fi", 'settings "wifi"'),
    ("turn on Wi-Fi", 'wifi "on"'),
    ("pause a música", 'media "pause"'),
])
def test_l1_system_commands(command, fly):
    desktop, io = Desktop(), ScriptedIO()
    outcome = Kernel(desktop, io).command(command)
    step = loads_program(fly).steps[0]
    assert desktop.actions == [SystemAction.parse(step.op, step.text)]
    assert outcome.ok and outcome.layer == "L1" and outcome.traces[0].verified
    assert not io.prompts


@pytest.mark.parametrize("fly", [
    'volume "101"', 'media "cmd.exe"', 'media "next" => changed', 'open_app "powershell"',
    'settings "ms-settings:arbitrary"', 'wifi "toggle"',
])
def test_invalid_system_steps_are_rejected(fly):
    with pytest.raises(FlySyntaxError):
        loads_program(fly)


def test_model_cannot_emit_privileged_system_verbs():
    class Policy:
        def plan(self, request, graph):
            return 'volume "10"', 1.0

    assert ModelLayer(Policy()).propose(Request("volume 10"), UIGraph({})) is None


def test_sent_but_unverified_does_not_retry_or_claim_success():
    desktop, io = Desktop(SystemResult.UNVERIFIED), ScriptedIO()
    outcome = Kernel(desktop, io).command("next track")
    assert not outcome.ok and outcome.reason == "unverified"
    assert len(desktop.actions) == 1 and io.messages[0].startswith("Comando enviado")


@pytest.mark.parametrize(("readback", "expected"), [
    (0.35, SystemResult.VERIFIED), (0.5, SystemResult.UNVERIFIED),
])
def test_core_audio_verifies_read_back(monkeypatch, readback, expected):
    class Endpoint:
        def SetMasterVolumeLevelScalar(self, target, event):
            assert target == 0.35

        def GetMasterVolumeLevelScalar(self):
            return readback

    @contextmanager
    def audio():
        yield Endpoint()

    monkeypatch.setattr(windows_system, "_audio_endpoint", audio)
    assert windows_system.volume(35) is expected


def test_focus_checks_foreground_executable(monkeypatch):
    class Win:
        foreground = 1

        def window(self):
            return self.foreground, None

        def process_name(self, hwnd):
            return {1: "notepad.exe", 2: "spotify.exe"}[hwnd]

        def is_app_window(self, hwnd):
            return True

        def app_windows(self, executable):
            assert executable == "spotify.exe"
            return [2]

        def activate(self, hwnd):
            self.foreground = hwnd

    desktop = Desktop()
    desktop._win, desktop.cancel = Win(), CancelToken()
    assert windows_system.app_action(desktop, "spotify", False) is SystemResult.VERIFIED
    assert desktop._win.foreground == 2
    desktop._win.foreground = 1
    monkeypatch.setattr(desktop._win, "activate", lambda hwnd: None)
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check: check())
    assert windows_system.app_action(desktop, "spotify", False) is SystemResult.UNVERIFIED


def test_start_search_never_runs_a_result():
    class Search(Desktop):
        cancel = CancelToken()
        opened = False
        value = ""
        keys = []

        def window(self):
            return 1, None

        def process_name(self, hwnd):
            return "searchhost.exe" if self.opened else "notepad.exe"

        def snapshot(self):
            node = Node("box", "textbox", value=self.value, states=frozenset({"focused", "editable"}))
            return UIGraph({"box": node})

        def press(self, keys):
            self.keys.append(keys)
            if keys == "win+s":
                self.opened = True

        def insert_text(self, value):
            self.value = value

    desktop = Search()
    desktop._win = desktop
    assert windows_system.search(desktop, "Calculadora") is SystemResult.VERIFIED
    assert desktop.keys == ["win+s", "ctrl+a"]
    assert desktop.value == "Calculadora"


def test_open_uses_topmost_window_when_chrome_has_multiple_windows():
    active = [1]
    win = SimpleNamespace(window=lambda: (active[0], None),
                          process_name=lambda hwnd: "explorer.exe" if hwnd == 1 else "chrome.exe",
                          is_app_window=lambda hwnd: True, app_windows=lambda exe: [3, 2],
                          activate=lambda hwnd: active.__setitem__(0, hwnd))
    desktop = SimpleNamespace(_win=win, cancel=CancelToken())
    assert windows_system.app_action(desktop, "chrome", True) is SystemResult.VERIFIED
    assert active == [3]


@pytest.mark.parametrize("system", [False, True])
def test_type_keeps_system_words_as_literal_text(system):
    proposal = RuleLayer(system=system).propose(Request("digite play and pause"), UIGraph({}))
    assert [step.op for step in proposal.program.steps] == ["type"]
    assert proposal.env == {"v1": "play and pause"}


@pytest.mark.parametrize("query", ["Play and Pause Music", "Design and Open Source"])
def test_windows_search_keeps_command_words_in_query(query):
    proposal = RuleLayer(system=True).propose(Request(f"pesquise {query}"), UIGraph({}))
    step, = proposal.program.steps
    assert step.op == "search" and render(step.text, proposal.env) == query


def test_windows_search_can_be_followed_by_an_explicit_command():
    proposal = RuleLayer(system=True).propose(
        Request("pesquise Play and Pause Music e depois foque o Chrome"), UIGraph({}))
    assert [step.op for step in proposal.program.steps] == ["search", "focus_app"]
    assert proposal.program.steps[0].text == "Play and Pause Music"


def test_typing_skill_does_not_swallow_an_explicit_system_command():
    store = SkillStore()
    store.add(Skill("write", params=("text",), triggers=("type {text}",), steps=(Step("type", text="{text}"),)))
    assert store.match("type play and pause", UIGraph({}))[1] == {"text": "play and pause"}
    assert store.match("type hello and then mute", UIGraph({})) is None


@pytest.mark.parametrize(("command", "op", "value"), [
    ("desligue o Wi-Fi", "wifi", "off"),
    ('conecte à rede "Minha Rede"', "wifi_connect", "Minha Rede"),
    ("ligue o modo avião", "airplane", "on"),
    ("turn off airplane mode", "airplane", "off"),
])
@pytest.mark.parametrize("approved", [False, True])
def test_radio_and_network_confirm_even_with_commit_envelope(command, op, value, approved):
    desktop, io = Desktop(), ScriptedIO([approved])
    outcome = Kernel(desktop, io, envelope=Envelope(max_risk=Risk.COMMIT)).command(command)
    assert len(io.prompts) == 1 and value in io.prompts[0]
    if approved:
        assert outcome.ok and desktop.actions == [SystemAction.parse(op, value)]
    else:
        assert outcome.reason == "declined" and not desktop.actions


def test_settings_does_not_verify_on_sidebar_text(monkeypatch):
    node = Node("sidebar", "text", name="Sound")
    desktop = Desktop()
    desktop.cancel = CancelToken()
    desktop.snapshot = lambda: UIGraph({"sidebar": node})
    monkeypatch.setattr(windows_system, "_settings_window", lambda platform: True)
    monkeypatch.setattr(windows_system, "_open_settings", lambda page: True)
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check: check())
    assert windows_system.settings(desktop, "sound") is SystemResult.UNVERIFIED
    node = Node("header", "text", name="Sound", automation_id="PageHeader")
    assert windows_system.settings(desktop, "sound") is SystemResult.VERIFIED


def test_media_verifies_session_change_and_does_not_blindly_toggle(monkeypatch):
    reads = iter([("Spotify", "playing", None), ("Spotify", "paused", None), None])

    async def session(track):
        assert not track
        return next(reads)

    sent = []
    monkeypatch.setattr(windows_system, "_media_session", session)
    assert windows_system.media(CancelToken(), "pause", lambda: sent.append(True)) is SystemResult.VERIFIED
    assert windows_system.media(CancelToken(), "play", lambda: sent.append(True)) is SystemResult.UNAVAILABLE
    assert sent == [True]


def test_wifi_verifies_native_radio_state(monkeypatch):
    class Radio:
        kind = "wifi"
        state = "on"

        @staticmethod
        async def get_radios_async():
            return [radio]

        @staticmethod
        async def request_access_async():
            return "allowed"

        async def set_state_async(self, state):
            self.state = state
            return "allowed"

    radio = Radio()
    api = SimpleNamespace(Radio=Radio, RadioKind=SimpleNamespace(WI_FI="wifi"),
                          RadioState=SimpleNamespace(ON="on", OFF="off"),
                          RadioAccessStatus=SimpleNamespace(ALLOWED="allowed"))
    monkeypatch.setattr(windows_system, "_radio_api", lambda: api)
    assert windows_system.wifi(SimpleNamespace(cancel=CancelToken()), False) is SystemResult.VERIFIED
    assert radio.state == "off"


def test_product_routes_windows_system_actions_without_models(monkeypatch):
    desktop = Desktop()
    monkeypatch.setattr("flyboard.app.build.create", lambda *args, **kwargs: desktop)
    monkeypatch.setattr("flyboard.app.build._models", lambda *args, **kwargs: {})
    product = build(ScriptedIO(), platform="windows")
    assert product.kernel.command("abra o Spotify").ok
    assert desktop.actions == [SystemAction.parse("open_app", "spotify")]


def test_wifi_settings_fallback_does_not_verify_radio_state(monkeypatch):
    def unavailable():
        raise ImportError

    pages = []
    monkeypatch.setattr(windows_system, "_radio_api", unavailable)
    monkeypatch.setattr(windows_system, "_open_settings", lambda page: pages.append(page) or True)
    assert windows_system.wifi(SimpleNamespace(cancel=CancelToken()), True) is SystemResult.UNVERIFIED
    assert pages == ["wifi"]
