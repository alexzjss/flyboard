from contextlib import contextmanager
from dataclasses import replace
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
    ("abaixe o volume para 30%", 'volume "30"'),
    ("baixe o volume para 30%", 'volume "30"'),
    ("set volume to 10", 'volume "10"'),
    ("silencie o som", 'volume "mute"'),
    ("mudo", 'volume "mute"'),
    ("próxima faixa", 'media "next"'),
    ("play/pause", 'media "play_pause"'),
    ("abra o Spotify", 'open_app "spotify"'),
    ("foque o Explorador de Arquivos", 'focus_app "explorer"'),
    ("search for Calculadora", 'search "Calculadora"'),
    ("pesquise calculadora no Iniciar", 'search_start "calculadora"'),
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


def test_system_demo_routes_all_four_steps():
    desktop = Desktop()
    outcome = Kernel(desktop, ScriptedIO()).command(
        "abra o Spotify, baixe o volume para 30%, vá para o Explorador e pesquise Downloads",
    )
    assert outcome.ok and [action.value for action in desktop.actions] == ["spotify", 30, "explorer", "Downloads"]
    assert desktop.actions[-1] == SystemAction.parse("search_explorer", "Downloads")


@pytest.mark.parametrize(("command", "op"), [
    ("vá para o Explorador e pesquise Downloads", "search_explorer"),
    ("vá para o Explorador e pesquise Downloads no Iniciar", "search_start"),
    ("vá para o Explorador e pesquise Downloads no menu Iniciar", "search_start"),
    ("focus Firefox and search for Downloads in Start", "search_start"),
    ("pesquise Downloads no Explorador", "search_explorer"),
    ("vá para o Explorador e pesquise Downloads no navegador", "search_browser"),
    ("vá para o Edge e pesquise Downloads", "search"),
    ("abra o Explorador, baixe o volume para 30 e pesquise Downloads", "search_explorer"),
    ("abra o Explorador, procure o app Spotify e pesquise Downloads", "search"),
    ("abra o Explorador, mude para a janela Spotify e pesquise Downloads", "search"),
    ("abra o Explorador e feche a janela Spotify e pesquise Downloads", "search_explorer"),
    ("abra o Explorador e ligue o modo avião e pesquise Downloads", "search"),
    ("abra o Explorador e silencie o som e pause a música e pesquise Downloads", "search_explorer"),
    ("pesquise Fotos no Explorador e depois pesquise Downloads", "search_explorer"),
    ("vá para o Explorador e pesquise Fotos; pesquise Downloads", "search_explorer"),
    ("search Photos in File Explorer; mute; search for Downloads", "search_explorer"),
])
def test_search_target_in_app_sequence(command, op):
    desktop = Desktop()
    assert Kernel(desktop, ScriptedIO([True])).command(command).ok
    assert desktop.actions[-1] == SystemAction.parse(op, "Downloads")


def test_quoted_search_destination_is_literal():
    desktop = Desktop()
    assert Kernel(desktop, ScriptedIO()).command('pesquise "Downloads no menu Iniciar"').ok
    assert desktop.actions[-1] == SystemAction.parse("search", "Downloads no menu Iniciar")


@pytest.mark.parametrize(("command", "destination", "query"), [
    ('search "for sale" in the browser', "search_browser", "for sale"),
    ('pesquise "por acaso" no Explorador', "search_explorer", "por acaso"),
    ('search for "in Start" in Start', "search_start", "in Start"),
    ('pesquise "e depois pause a música"', "search", "e depois pause a música"),
    ('search "A and B, C; D"', "search", "A and B, C; D"),
])
def test_quoted_search_arguments_are_parsed_after_syntax(command, destination, query):
    desktop = Desktop()
    assert Kernel(desktop, ScriptedIO()).command(command).ok
    assert desktop.actions == [SystemAction.parse(destination, query)]


