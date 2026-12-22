"""Pure-Python units: graph, DSL, checker, safety, router, compiler. No browser."""
import pytest

from flyboard.core.graph import Node, Rect, UIGraph, diff, norm
from flyboard.core.safety import Cancelled, CancelToken, Risk, classify
from flyboard.dsl import (
    FlySyntaxError,
    Program,
    Selector,
    Step,
    dumps,
    errors,
    loads,
    loads_program,
)
from flyboard.router import Proposal, Request, Router, RuleLayer
from flyboard.skills import SkillStore, compile_skill, generalise, trigger_regex
from flyboard.speech import format_dictation
from flyboard.verifier import resolve

EMAIL = '''skill enviar_email(para, corpo):
  say "enviar email para {para} dizendo {corpo}"
  invoke button "Novo email" => exists textbox "Para"
  set textbox "Para" = "{para}" => value textbox "Para" == "{para}"
  set textbox "Mensagem" = "{corpo}"
  confirm "Enviar email para {para}?"
  invoke button "Enviar" => gone dialog "Novo email" within 3000ms
'''


def graph(*nodes: Node) -> UIGraph:
    return UIGraph({n.id: n for n in nodes}, (800, 600))


def box(id, role, name, actions=("invoke",), **kw):
    return Node(id, role, name, Rect(0, 0, 10, 10), actions=frozenset(actions), **kw)


FORM = graph(
    box("1", "textbox", "Nome", ("set_value", "focus"), states=frozenset({"editable"})),
    box("2", "textbox", "E-mail", ("set_value", "focus"), states=frozenset({"editable"})),
    box("3", "button", "Próximo"),
    box("4", "button", "Enviar"),
    box("5", "checkbox", "Aceito os termos", ("invoke", "toggle")),
)


def test_norm_keeps_accents():
    assert norm("  Pr\u00f3ximo  PASSO ") == norm("pro\u0301ximo passo")
    assert norm("avó") != norm("avo")


def test_diff_reports_added_removed_changed():
    a = graph(box("1", "button", "A"), box("2", "textbox", "B", value="x"))
    b = graph(box("2", "textbox", "B", value="y"), box("3", "button", "C"))
    delta = diff(a, b)
    assert [n.id for n in delta.added] == ["3"]
    assert list(delta.removed) == ["1"] or [n.id for n in delta.removed] == ["1"]
    assert len(delta.changed) == 1


def test_dsl_round_trip():
    (skill,) = loads(EMAIL)
    assert skill.params == ("para", "corpo") and len(skill.steps) == 5
    assert skill.steps[-1].within_ms == 3000
    assert loads(dumps(skill)) == [skill]
    assert not errors(skill)


@pytest.mark.parametrize("text", ['invoke knob "A"', 'set textbox "A"', 'jump button "A"', 'invoke button "A" =>'])
def test_dsl_rejects_bad_programs(text):
    with pytest.raises(FlySyntaxError):
        loads_program(text)


def test_checker_blocks_unconfirmed_commit_and_refs():
    unsafe = EMAIL.replace('  confirm "Enviar email para {para}?"\n', "")
    assert any(i.code == "E003" for i in errors(loads(unsafe)[0]))
    ref = EMAIL.replace('set textbox "Mensagem"', "set @n12")
    assert any(i.code == "E002" for i in errors(loads(ref)[0]))
    unknown = EMAIL.replace('"{corpo}"', '"{outro}"')
    assert any(i.code == "E001" for i in errors(loads(unknown)[0]))


def test_risk_classes():
    assert classify("invoke", "Próximo", "button") == Risk.EDIT  # unknown button: never less than EDIT
    assert classify("invoke", "Ajuda", "link") == Risk.NAVIGATE
    assert classify("invoke", "Enviar", "button") == Risk.COMMIT
    assert classify("invoke", "Excluir conta", "button") == Risk.COMMIT
    assert classify("set", "Nome", "textbox") == Risk.EDIT
    assert classify("teleport", "x", "") == Risk.COMMIT


def test_cancel_token():
    token = CancelToken()
    token.check()
    token.cancel()
    with pytest.raises(Cancelled):
        token.check()


