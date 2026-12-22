"""B4 acceptance tests and opt-in CPU routing benchmark; no browser needed."""
import json
import os
import platform
import statistics
import time
from dataclasses import replace

import pytest

from b4_requests import IN_GRAMMAR, OUTSIDE_GRAMMAR
from datagen.tree import Node as SyntheticNode
from datagen.tree import serialize
from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import Risk, classify
from flyboard.dsl import Cond, Selector, Skill, Step, dumps, loads, loads_program
from flyboard.dsl.ast import render
from flyboard.executor import Interpreter
from flyboard.kernel import Kernel
from flyboard.router import ModelLayer, Request, Router, RuleLayer
from flyboard.router._ranker_weights import WEIGHTS
from flyboard.router.base import RISK_SHIFT, THRESHOLDS
from flyboard.router.calibration import journal_thresholds
from flyboard.router.ranker import ElementRanker, journal_pairs, synthetic_pairs, train
from flyboard.skills import SkillLayer, SkillStore, compile_skill
from flyboard.verifier import resolve


def graph(*nodes):
    return UIGraph({node.id: node for node in nodes})


def control(id_, role, name="", parent="window", *actions):
    return Node(id_, role, name, parent=parent, actions=frozenset(actions))


def corpus_graph(portuguese):
    def label(pt, en):
        return pt if portuguese else en

    suffix = "" if portuguese else "_en"
    return graph(
        Node("window", "window", "Demo"),
        control("save" + suffix, "button", label("Salvar", "Save"), "window", "invoke"),
        control("help" + suffix, "link", label("Ajuda", "Help"), "window", "invoke"),
        control("name" + suffix, "textbox", label("Nome", "Name"), "window", "set_value"),
        control("location", "textbox", label("Cidade e estado", "City and State"), "window", "set_value"),
        control("remember" + suffix, "checkbox", label("Lembrete", "Reminder"), "window", "toggle"),
        control("colors", "list", label("Cores", "Colors")),
        control("blue" + suffix, "listitem", label("Azul", "Blue"), "colors", "invoke"),
        control("green" + suffix, "listitem", label("Verde", "Green"), "colors", "invoke"),
        control("feed", "group", label("Histórico", "History"), "window", "scroll"),
        control("next", "button", label("Próximo", "Next"), "window", "invoke"),
        control("previous", "button", label("Anterior", "Previous"), "window", "invoke"),
    )


def test_fixed_bilingual_corpus():
    router = Router([RuleLayer()])
    assert len(IN_GRAMMAR) == 60 and len(OUTSIDE_GRAMMAR) == 40
    hits = 0
    wrong = []
    for index, (command, expected) in enumerate(IN_GRAMMAR):
        screen = corpus_graph(index < 30)
        proposal = router.route(Request(command), screen).proposal
        if proposal is None:
            continue
        actual = []
        for step in proposal.program.steps:
            candidates = resolve(step.selector, screen, proposal.env, step.op) if step.selector else []
            actual.append((step.op, candidates[0].id if len(candidates) == 1 else "",
                           render(step.text, proposal.env) if step.text is not None else step.arg))
        if actual == [expected]:
            hits += 1
        else:
            wrong.append((command, actual))
    outside = [command for index, command in enumerate(OUTSIDE_GRAMMAR)
               if router.route(Request(command), corpus_graph(index < 20)).proposal is not None]
    print(f"L1 accuracy: {hits}/60; out-of-grammar abstention: {40 - len(outside)}/40")
    assert hits >= 48 and not wrong and not outside, (hits, wrong, outside)


