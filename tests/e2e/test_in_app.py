from collections import deque
from dataclasses import replace
from statistics import median

import pytest

from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.system import SystemResult
from flyboard.dsl import Selector, Step
from flyboard.kernel import Kernel
from flyboard.router import ModelLayer
from flyboard.router.next_step import NextDecision, Trajectories, is_follow_up
from flyboard.speech import CONTINUOUS, Utterance


class Script:
    def __init__(self, *steps):
        self.steps = deque(steps)
        self.contexts = []

    def next_step(self, request, context):
        self.contexts.append(context)
        return self.steps.popleft()


class Desktop:
    def __init__(self, process, screens, *, title="Test app", titles=()):
        self.process, self.title, self.screens = process, title, screens
        self.titles = titles
        self.index = 0
        self.actions = []

    def app_context(self):
        return 1, self.process, self.titles[self.index] if self.titles else self.title

    def snapshot(self):
        nodes = (Node("window", "window", self.title), *self.screens[self.index])
        return UIGraph({node.id: node for node in nodes})

    def invoke(self, node):
        self.actions.append(node.id)
        self.index += 1

    def set_value(self, node, text):
        self.actions.append(text)
        self.screens[self.index] = [replace(item, value=text) if item.id == node.id else item
                                    for item in self.screens[self.index]]

    def press(self, key):
        self.actions.append(key)
        self.index += 1

    def wait_settled(self, *_):
        return True

    def system_action(self, action):
        self.actions.append(action.op.value)
        return SystemResult.VERIFIED


def control(id_, name, *, role="button"):
    return Node(id_, role, name, parent="window", actions=frozenset({"invoke"}))


def invoke(id_):
    return NextDecision("step", Step("invoke", Selector("ref", ref=id_)))


def key(chord):
    return NextDecision("step", Step("key", text=chord))


def set_text(value):
    return NextDecision("step", Step("set", Selector("ref", ref="search"), "{v1}"), {"v1": value})


def search_box():
    return Node("search", "textbox", "Buscar", parent="window", value="",
                states=frozenset({"editable", "focused"}), actions=frozenset({"set_value"}))


def test_spotify_search_then_play_remembers_result_and_redacts_log(tmp_path):
    song = "Minha Faixa Privada"
    desktop = Desktop("spotify.exe", [[control("find", "Search")], [search_box()],
                                      [control("result", song, role="listitem")],
                                      [Node("status", "status", f"Playing {song}")]])
    script = Script(invoke("find"), set_text(song), key("enter"), NextDecision("done"),
                    invoke("result"), NextDecision("done"))
    path = tmp_path / "trajectory.jsonl"
    kernel = Kernel(desktop, ScriptedIO([True] * 3), next_step=script, trajectories=Trajectories(path))
    assert kernel.command("abre o Spotify").ok
    result = kernel.command(f'pesquise "{song}"')
    assert result.ok and result.compiled
    follow_up = kernel.command("dá play nela")
    assert follow_up.ok and not follow_up.compiled
    assert script.contexts[-2].previous_result == song
    assert desktop.actions == ["open_app", "find", song, "enter", "result"]
    assert song not in path.read_text(encoding="utf-8")
    assert '"text": "[redacted]"' in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(("request_text", "screens", "steps"), [
    ("entre em Documentos/Projetos", [[control("a", "Documentos", role="listitem")],
                                      [control("b", "Projetos", role="listitem")],
                                      [Node("path", "heading", "Documentos/Projetos")]],
     (invoke("a"), invoke("b"))),
    ("abra nova aba e pesquise Flyboard", [[], [search_box()], [control("page", "Flyboard", role="link")]],
     (key("ctrl+t"), set_text("Flyboard"), key("enter"))),
    ('mude para o chat "Flyboard"', [[control("history", "Chats")], [control("chat", "Flyboard", role="listitem")],
                                    [Node("heading", "heading", "Flyboard")]], (invoke("history"), invoke("chat"))),
])
def test_in_app_workflows(request_text, screens, steps, record_property):
    desktop = Desktop("app.exe", screens)
    kernel = Kernel(desktop, ScriptedIO([True] * 2), next_step=Script(*steps, NextDecision("done")))
    run, _, _, _, times = kernel.in_app.run(request_text, kernel.envelope)
    assert run.ok
    assert all(trace.verified for trace in run.traces)
    record_property("fake_step_ms", median(times))
    print(f"{request_text}: fake median {median(times):.3f} ms/step")


def test_model_cannot_type_a_value_from_the_app():
    desktop = Desktop("spotify.exe", [[search_box()]])
    kernel = Kernel(desktop, ScriptedIO(), next_step=Script(set_text("invented")))
    run, *_ = kernel.in_app.run("pesquise outra coisa", kernel.envelope)
    assert run.reason == "invalid_next_step"
    assert not desktop.actions


