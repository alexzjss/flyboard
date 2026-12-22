from contextlib import contextmanager

import pytest

from flyboard.core.graph import UIGraph
from flyboard.core.io import ScriptedIO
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