def test_relative_navigation_and_ambiguous_list_options():
    layer = RuleLayer()
    assert layer.propose(Request("next"), graph()).program.steps[0].text == "tab"
    assert layer.propose(Request("next!"), graph()).program.steps[0].text == "tab"
    assert layer.propose(Request("previous"), graph()).program.steps[0].text == "shift+tab"
    screen = graph(
        control("a", "list", "Favorites"), control("b", "list", "Categories"),
        control("x", "listitem", "Blue", "a", "invoke"),
        control("y", "listitem", "Blue", "b", "invoke"),
    )
    router = Router([layer])
    assert router.route(Request("select Blue"), screen).proposal is None
    proposal = router.route(Request("select Blue in Favorites"), screen).proposal
    assert resolve(proposal.program.steps[0].selector, screen, {}) == [screen.get("x")]


def test_offscreen_exact_label_blocks_visible_partial_match():
    exact = control("save", "button", "Save", "window", "invoke")
    draft = control("draft", "button", "Save draft", "window", "invoke")
    rule = RuleLayer()
    offscreen = replace(exact, states=frozenset({"offscreen"}))

    assert rule.propose(Request("click Save"), graph(offscreen, draft)) is None
    visible = graph(exact, draft)
    proposal = rule.propose(Request("click Save"), visible)
    assert resolve(proposal.program.steps[0].selector, visible, {}) == [exact]


def test_bare_conjunction_cannot_truncate_a_value_and_launch_an_app():
    screen = corpus_graph(False)
    layer = RuleLayer()
    assert layer.propose(Request("fill Name with Design and Open Source"), screen) is None
    assert layer.propose(Request("type Design and Open Source"), screen) is None

    literal = layer.propose(Request('fill Name with "Design and Open Source"'), screen)
    assert literal.env == {"v1": "Design and Open Source"}
    assert [step.op for step in literal.program.steps] == ["set"]
    for command in ('fill Name with Design and then open Source', 'fill Name with "Design" and open Source'):
        explicit = layer.propose(Request(command), screen)
        assert explicit.env == {"v1": "Design"}
        assert [step.op for step in explicit.program.steps] == ["set", "open"]


@pytest.mark.parametrize("verb,name,city,state,join,with_", [
    ("preencha", "Nome", "Cidade", "Estado", " E ", " com "),
    ("fill", "Name", "City", "State", " AND ", " with "),
])
def test_fill_conjunction_consults_labels(verb, name, city, state, join, with_):
    def field(id_, label):
        return control(id_, "textbox", label, "window", "set_value")

    compound = f"{city}{join}{state}"
    separate = graph(field("name", name), field("city", city), field("state", state))
    both = graph(*separate, field("whole", compound))
    router = Router([RuleLayer()])
    joined = f"{compound}{with_}X"
    separate_pairs = f"{city}{with_}X{join}{state}{with_}Y"

    def check(command, screen, ids, values):
        proposal = router.route(Request(command), screen).proposal
        assert proposal is not None
        assert [resolve(step.selector, screen, proposal.env, step.op)[0].id for step in proposal.program.steps] == ids
        assert list(proposal.env.values()) == values

    check(f"{verb} {joined}", both, ["whole"], ["X"])
    check(f'{verb} {name}{with_}"A{join}{city}{with_}Z", {joined}', both, ["name", "whole"],
          [f"A{join}{city}{with_}Z", "X"])
    check(f"{verb} {separate_pairs}", separate, ["city", "state"], ["X", "Y"])
    assert router.route(Request(f"{verb} {joined}"), separate).proposal is None
    assert router.route(Request(f"{verb} {name}{with_}A{join}{joined}"), separate).proposal is None