def test_done_after_irrelevant_change_is_unverified_and_not_learned():
    desktop = Desktop("claude.exe", [[control("history", "Chats")], [Node("help", "heading", "Help")]])
    kernel = Kernel(desktop, ScriptedIO([True]), next_step=Script(invoke("history"), NextDecision("done")))
    outcome = kernel.command('mude para o chat "Flyboard"')
    assert not outcome.ok and outcome.reason == "goal_unverified"
    assert not outcome.compiled
    assert not kernel.store.skills


def test_done_waits_for_explorer_to_open_the_folder_after_selection():
    folder = control("folder", "Documents", role="listitem")
    selected = replace(folder, states=frozenset({"selected"}))
    desktop = Desktop("explorer.exe", [[folder], [selected]], title="Administrator")

    def settle(*_):
        desktop.title = "Documents"
        return True

    desktop.wait_settled = settle
    kernel = Kernel(desktop, ScriptedIO([True]), next_step=Script(invoke("folder"), NextDecision("done")))
    run, *_ = kernel.in_app.run("entre em Documentos", kernel.envelope)
    assert run.ok and desktop.title == "Documents"
    assert desktop.actions == ["folder"]


def test_done_without_acting_falls_back_to_model_routing():
    class Policy:
        def plan(self, request, screen):
            return 'invoke button "Flyboard" -- open Flyboard', 1.0

    desktop = Desktop("claude.exe", [[control("chat", "Flyboard")], [Node("name", "heading", "Flyboard")]])
    kernel = Kernel(desktop, ScriptedIO([True]), layers=[ModelLayer(Policy())], next_step=Script(NextDecision("done")))
    outcome = kernel.command('mude para o chat "Flyboard"')
    assert outcome.ok and outcome.layer == "L2"
    assert desktop.actions == ["chat"]


def test_open_new_tab_and_search_routes_to_loop_not_app_launch():
    desktop = Desktop("firefox.exe", [[], [search_box()], [control("page", "Flyboard", role="link")]],
                      titles=("Previous page", "New Tab", "Flyboard — Search"))
    script = Script(key("ctrl+t"), set_text("Flyboard"), key("enter"), NextDecision("done"))
    kernel = Kernel(desktop, ScriptedIO([True, True]), next_step=script)
    outcome = kernel.command("abra nova aba e pesquise Flyboard")
    assert outcome.ok and outcome.layer == "L2-loop"
    assert desktop.actions == ["ctrl+t", "Flyboard", "enter"]


def test_firefox_typing_survives_a_background_tab_update():
    address = replace(search_box(), role="combobox", automation_id="urlbar-input", actions=frozenset({"focus"}))
    old_page = Node("old-page", "group", "Previous page")
    desktop = Desktop("firefox.exe", [[], [address, old_page], [control("page", "Flyboard", role="link")]],
                      titles=("Previous page", "New Tab", "Flyboard — Search"))
    desktop.insert_text = lambda value: desktop.set_value(address, value)

    class UpdatingScript(Script):
        def next_step(self, request, context):
            decision = super().next_step(request, context)
            if decision.step and decision.step.op == "type":
                desktop.screens[1][1] = replace(old_page, states=frozenset({"offscreen"}))
            return decision

    typing = NextDecision("step", Step("type", text="{v1}"), {"v1": "Flyboard"})
    script = UpdatingScript(key("ctrl+t"), typing, key("enter"), NextDecision("done"))
    kernel = Kernel(desktop, ScriptedIO([True, True]), next_step=script)
    outcome = kernel.command("abra nova aba e pesquise Flyboard")
    assert outcome.ok and desktop.actions == ["ctrl+t", "Flyboard", "enter"]


def test_done_after_typing_into_urlbar_does_not_verify_search():
    address = replace(search_box(), name="Address bar", automation_id="urlbar-input")
    desktop = Desktop("firefox.exe", [[address]])
    kernel = Kernel(desktop, ScriptedIO([True]), next_step=Script(set_text("Flyboard"), NextDecision("done")))
    run, *_ = kernel.in_app.run("pesquise Flyboard", kernel.envelope)
    assert desktop.actions == ["Flyboard"]
    assert not run.ok and run.reason == "goal_unverified"