def test_rule_layer_fills_form_with_exact_values():
    proposal = RuleLayer().propose(
        Request('preencha Nome com João Ávila, E-mail com joao@exemplo.com.br e clique em Próximo'), FORM)
    assert [s.op for s in proposal.program.steps] == ["set", "set", "invoke"]
    assert proposal.env == {"v1": "João Ávila", "v2": "joao@exemplo.com.br"}
    assert proposal.confidence == 1.0
    assert proposal.program.steps[0].selector == Selector(role="textbox", name="Nome")


def test_rule_layer_quotes_protect_values_and_unknown_targets_abstain():
    layer = RuleLayer()
    proposal = layer.propose(Request('digite "sim, e depois não" em Nome'), FORM)
    assert proposal.env == {"v1": "sim, e depois não"} and len(proposal.program.steps) == 1
    assert layer.propose(Request("clique em Cancelar assinatura"), FORM) is None
    assert layer.propose(Request("qual a previsão do tempo?"), FORM) is None


def test_notepad_focus_prefers_editor_over_stale_winui_containers():
    nodes = (
        Node("window", "window", "Notepad"),
        Node("pane", "group", parent="window", states=frozenset({"focused"})),
        Node("editor", "textbox", "Editor de texto", parent="pane",
             states=frozenset({"editable", "focused", "multiline"})),
        Node("other", "group", parent="window", states=frozenset({"focused"})),
        Node("disabled", "group", parent="window", states=frozenset({"disabled", "focused"})),
    )
    graph = {node.id: node for node in nodes}
    assert UIGraph(graph).focused == nodes[2]
    assert UIGraph(graph, focus_id="editor").focused == nodes[2]
    assert UIGraph(graph, focus_id="other").focused == nodes[3]


def test_router_threshold_rises_with_risk():
    class Fixed:
        name = "L1"

        def __init__(self, program):
            self.program = program

        def propose(self, request, graph):
            return Proposal(self.program, 0.8)

    go = loads_program('invoke button "Próximo"')
    send = loads_program('confirm "Enviar?"\ninvoke button "Enviar"')
    assert Router([Fixed(go)]).route(Request("x"), FORM).proposal is not None
    decision = Router([Fixed(send)]).route(Request("x"), FORM)
    assert decision.proposal is None and decision.attempts[0].confidence == 0.8


def test_generalise_and_trigger():
    trigger, mapping, bindings = generalise("digite Ana em Nome", {"v1": "Ana"})
    assert trigger == "digite {p1} em Nome" and mapping == {"v1": "{p1}"} and bindings == {"p1": "Ana"}
    assert trigger_regex(trigger).fullmatch("Digite  José da Silva em nome")["p1"] == "José da Silva"


def test_compile_adds_confirm_and_store_round_trips(tmp_path):
    text = "preencha Nome com Ana e clique em Enviar"
    proposal = RuleLayer().propose(Request(text), FORM)
    assert compile_skill(text, proposal.program, proposal.env, FORM) is None  # commit without consent
    skill, bindings = compile_skill(text, proposal.program, proposal.env, FORM, {1: "Confirmar: acionar “Enviar”?"})
    assert bindings == {"p1": "Ana"} and [s.op for s in skill.steps] == ["set", "confirm", "invoke"]
    store = SkillStore(tmp_path)
    store.add(skill)
    again = SkillStore(tmp_path)
    found, env = again.match("preencha Nome com Zoë e clique em Enviar", FORM)
    assert found == skill and env == {"p1": "Zoë"}
    for _ in range(3):
        again.record(found, ok=False)
    assert again.match(text, FORM) is None  # quarantined


def test_compile_replaces_refs_by_semantic_selectors():
    program = Program((Step("invoke", Selector(kind="ref", ref="3")),))
    skill, _ = compile_skill("avançar", program, {}, FORM)
    assert skill.steps[0].selector == Selector(role="button", name="Próximo")


def test_dictation_format_is_literal():
    assert format_dictation(" Ol\u0061\u0301, {mundo}! 😀 ") == "Olá, {mundo}! 😀"