@pytest.mark.parametrize(("command", "ids", "values"), [
    ("preencha endereco com Rua 1 e Nome com Ana", ["address", "name"], ["Rua 1", "Ana"]),
    ("preencha Nome com Ana, endereco com Rua 1", ["name", "address"], ["Ana", "Rua 1"]),
    ("fill Name with Ana and Bia, Email with a@example.org", ["name", "email"], ["Ana and Bia", "a@example.org"]),
    ("fill Email with a@example.org, Name with Ana", ["email", "name"], ["a@example.org", "Ana"]),
])
def test_batch_fill_uses_the_same_label_matching_as_single_fill(command, ids, values):
    screen = graph(
        control("address", "textbox", "Endereço", "window", "set_value"),
        control("name", "textbox", "Nome" if command.startswith("preencha") else "Full Name", "window", "set_value"),
        control("email", "textbox", "Email", "window", "set_value"),
    )
    proposal = Router([RuleLayer()]).route(Request(command), screen).proposal
    assert proposal is not None
    assert [resolve(step.selector, screen, proposal.env, step.op)[0].id for step in proposal.program.steps] == ids
    assert list(proposal.env.values()) == values


def test_batch_fill_abstains_on_ambiguous_partial_label():
    screen = graph(
        control("full", "textbox", "Full Name", "window", "set_value"),
        control("user", "textbox", "User Name", "window", "set_value"),
        control("email", "textbox", "Email", "window", "set_value"),
    )
    assert RuleLayer().propose(Request("fill Email with a@example.org, Name with Ana"), screen) is None


@pytest.mark.parametrize(("command", "labels"), [
    ("fill Name with Ana, Work and Email with a@example.org", ["Name", "Work Email"]),
    ("fill Name with Ana Work, Email with a@example.org", ["Name", "Work Email"]),
    ("preencha Nome com Ana, Cidade e estado com SP", ["Nome", "Cidade e estado de origem"]),
    ("fill Name with Ana and City and State with SP", ["Name", "City and State", "State"]),
    ("fill Email with a@example.org, Work Email with b@example.org", ["Email"]),
])
def test_batch_fill_abstains_on_unsafe_assignments(command, labels):
    screen = graph(*(control(str(index), "textbox", label, "window", "set_value")
                     for index, label in enumerate(labels)))
    assert RuleLayer().propose(Request(command), screen) is None


def test_batch_fill_can_address_distinct_email_fields():
    screen = graph(
        control("personal", "textbox", "Email", "window", "set_value"),
        control("work", "textbox", "Work Email", "window", "set_value"),
    )
    proposal = Router([RuleLayer()]).route(
        Request("fill Email with a@example.org, Work Email with b@example.org"), screen
    ).proposal
    assert [resolve(step.selector, screen, proposal.env, step.op)[0].id for step in proposal.program.steps] == [
        "personal", "work",
    ]
    assert list(proposal.env.values()) == ["a@example.org", "b@example.org"]


class Desk:
    def __init__(self, *nodes):
        self.show(*nodes)

    def show(self, *nodes):
        self.invoked = []
        self.screen = graph(*nodes)

    def snapshot(self):
        return self.screen

    def wait_settled(self, *_):
        return True

    def invoke(self, node):
        self.invoked.append(node.id)
        self.screen = graph(*self.screen, control("done", "heading", "Done"))

    def set_value(self, node, text):
        nodes = dict(self.screen.nodes)
        nodes[node.id] = replace(node, value=text)
        self.screen = UIGraph(nodes)


def test_model_dialog_button_requires_one_confirmation_and_does_not_learn():
    class Policy:
        def plan(self, request, graph):
            return "invoke @accept", 1.0

    desk = Desk(Node("window", "window", "Form"),
                control("dialog", "dialog", "Confirmation"),
                control("accept", "button", "", "dialog", "invoke"))
    io = ScriptedIO([True])
    kernel = Kernel(desk, io, layers=[ModelLayer(Policy(), named_targets=True)])
    outcome = kernel.command("continue")

    assert outcome.ok and desk.invoked == ["accept"]
    assert len(io.prompts) == 1 and outcome.traces[0].risk == Risk.COMMIT
    assert not outcome.compiled and not kernel.store.skills


