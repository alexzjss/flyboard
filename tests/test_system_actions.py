from contextlib import contextmanager

import pytest

from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import CancelToken
from flyboard.core.system import SystemAction, SystemResult
from flyboard.dsl import FlySyntaxError, loads_program
from flyboard.kernel import Kernel
from flyboard.platform import windows_system
from flyboard.router.base import Request
from flyboard.router.model import ModelLayer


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
])
def test_l1_system_commands(command, fly):
    desktop, io = Desktop(), ScriptedIO()
    outcome = Kernel(desktop, io).command(command)
    step = loads_program(fly).steps[0]
    assert desktop.actions == [SystemAction.parse(step.op, step.text)]
    assert outcome.ok and outcome.layer == "L1" and outcome.traces[0].verified
    assert not io.prompts


@pytest.mark.parametrize("fly", ['volume "101"', 'media "cmd.exe"', 'media "next" => changed'])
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