@pytest.mark.parametrize(("command", "expected"), [
    ('search "for sale" in the browser', [("search_browser", "for sale")]),
    ('pesquise "por acaso" no Explorador', [("search_explorer", "por acaso")]),
    ('search for "in Start" in Start', [("search_start", "in Start")]),
    ('pesquise "e depois pause a música"', [("search", "e depois pause a música")]),
    ('search "A and B, C; D"', [("search", "A and B, C; D")]),
    ('search "songs in browser"', [("search", "songs in browser")]),
    ('pesquise "X no menu Iniciar"', [("search", "X no menu Iniciar")]),
    ('search for train timetables in the Start menu', [("search_start", "train timetables")]),
    ('pesquise X no menu Iniciar', [("search_start", "X")]),
    ('pesquise X no Iniciar', [("search_start", "X")]),
    ('search for X in Start', [("search_start", "X")]),
    ('pesquise X no Explorador de Arquivos', [("search_explorer", "X")]),
    ('search for X in File Explorer', [("search_explorer", "X")]),
    ('pesquise X no navegador', [("search_browser", "X")]),
    ('search for X in browser', [("search_browser", "X")]),
    ('search for Play and Pause Music', [("search", "Play and Pause Music")]),
    ('pesquise Design and Open Source', [("search", "Design and Open Source")]),
    ('type play and pause', [("type", "play and pause")]),
    ('digite play and pause', [("type", "play and pause")]),
    ('type "hello and then mute"', [("type", "hello and then mute")]),
    ('digite "olá e depois silencie"', [("type", "olá e depois silencie")]),
    ('type hello and then mute and pause the music', [("type", "hello"), ("volume", "mute"), ("media", "pause")]),
    ('digite "olá" e silencie o som', [("type", "olá"), ("volume", "mute")]),
    ('digite "olá" no campo Mensagem e silencie o som', [("set", "olá"), ("volume", "mute")]),
    ('set volume to 35 and resume playback', [("volume", "35"), ("media", "play")]),
    ('mute and pause music', [("volume", "mute"), ("media", "pause")]),
    ('open Spotify; set volume to 30', [("open_app", "spotify"), ("volume", "30")]),
    ('abra o Explorador, baixe o volume para 30 e pesquise X',
     [("open_app", "explorer"), ("volume", "30"), ("search_explorer", "X")]),
    ('focus File Explorer and mute and search for X', [("focus_app", "explorer"), ("volume", "mute"),
                                                       ("search_explorer", "X")]),
    ('search X in File Explorer; search Y', [("search_explorer", "X"), ("search_explorer", "Y")]),
    ('pesquise X no Explorador e depois pesquise Y', [("search_explorer", "X"), ("search_explorer", "Y")]),
    ('vá para o Explorador e pesquise X; pesquise Y', [("focus_app", "explorer"), ("search_explorer", "X"),
                                                      ("search_explorer", "Y")]),
    ('search X in File Explorer; mute; search Y', [("search_explorer", "X"), ("volume", "mute"),
                                                  ("search_explorer", "Y")]),
    ('search X in File Explorer; focus Spotify; search Y', [("search_explorer", "X"), ("focus_app", "spotify"),
                                                           ("search", "Y")]),
    ('search X in File Explorer; search Y in Start; search Z', [("search_explorer", "X"), ("search_start", "Y"),
                                                               ("search", "Z")]),
    ('vá para o Explorador e pesquise X no menu Iniciar', [("focus_app", "explorer"), ("search_start", "X")]),
    ('vá para o Explorador e pesquise X no navegador', [("focus_app", "explorer"), ("search_browser", "X")]),
    ('pesquise "X e depois pause a música" e depois silencie', [("search", "X e depois pause a música"),
                                                                 ("volume", "mute")]),
    ('turn off Wi-Fi; mute', [("wifi", "off"), ("volume", "mute")]),
    ('conecte à rede "Café e Depois"; silencie', [("wifi_connect", "Café e Depois"), ("volume", "mute")]),
])
def test_system_parser_corpus(command, expected):
    field = Node("field", "textbox", "Mensagem", actions=frozenset({"set_value"}))
    proposal = RuleLayer(system=True).propose(Request(command), UIGraph({field.id: field}))
    assert proposal is not None
    assert [(step.op, render(step.text, proposal.env)) for step in proposal.program.steps] == expected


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

        def is_app_window(self, hwnd, exe):
            return self.process_name(hwnd) == exe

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


def test_open_activates_new_window_when_shell_launches_in_background(monkeypatch):
    class Win:
        foreground = 1
        launched = False

        def window(self):
            return self.foreground, None

        def process_name(self, hwnd):
            return {1: "notepad.exe", 2: "brave.exe"}[hwnd]

        def is_app_window(self, hwnd, exe):
            return self.process_name(hwnd) == exe

        def app_windows(self, executable):
            return [2] if self.launched else []

        def activate(self, hwnd):
            self.foreground = hwnd

    win = Win()
    desktop = SimpleNamespace(_win=win, cancel=CancelToken())
    monkeypatch.setattr(windows_system, "_launch_target", lambda app: "brave.exe")
    def start(exe, *, arguments):
        assert exe == "brave.exe"
        assert arguments == "--force-renderer-accessibility"
        win.launched = True

    monkeypatch.setattr(windows_system.os, "startfile", start, raising=False)
    assert windows_system.app_action(desktop, "brave", True) is SystemResult.VERIFIED