def test_policy_holes_with_the_same_value_do_not_compile_a_skill():
    class Policy:
        def plan(self, request, graph):
            return ('set @name = "{second}"\nset @city = "{first}"', 1.0,
                    {"second": "Same", "first": "Same"})

    desk = Desk(Node("window", "window", "Form"),
                control("name", "textbox", "Name", "window", "set_value"),
                control("city", "textbox", "City", "window", "set_value"))
    kernel = Kernel(desk, ScriptedIO(), policy=Policy())
    outcome = kernel.command("register name Same and city Same")
    assert outcome.ok and outcome.layer == "L2"
    assert all(trace.verified for trace in outcome.traces)
    assert (desk.screen.get("name").value, desk.screen.get("city").value) == ("Same", "Same")
    assert not outcome.compiled and not kernel.store.skills


def test_clearing_two_fields_does_not_compile_a_skill():
    window = Node("window", "window", "Form")
    name = control("name", "textbox", "Name", "window", "set_value")
    city = control("city", "textbox", "City", "window", "set_value")
    desk = Desk(window, replace(name, value="Ana"), replace(city, value="Recife"))
    kernel = Kernel(desk, ScriptedIO())
    command = 'fill Name with "", City with ""'

    outcome = kernel.command(command)
    assert not outcome.ok and outcome.reason == "no_route"
    assert (desk.screen.get("name").value, desk.screen.get("city").value) == ("Ana", "Recife")
    assert not kernel.store.skills

    before = desk.snapshot()
    program = loads_program('set @name = "{v1}"\nset @city = "{v2}"')
    env = {"v1": "", "v2": ""}
    run = kernel.interpreter.run(program, env)
    assert run.ok and all(trace.verified for trace in run.traces)
    assert (desk.screen.get("name").value, desk.screen.get("city").value) == ("", "")
    assert compile_skill(command, program, env, before, observations=run.observations) is None


def test_scoped_list_selection_does_not_replay_in_another_list():
    window = Node("window", "window", "Demo")
    favorites = control("favorites", "list", "Favorites")
    categories = control("categories", "list", "Categories")
    blue = control("blue", "listitem", "Blue", "favorites", "invoke")
    desk = Desk(window, favorites, categories, blue)
    kernel = Kernel(desk, ScriptedIO())
    command = "select Blue in Favorites"
    learned = kernel.command(command)
    assert learned.compiled and desk.invoked == ["blue"]

    desk.show(window, favorites, categories, replace(blue, parent="categories"))
    replay = kernel.command(command)
    assert not replay.ok and desk.invoked == []
    assert kernel.store.skills[learned.skill].steps[0].selector.within == Selector(role="list", name="Favorites")


@pytest.mark.parametrize(("command", "named_button"), [("next", False), ("next", True), ("scroll down", False)])
def test_relative_navigation_skill_can_reach_a_different_destination(command, named_button):
    class NavigationDesk(Desk):
        destination = "email"

        def move(self):
            self.screen = graph(*(replace(n, states=frozenset({"focused"}) if n.id == self.destination else frozenset())
                                  for n in self.screen))

        def press(self, keys):
            assert keys == "tab"
            self.move()

        def invoke(self, node):
            assert node.id == "next"
            self.move()

        def scroll(self, *_):
            self.move()

    nodes = [Node("window", "window", "Demo"),
             replace(control("name", "textbox", "Name"), states=frozenset({"focused"})),
             control("email", "textbox", "Email"), control("phone", "textbox", "Phone")]
    if named_button:
        nodes.append(control("next", "button", "Next", "window", "invoke"))
    desk = NavigationDesk(*nodes)
    kernel = Kernel(desk, ScriptedIO())
    learned = kernel.command(command)
    assert learned.compiled and desk.screen.focused.id == "email"

    desk.show(*nodes)
    desk.destination = "phone"
    replay = kernel.command(command)
    assert replay.ok and replay.layer == "L0" and desk.screen.focused.id == "phone"
    assert not kernel.store.skills[learned.skill].steps[0].expect