def test_fill_value_keeps_its_own_conjunction_and_punctuation():
    layer = RuleLayer()
    assert layer.propose(Request("preencha Nome com Ana e Bia"), FORM).env == {"v1": "Ana e Bia"}
    assert layer.propose(Request("preencha Nome com Silva,  José"), FORM).env == {"v1": "Silva,  José"}
    assert layer.propose(Request("digite Olá!"), FORM).env == {"v1": "Olá!"}
    assert layer.propose(Request("clique em Próximo."), FORM).confidence == 1.0


def test_repeated_value_is_not_generalised():
    proposal = RuleLayer().propose(Request("preencha Nome com Nome"), FORM)
    assert proposal.env == {"v1": "Nome"}
    assert compile_skill("preencha Nome com Nome", proposal.program, proposal.env, FORM) is None
    twice = RuleLayer().propose(Request("preencha Nome com Ana e E-mail com Ana"), FORM)
    assert compile_skill("preencha Nome com Ana e E-mail com Ana", twice.program, twice.env, FORM) is None


def test_skill_slot_does_not_swallow_clauses_or_collapse_spaces():
    store = SkillStore()
    text = "digite olá"
    proposal = RuleLayer().propose(Request(text), FORM)
    skill, _ = compile_skill(text, proposal.program, proposal.env, FORM)
    store.add(skill)
    assert store.match("digite a  b", FORM)[1] == {"p1": "a  b"}
    assert store.match("digite olá e clique em Enviar", FORM) is None
    assert store.match("digite Olá, Ana e Bia; tudo bem", FORM)[1] == {"p1": "Olá, Ana e Bia; tudo bem"}


def test_line_separator_inside_string_round_trips():
    (skill,) = loads(EMAIL)
    odd = loads(dumps(skill).replace("Enviar email para {para}?", "a\u2028b\u0085c"))
    assert odd[0].steps[3].text == "a\u2028b\u0085c"


def test_scope_with_parameter_is_rejected():
    scoped = EMAIL.replace('  say "enviar email para {para} dizendo {corpo}"\n',
                           '  say "enviar email para {para} dizendo {corpo}"\n  in window "{para}"\n')
    assert any(i.code == "E008" for i in errors(loads(scoped)[0]))


def test_label_ending_in_punctuation_wins_over_its_prefix():
    both = graph(*FORM, box("9", "button", "Próximo!"))
    program = RuleLayer().propose(Request("clique em Próximo! e clique em Próximo!"), both).program
    assert [resolve(step.selector, both, {})[0].id for step in program.steps] == ["9", "9"]


def test_fill_skill_does_not_swallow_a_second_assignment():
    store = SkillStore()
    text = "preencha Nome com Ana"
    proposal = RuleLayer().propose(Request(text), FORM)
    store.add(compile_skill(text, proposal.program, proposal.env, FORM)[0])
    assert store.match("preencha Nome com Bia, E-mail com b@x.org", FORM) is None
    assert store.match("preencha Nome com Bia e E-mail com b@x.org", FORM) is None
    assert store.match("preencha Nome com Silva, Bia e Caio", FORM)[1] == {"p1": "Silva, Bia e Caio"}


def test_equal_values_bind_in_request_order_past_nine():
    env = {f"v{n}": "x" if n in (2, 10) else f"u{n}" for n in range(1, 11)}
    utterance = " ".join(f"f{n} {env[f'v{n}']}" for n in range(1, 11))
    _, mapping, _ = generalise(utterance, env)
    assert mapping["v2"] == "{p2}" and mapping["v10"] == "{p10}"


def test_uppercase_conjunction_inside_a_label_is_not_a_separator():
    screen = graph(box("name", "textbox", "Name", ("set_value",)),
                   box("city", "textbox", "City AND State", ("set_value",)))
    proposal = RuleLayer().propose(Request("fill Name with Ana, City AND State with SP"), screen)
    assert [(step.selector.name, proposal.env[step.text[1:-1]]) for step in proposal.program.steps] == [
        ("Name", "Ana"), ("City AND State", "SP")]


def test_label_match_starts_at_a_word_boundary():
    from flyboard.router.rules import similarity
    assert similarity("Sobrenome", "Nome") < 0.6 and similarity("E-mail", "Seu e-mail") == 0.8
    assert similarity("ZIP", "ZipCode") == similarity("ZIP", "ZIP+4") == 0.8  # a tie stays ambiguous