def test_open_existing_renderer_app_reports_unconfirmed_accessibility_without_restart(monkeypatch):
    win = SimpleNamespace(window=lambda: (1, None), is_app_window=lambda *_: True)
    notices = []
    desktop = SimpleNamespace(_win=win, cancel=CancelToken(), app_notice=notices.append)
    monkeypatch.setattr(windows_system, "_launch_target", lambda _: pytest.fail("must not relaunch"))
    assert windows_system.app_action(desktop, "spotify", True) is SystemResult.VERIFIED
    assert "não posso confirmar" in notices[0]


def test_focus_dismisses_start_search_before_switching_apps():
    foreground = [1]
    win = SimpleNamespace(
        window=lambda: (foreground[0], None),
        process_name=lambda hwnd: {1: "searchapp.exe", 2: "spotify.exe", 3: "explorer.exe"}[hwnd],
        is_app_window=lambda hwnd, exe: hwnd == 2 and exe == "spotify.exe",
        app_windows=lambda exe: [2],
    )

    def dismiss(keys):
        assert keys == "esc"
        foreground[0] = 3

    def activate(hwnd):
        assert foreground[0] == 3
        foreground[0] = hwnd

    win.activate = activate
    desktop = SimpleNamespace(_win=win, cancel=CancelToken(), press=dismiss)
    assert windows_system.app_action(desktop, "spotify", False) is SystemResult.VERIFIED


@pytest.mark.parametrize(("readback", "expected"), [
    (True, SystemResult.VERIFIED), (False, SystemResult.UNVERIFIED),
])
def test_core_audio_verifies_mute_read_back(monkeypatch, readback, expected):
    @contextmanager
    def audio():
        def mute(target, event):
            assert target is True

        yield SimpleNamespace(SetMute=mute, GetMute=lambda: readback)

    monkeypatch.setattr(windows_system, "_audio_endpoint", audio)
    assert windows_system.volume("mute") is expected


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


@pytest.mark.parametrize(("readback", "focus_hwnd", "expected_keys"), [
    ("Downloads", 1, ["ctrl+a", "enter"]),
    ("Downloads", 2, ["ctrl+a", "enter"]),
    ("Downloads", 3, []),
    ("wrong", 1, ["ctrl+a"]),
])
@pytest.mark.parametrize("shows_results", [False, True])
def test_explorer_search_only_submits_verified_search_box(monkeypatch, readback, focus_hwnd, expected_keys, shows_results):
    keys = []
    foreground = 1
    box = Node("search", "textbox", value="", automation_id="SearchEditBox", actions=frozenset({"focus"}),
               states=frozenset({"editable"}))
    other = Node("address", "textbox", states=frozenset({"editable", "focused"}))
    graph = UIGraph({box.id: box, other.id: other})

    def focus(node):
        nonlocal foreground, graph
        assert node == box
        foreground = focus_hwnd
        graph = UIGraph({box.id: Node(box.id, box.role, value="", automation_id=box.automation_id,
                                     states=frozenset({"editable", "focused"}))})

    def insert(query):
        nonlocal graph
        assert query == "Downloads"
        graph = UIGraph({box.id: Node(box.id, box.role, value=readback, automation_id=box.automation_id,
                                     states=frozenset({"editable", "focused"}))})

    win = SimpleNamespace(window=lambda: (foreground, None), root_owner=lambda hwnd: {1: 1, 2: 1, 3: 3}[hwnd],
                          is_app_window=lambda hwnd, exe: hwnd == 1 and exe == "explorer.exe",
                          title=lambda _: "Search Results" if shows_results and "enter" in keys else "Home")
    desktop = SimpleNamespace(_win=win, cancel=CancelToken(), snapshot=lambda: graph,
                              focus=focus, press=keys.append, insert_text=insert)
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check: check())
    result = windows_system.search_explorer(desktop, "Downloads")
    expected = SystemResult.VERIFIED if shows_results and "enter" in expected_keys else SystemResult.UNVERIFIED
    assert result is expected and keys == expected_keys