def test_compile_scope_delta_and_variant_round_trip(tmp_path):
    window = Node("window", "window", "App")
    heading = control("heading", "heading", "Screen A")
    button = control("help", "button", "Informação", "window", "invoke")
    desk = Desk(window, heading, button)
    kernel = Kernel(desk, ScriptedIO(), store=SkillStore(tmp_path))
    first = kernel.command("clique em Informação")
    assert first.ok and first.compiled
    skill = kernel.store.skills[first.skill]
    assert skill.scope == Selector(role="heading", name="Screen A", within=Selector(role="window", name="App"))
    assert skill.steps[0].expect == (Cond("exists", Selector(role="heading", name="Done")),)
    assert loads(dumps(skill)) == [skill]
    desk.show(window, replace(heading, name="Screen B"), button)
    assert kernel.store.match("clique em Informação", desk.screen) is None
    desk.show(window, heading, button)
    assert kernel.command("por favor, clique em Informacao").layer == "L0"
    desk.show(window, heading, button)
    second = kernel.command("click Informação")
    assert second.ok and second.compiled and second.skill == first.skill
    store = SkillStore(tmp_path)
    assert len(store.skills) == 1 and len(store.skills[skill.name].triggers) == 2
    assert store.match("click Informação", graph(window, heading, button))[0] == store.skills[skill.name]
    assert loads(dumps(store.skills[skill.name])) == [store.skills[skill.name]]


def test_skill_replay_preserves_raw_slots():
    window = Node("window", "window", "Cadastro")
    field = control("name", "textbox", "Nome", "window", "set_value")
    desk = Desk(window, field)
    kernel = Kernel(desk, ScriptedIO())
    assert kernel.command('escreva  "José"  em Nome').compiled
    phrase = "Zoë  Mu\u0308ller — 東京 😀 {literal}"
    outcome = kernel.command(f'please escreva "{phrase}" em Nome')
    assert outcome.ok and outcome.layer == "L0" and desk.screen.get("name").value == phrase
    with_clause = f"{phrase}; selecione Azul!"
    outcome = kernel.command(f'please escreva "{with_clause}" em Nome')
    assert outcome.ok and outcome.layer == "L0" and desk.screen.get("name").value == with_clause
    for skill in kernel.store.skills.values():
        assert loads(dumps(skill)) == [skill]


def test_saved_close_shortcut_replays_only_after_confirmation(tmp_path):
    class ClosingDesk(Desk):
        def press(self, keys):
            assert keys == "Control+W"
            self.show(Node("window", "window", "Remaining tab"))

    skill = Skill("close_tab", triggers=("close this tab",), steps=(Step("key", text="Control+W"),))
    (tmp_path / "close_tab.fly").write_text(dumps(skill), encoding="utf-8")
    desk = ClosingDesk(Node("window", "window", "Tab to close"))
    io = ScriptedIO([False, False, False, True])
    kernel = Kernel(desk, io, store=SkillStore(tmp_path))
    assert kernel.store.skills["close_tab"].steps[-1] == skill.steps[0]

    for _ in range(3):
        declined = kernel.command("close this tab", continuous=True)
        assert not declined.ok and declined.layer == "L0" and declined.reason == "declined"
        assert desk.snapshot().get("window").name == "Tab to close"
    accepted = kernel.command("close this tab", continuous=True)
    assert accepted.ok and accepted.layer == "L0"
    assert desk.snapshot().get("window").name == "Remaining tab"
    assert len(io.prompts) == 4 and all("Control+W" in prompt for prompt in io.prompts)
    assert kernel.store.stats["close_tab"]["runs"] == 1


def test_literal_slot_punctuation_and_following_b4_commands():
    window = Node("window", "window", "Demo")
    store = SkillStore()
    store.add(Skill("write", params=("text",), triggers=("digite {text}",),
                    scope=Selector(role="window", name="Demo"), steps=(Step("type", text="{text}"),)))
    assert store.match("digite Olá!", graph(window))[1] == {"text": "Olá!"}
    assert store.match("digite Olá e selecione Azul", graph(window)) is None