@pytest.mark.parametrize("role", ["textbox", "combobox"])
def test_submitted_search_can_verify_with_a_new_url_and_unchanged_title(role):
    address = replace(search_box(), role=role, name="Address bar", automation_id="urlbar-input",
                      value="https://example.org/")
    results = replace(address, value="https://example.org/search?q=Flyboard", states=frozenset({"editable"}))
    desktop = Desktop("firefox.exe", [[address], [results]])
    script = Script(set_text("Flyboard"), key("enter"), NextDecision("done"))
    kernel = Kernel(desktop, ScriptedIO([True, True]), next_step=script)
    run, *_ = kernel.in_app.run("pesquise Flyboard", kernel.envelope)
    assert run.ok and desktop.actions == ["Flyboard", "enter"]


def test_replayed_search_updates_the_result_in_the_current_window():
    first, second = "Primeira Faixa", "Segunda Faixa"
    desktop = Desktop("spotify.exe", [[control("find", "Search")], [search_box()],
                                      [control("result", first, role="listitem")],
                                      [Node("status", "status", f"Playing {second}")]])
    script = Script(invoke("find"), set_text(first), key("enter"), NextDecision("done"),
                    invoke("result"), NextDecision("done"))
    kernel = Kernel(desktop, ScriptedIO([True] * 8), next_step=script)
    assert kernel.command(f'pesquise "{first}"').compiled

    desktop.index = 0
    desktop.screens[1] = [search_box()]
    desktop.screens[2] = [control("result", second, role="listitem")]
    outcome = kernel.command(f'pesquise "{second}"')
    assert outcome.ok and outcome.layer == "L0"
    assert kernel.command("dá play nela").ok
    assert script.contexts[-2].previous_result == second


def test_search_remembers_result_with_track_and_artist():
    song, label = "Minha Faixa", "Minha Faixa — A Banda"
    desktop = Desktop("spotify.exe", [[search_box()], [control("result", label, role="listitem")],
                                      [Node("status", "status", f"Playing {label}")]])
    script = Script(set_text(song), key("enter"), NextDecision("done"), invoke("result"), NextDecision("done"))
    kernel = Kernel(desktop, ScriptedIO([True, True]), next_step=script)
    assert kernel.command(f'pesquise "{song}"').ok
    assert kernel.command("dá play nela").ok
    assert script.contexts[-2].previous_result == label
    assert len(kernel.io.prompts) == 2


@pytest.mark.parametrize("request_text", ["toque o primeiro", "play first result"])
@pytest.mark.parametrize("play_first", [True, False])
def test_ordinal_playback_checks_first_visible_result(request_text, play_first):
    first, remembered = "Primeira Faixa", "Outra Faixa"
    hidden = replace(control("hidden", "Hidden track", role="listitem"), states=frozenset({"offscreen"}))
    desktop = Desktop("spotify.exe", [[hidden, control("first", first, role="listitem"),
                                       control("other", remembered, role="listitem")],
                                      [Node("status", "status", f"Playing {first if play_first else remembered}")]])
    script = Script(invoke("first" if play_first else "other"), NextDecision("done"))
    kernel = Kernel(desktop, ScriptedIO([True]), next_step=script)
    kernel.in_app.memory[1] = "pesquise Outra Faixa", remembered
    outcome = kernel.command(request_text)
    assert outcome.ok == play_first
    assert outcome.reason == ("" if play_first else "goal_unverified")
    assert not outcome.compiled


@pytest.mark.parametrize(("request_text", "expected"), [
    ("play First Day", False), ("play It Takes Two", False),
    ('play "First Result"', False), ("pesquise First Day", False),
    ("dá play nela", True), ("toque essa", True), ("switch to it", True),
    ("play first result", True), ("toque o primeiro", True),
])
def test_follow_up_must_be_the_whole_unquoted_target(request_text, expected):
    assert is_follow_up(request_text) == expected


@pytest.mark.parametrize(("control_", "step", "label"), [
    (control("other", "Unrelated control"), invoke("other"), "Unrelated control"),
    (search_box(), set_text("Flyboard"), "Buscar"),
])
def test_app_content_cannot_authorize_an_unrequested_click_or_an_edit(control_, step, label):
    desktop = Desktop("spotify.exe", [[control_]])
    io = ScriptedIO()
    kernel = Kernel(desktop, io, next_step=Script(step))
    run, *_ = kernel.in_app.run("pesquise Flyboard", kernel.envelope)
    assert run.reason == "declined"
    assert not desktop.actions
    assert label in io.prompts[0]


@pytest.mark.parametrize("prefix", ["", "Flyboard, "])
def test_continuous_mode_does_not_bypass_calibrated_routing(prefix):
    desktop = Desktop("claude.exe", [[control("history", "Chats")]])
    script = Script()
    kernel = Kernel(desktop, ScriptedIO(), next_step=script)
    assert kernel.handle(Utterance(f'{prefix}mude para o chat "Flyboard"', CONTINUOUS)) is None
    assert not script.contexts
    assert not desktop.actions