@pytest.mark.parametrize("updated,expected", [
    (True, SystemResult.VERIFIED), (False, SystemResult.UNVERIFIED),
])
def test_explorer_repeated_search_with_unchanged_title(monkeypatch, updated, expected):
    keys = []
    query = []
    box = Node("search", "textbox", automation_id="SearchEditBox", actions=frozenset({"focus"}),
               states=frozenset({"editable", "focused"}))
    pane = Node("results", "list", automation_id="ItemsView")

    def snapshot():
        filename = "after.txt" if updated and "enter" in keys else "before.txt"
        value = query[-1] if query else "previous query"
        item = Node(filename, "listitem", filename, parent=pane.id)
        return UIGraph({node.id: node for node in (replace(box, value=value), pane, item)})

    win = SimpleNamespace(window=lambda: (1, None), root_owner=lambda hwnd: hwnd,
                          is_app_window=lambda *_: True, title=lambda _: "Search Results")
    desktop = SimpleNamespace(_win=win, cancel=CancelToken(), snapshot=snapshot,
                              focus=lambda _: None, press=keys.append, insert_text=query.append)
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check: check())
    assert windows_system.search_explorer(desktop, "report") is expected
    assert keys == ["ctrl+a", "enter"]


def test_open_uses_topmost_window_when_chrome_has_multiple_windows():
    active = [1]
    win = SimpleNamespace(window=lambda: (active[0], None),
                          process_name=lambda hwnd: "explorer.exe" if hwnd == 1 else "chrome.exe",
                          is_app_window=lambda hwnd, exe: hwnd in (2, 3) and exe == "chrome.exe",
                          app_windows=lambda exe: [3, 2],
                          activate=lambda hwnd: active.__setitem__(0, hwnd))
    desktop = SimpleNamespace(_win=win, cancel=CancelToken())
    assert windows_system.app_action(desktop, "chrome", True) is SystemResult.VERIFIED
    assert active == [3]


@pytest.mark.parametrize("system", [False, True])
@pytest.mark.parametrize("verb", ["digite", "type"])
def test_type_keeps_system_words_as_literal_text(system, verb):
    proposal = RuleLayer(system=system).propose(Request(f"{verb} play and pause"), UIGraph({}))
    assert [step.op for step in proposal.program.steps] == ["type"]
    assert proposal.env == {"v1": "play and pause"}


@pytest.mark.parametrize("query", ["Play and Pause Music", "Design and Open Source"])
@pytest.mark.parametrize("verb", ["pesquise", "search for"])
def test_windows_search_keeps_command_words_in_query(query, verb):
    proposal = RuleLayer(system=True).propose(Request(f"{verb} {query}"), UIGraph({}))
    step, = proposal.program.steps
    assert step.op == "search" and render(step.text, proposal.env) == query


def test_conjunction_uses_the_actual_windows_command_grammar():
    proposal = RuleLayer(system=True).propose(Request("set volume to 35 and resume playback"), UIGraph({}))
    assert [(step.op, step.text) for step in proposal.program.steps] == [("volume", "35"), ("media", "play")]


def test_windows_search_can_be_followed_by_an_explicit_command():
    proposal = RuleLayer(system=True).propose(
        Request("pesquise Play and Pause Music e depois foque o Chrome"), UIGraph({}))
    assert [step.op for step in proposal.program.steps] == ["search", "focus_app"]
    assert proposal.program.steps[0].text == "Play and Pause Music"


def test_named_field_stops_before_the_following_system_command():
    field = Node("field", "textbox", "Mensagem", actions=frozenset({"set_value"}))
    proposal = RuleLayer(system=True).propose(
        Request('digite "olá" no campo Mensagem e silencie o som'), UIGraph({field.id: field}))
    field_step, volume = proposal.program.steps
    assert field_step.op == "set" and field_step.selector.name == "Mensagem"
    assert proposal.env == {"v1": "olá"}
    assert (volume.op, volume.text) == ("volume", "mute")


def test_typing_skill_does_not_swallow_an_explicit_system_command():
    store = SkillStore()
    store.add(Skill("write", params=("text",), triggers=("type {text}",), steps=(Step("type", text="{text}"),)))
    assert store.match("type play and pause", UIGraph({}))[1] == {"text": "play and pause"}
    assert store.match("type hello and then mute", UIGraph({})) is None
    assert store.match("type hello and then mute and pause the music", UIGraph({})) is None
    store.add(Skill("quoted_write", params=("text",), triggers=('type "{text}"',),
                    steps=(Step("type", text="{text}"),)))
    assert store.match('type "hello and then mute and pause the music"', UIGraph({}))[1] == {
        "text": "hello and then mute and pause the music",
    }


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

    root = Node("window", "window", name="Settings")
    panel = Node("group", "group", parent=root.id)
    title = Node("title", "text", name="Sound", parent=panel.id)
    desktop.snapshot = lambda: UIGraph({n.id: n for n in (root, panel, title)})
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