def test_courtesy_fallback_preserves_captured_suffix():
    screen = corpus_graph(False)
    store = SkillStore()
    store.add(Skill("fill", params=("text",), triggers=("fill Name with {text}",),
                    steps=(Step("set", Selector(role="textbox", name="Name"), text="{text}"),)))
    store.add(Skill("save", triggers=("click Save",), steps=(Step("invoke", Selector(role="button", name="Save")),)))
    assert store.match("please fill Name with Yes please", screen)[1] == {"text": "Yes please"}
    assert store.match("please click Save please", screen)[0].name == "save"


def test_overlapping_scopes_do_not_replay_first_match():
    a, b = Node("a", "dialog", "Billing"), Node("b", "dialog", "Support")
    store = SkillStore()
    template = Skill("ok", triggers=("continue",), scope=Selector(role="dialog", name="Billing"),
                     steps=(Step("key", text="tab"),))
    store.add(template)
    store.add(replace(template, scope=Selector(role="dialog", name="Support"), steps=(Step("key", text="esc"),)))
    assert len(store.skills) == 2
    assert store.match("continue", graph(a))[0] == template
    assert store.match("continue", graph(a, b)) is None


@pytest.mark.parametrize("change", ["rename", "move", "role"])
def test_skill_repair(change):
    window = Node("window", "window", "Screen A")
    old = control("target", "button", "Continue", "left", "invoke")
    left = control("left", "group", "Original")
    right = control("right", "group", "New")
    distractor = control("duplicate", "button", "Continue", "right", "invoke")
    initial = (window, left, right, old, distractor) if change == "move" else (window, left, right, old)

    class Policy:
        def plan(self, request, screen):
            return 'invoke button "Continue" in group "Original" -- click Continue', 1.0

    desk = Desk(*initial)
    kernel = Kernel(desk, ScriptedIO(), policy=Policy() if change == "move" else None)
    first = kernel.command("click Continue")
    assert first.ok and first.compiled
    edited = {
        "rename": replace(old, name="Continue now"),
        "move": replace(old, parent="right"),
        "role": replace(old, role="link"),
    }[change]
    desk.show(window, left, right, edited)
    repaired = kernel.command("click Continue")
    assert repaired.ok and repaired.repaired and repaired.layer == "L0+L1"
    assert desk.invoked == [edited.id]
    skill = kernel.store.skills[first.skill]
    assert skill.version == 2 and loads(dumps(skill)) == [skill]
    desk.show(window, left, right, edited)
    replay = kernel.command("click Continue")
    assert replay.ok and replay.layer == "L0" and not replay.repaired
    assert desk.invoked == [edited.id]


def test_hands_free_skill_repairs_a_renamed_field_after_writing_first_field():
    window = Node("window", "window", "Form")
    name = control("name", "textbox", "Nome", "window", "set_value")
    email = control("email", "textbox", "E-mail", "window", "set_value")
    desk = Desk(window, name, email)
    io = ScriptedIO()
    kernel = Kernel(desk, io)
    assert kernel.command('preencha Nome com "Ana" e E-mail com "ana@example.com"').compiled

    desk.show(window, name, replace(email, name="Seu e-mail"))
    outcome = kernel.command('preencha Nome com "Bia" e E-mail com "bia@example.com"', continuous=True)
    assert outcome.ok and outcome.repaired and outcome.layer == "L0+L1"
    assert desk.snapshot().get("name").value == "Bia"
    assert desk.snapshot().get("email").value == "bia@example.com"
    assert not io.prompts


def test_skill_repair_does_not_store_an_ambiguous_binding():
    window = Node("window", "window", "Form")
    name = control("name", "textbox", "Nome", "window", "set_value")
    email = control("email", "textbox", "E-mail", "window", "set_value")
    desk = Desk(window, name, email)
    kernel = Kernel(desk, ScriptedIO())
    learned = kernel.command('preencha Nome com "Ana" e E-mail com "ana@example.com"')
    assert learned.compiled
    skill = kernel.store.skills[learned.skill]

    desk.show(window, name, replace(email, name="Seu e-mail"))
    outcome = kernel.command('preencha Nome com "Bia" e E-mail com "Bia"', continuous=True)
    assert outcome.ok and outcome.layer == "L0+L1"
    assert desk.snapshot().get("name").value == desk.snapshot().get("email").value == "Bia"
    assert not outcome.repaired and not outcome.compiled
    assert kernel.store.skills[learned.skill] == skill


def test_unnamed_dialog_button_uses_resolved_ancestry():
    window = Node("window", "window", "Screen A")
    dialog = control("dialog", "dialog", "Settings")
    group = control("group", "group", "", "dialog")
    inside = control("inside", "button", "", "group", "invoke")
    outside = control("outside", "button", "", "window", "invoke")
    desk = Desk(window, dialog, group, inside, outside)
    io = ScriptedIO([False])
    interpreter = Interpreter(desk, io)
    declined = interpreter.run(loads_program("invoke @inside"))
    assert not declined.ok and declined.reason == "declined" and declined.traces[0].risk == Risk.COMMIT
    assert desk.invoked == [] and len(io.prompts) == 1
    accepted = interpreter.run(loads_program("invoke @outside"))
    assert accepted.ok and accepted.traces[0].risk == Risk.EDIT and desk.invoked == ["outside"]
    assert len(io.prompts) == 1
    for label in ("Revogar acesso", "Sobrescrever", "Compartilhar", "Wipe disk", "Deploy", "Block user"):
        assert classify("invoke", label, "button") == Risk.COMMIT


@pytest.mark.parametrize("label", [
    "Banco", "Banana", "Reports", "Order by name", "Blocks", "Shared files",
    "Restaurar janela", "Reset zoom", "Cancelar", "Cancel", "Página", "Próxima página",
])
def test_non_commit_labels_respect_roles(label):
    assert classify("invoke", label, "button") == Risk.EDIT
    assert classify("invoke", label, "tab") == Risk.NAVIGATE


@pytest.mark.parametrize("label", [
    "Enviar", "Salvar", "Excluir", "Pagar", "Pagamento", "Submit", "Delete", "Banir",
    "Banish", "Share file", "Report abuse", "Place order", "Reset password", "Restore backup",
])
def test_commit_labels_override_navigation_roles(label):
    assert classify("invoke", label, "button") == Risk.COMMIT
    assert classify("invoke", label, "link") == Risk.COMMIT


@pytest.mark.parametrize("command", ["press Space", "press Enter"])
def test_keyboard_activation_of_submit_requires_confirmation(command):
    class KeyboardDesk(Desk):
        def press(self, keys):
            assert keys in {"space", "enter"}
            self.invoke(self.screen.focused)

    button = replace(control("send", "button", "Submit", "window", "invoke"),
                     states=frozenset({"focused"}))
    desk = KeyboardDesk(Node("window", "window", "Demo"), button)
    proposal = RuleLayer().propose(Request(command), desk.screen)
    io = ScriptedIO([False])
    run = Interpreter(desk, io).run(proposal.program)

    assert run.reason == "declined" and run.traces[0].risk == Risk.COMMIT
    assert not desk.invoked and len(io.prompts) == 1


def test_ranking_trains_from_verified_synthetic_and_opt_in_journal(tmp_path, monkeypatch):
    full, _ = serialize([SyntheticNode("a", "button", "Save", (1, 2, 3, 4)),
                         SyntheticNode("b", "button", "ave pro", (2, 3, 4, 5))])
    row = {"kind": "direct", "verified": True, "instruction": 'Click "Save project".',
           "tree": full, "verifier": {"bbox": [1, 2, 3, 4]}}
    pairs = list(synthetic_pairs([row, {**row, "verified": False}]))
    assert len(pairs) == 1
    default = {"mode": "command", "ok": True, "layer": "L1"}
    private = [{**default, "steps": [{"target": f"button {name!r}", "verified": True}]}
               for name in ("Save", "ave pro")]
    assert not list(journal_pairs(private))
    local = list(journal_pairs([{**r, "utterance": f"click {label}"} for r, label in
                               zip(private, ["Save project", "ave pro"])]))
    assert len(local) == 2
    learned = ElementRanker(train(pairs + local))
    screen = graph(control("a", "button", "Save", "window", "invoke"),
                   control("b", "button", "ave pro", "window", "invoke"))
    proposal = Router([RuleLayer(ranker=learned)]).route(Request("click Save project"), screen).proposal
    assert proposal and proposal.program.steps[0].selector.name == "Save"
    weights_path = tmp_path / "weights.json"
    weights_path.write_text(json.dumps(WEIGHTS), encoding="utf-8")
    monkeypatch.setenv("FLYBOARD_RANKER", str(weights_path))
    assert RuleLayer().ranker.weights is None
    assert ElementRanker.from_file(weights_path).weights == WEIGHTS


def test_router_loads_layer_thresholds_from_verified_journal(tmp_path, monkeypatch):
    def sample(confidence, success, reason="", layer="L1"):
        return {"mode": "command", "ok": success, "layer": layer if success else "", "reason": reason,
                "attempts": [{"accepted": True, "layer": layer, "confidence": confidence}],
                "steps": [{"ok": success, "verified": success, "method": "input", "risk": int(Risk.EDIT)}]}

    rows = [sample(0.92, True)] * 24 + [sample(0.78, False, "postcondition")] * 12
    rows += [sample(0.99, False, "declined")] * 24 + [sample(0.99, False, "cancelled")] * 24
    rows += [{**sample(0.95, True), "steps": [{"ok": True, "verified": False, "method": "pixel"}]}] * 24
    path = tmp_path / "journal.jsonl"
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    monkeypatch.setenv("FLYBOARD_CALIBRATION_JOURNAL", str(path))
    assert Router([RuleLayer()]).thresholds == THRESHOLDS
    router = Router([RuleLayer()], thresholds=journal_thresholds(path, THRESHOLDS, RISK_SHIFT))
    assert router.thresholds == {"L0": 0.9, "L1": 0.92, "L2": 0.6, "L2v": 0.5}
    assert router.threshold("L1", loads_program('key "Enter"')) == 1.0


@pytest.mark.skipif(not os.environ.get("FLYBOARD_BENCH_B4"), reason="opt-in CPU benchmark")
def test_benchmark_l0_l1_500_skills():
    store = SkillStore()
    for index in range(500):
        store.add(Skill(f"saved_{index}", triggers=(f"click saved action {index}",),
                        scope=Selector(role="window", name="Demo"),
                        steps=(Step("key", text="tab", within_ms=index + 1),)))
    screen = corpus_graph(False)
    router = Router([SkillLayer(store), RuleLayer()])
    assert len(store.skills) == 500
    print(f"500 skills, common first word, {platform.platform()}, Python {platform.python_version()}")
    for label, request, layer in (("L0 hit", Request("click saved action 499"), "L0"),
                                   ("L0 miss + L1 hit", Request("click Save"), "L1")):
        for _ in range(100):
            assert router.route(request, screen).proposal.layer == layer
        samples = []
        for _ in range(2000):
            start = time.perf_counter_ns()
            decision = router.route(request, screen)
            samples.append((time.perf_counter_ns() - start) / 1_000_000)
            assert decision.proposal.layer == layer
        print(f"{label}: p50 {statistics.median(samples):.4f} ms (2000 iterations)")
        assert statistics.median(samples) <= 1
