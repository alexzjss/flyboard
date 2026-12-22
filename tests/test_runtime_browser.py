"""End-to-end on the browser fake desktop: the four demo scenarios, with scripted model doubles."""
from pathlib import Path

import pytest

from flyboard.bench import RecordedGrounder
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import Envelope, Risk
from flyboard.dsl import Program, Selector, Step, loads, loads_program
from flyboard.executor import Interpreter, StepTrace
from flyboard.router.base import Request
from flyboard.router.model import ModelLayer, VisualLayer, uncovered
from flyboard.router.rules import RuleLayer
from flyboard.kernel import Kernel
from flyboard.platform.browser import BrowserPlatform
from flyboard.skills import SkillStore
from flyboard.speech import COMPOSE, DICTATION, Utterance

PAGE = (Path(__file__).parent / "pages" / "form.html").resolve().as_uri()
TRICKY = "Coração, AÇÃO & “aspas” — naïve façade; 東京 😀\tTab {chaves} C:\\dir\nsegunda linha"
FILL = "preencha Nome com {}, E-mail com {} e clique em Próximo"


@pytest.fixture(scope="module")
def desktop():
    platform = BrowserPlatform.launch(url=PAGE)
    yield platform
    platform.close()


@pytest.fixture
def page(desktop):
    desktop.open(PAGE)
    return desktop


def value(platform, name):
    return next(n.value for n in platform.snapshot() if n.name == name and n.role == "textbox")


def status(platform):
    return next((n.name or n.value or "" for n in platform.snapshot() if n.role == "status"), "")


def test_dictation_inserts_exact_unicode_without_any_model(page):
    kernel = Kernel(page, ScriptedIO())
    assert kernel.dictate("x").reason == "no_field"  # nothing focused: never type into the void
    Interpreter(page, ScriptedIO()).run(loads_program('focus textbox "Nome"\ninvoke button "Próximo"\nfocus textbox "Mensagem"'))
    outcome = kernel.handle(Utterance(TRICKY, DICTATION))
    assert outcome.ok and outcome.layer == "direct" and not outcome.attempts
    assert value(page, "Mensagem") == TRICKY
    assert outcome.traces[0].verified


def test_composition_needs_approval_of_the_draft(page):
    class Writer:
        def write(self, request, context):
            return "Olá, Sr. José! Segue a proposta."

    Interpreter(page, ScriptedIO()).run(loads_program('focus textbox "Nome"'))
    io = ScriptedIO([False, True])
    kernel = Kernel(page, io, writer=Writer())
    assert kernel.handle(Utterance("escreva uma saudação", COMPOSE)).reason == "declined"
    assert value(page, "Nome") in ("", None)
    assert kernel.handle(Utterance("escreva uma saudação", COMPOSE)).ok
    assert value(page, "Nome") == "Olá, Sr. José! Segue a proposta."
    assert "Segue a proposta" in io.prompts[0]


def test_multi_step_form_with_confirmation_then_skill_replay(page, tmp_path):
    io = ScriptedIO([True, True, False])
    kernel = Kernel(page, io, store=SkillStore(tmp_path))

    first = kernel.command(FILL.format("João Ávila", "joao@exemplo.com.br"))
    assert first.ok and first.layer == "L1" and first.compiled
    assert all(t.method == "semantic" for t in first.traces)

    send = kernel.command("marque Aceito os termos e clique em Enviar")
    assert send.ok and send.compiled and len(io.prompts) == 1 and "Enviar" in io.prompts[0]
    assert status(page) == "Enviado: João Ávila <joao@exemplo.com.br>"

    page.open(PAGE)
    second = kernel.command(FILL.format("Zoë Müller", "zoe@exemplo.de"))
    assert second.ok and second.layer == "L0" and second.skill == first.skill and not second.compiled
    replay = kernel.command("marque Aceito os termos e clique em Enviar")
    assert replay.ok and replay.layer == "L0" and len(io.prompts) == 2  # the skill carries the confirm
    assert status(page) == "Enviado: Zoë Müller <zoe@exemplo.de>"
    assert second.route_ms < 50

    page.open(PAGE)
    kernel.command(FILL.format("A", "a@b.c"))
    declined = kernel.command("marque Aceito os termos e clique em Enviar")
    assert not declined.ok and declined.reason == "declined" and status(page) == ""

    reloaded = SkillStore(tmp_path)
    assert set(reloaded.skills) == set(kernel.store.skills) and len(reloaded.skills) == 2


def test_skill_repairs_itself_when_the_ui_changes(page, tmp_path):
    kernel = Kernel(page, ScriptedIO(), store=SkillStore(tmp_path))
    first = kernel.command(FILL.format("Ana", "ana@exemplo.com"))
    assert first.compiled
    page.open(PAGE + "?v=2")  # the "E-mail" field is now labelled "Seu e-mail"
    healed = kernel.command(FILL.format("Bia", "bia@exemplo.com"))
    assert healed.ok and healed.repaired and healed.layer == "L0+L1"
    assert kernel.store.skills[first.skill].version == 2
    page.open(PAGE + "?v=2")
    again = kernel.command(FILL.format("Caio", "caio@exemplo.com"))
    assert again.ok and again.layer == "L0" and not again.repaired


def test_a_repair_that_acted_and_then_failed_is_not_followed_by_a_retry_from_scratch(page, tmp_path):
    one = 'preencha E-mail com "{}"'
    kernel = Kernel(page, ScriptedIO(), store=SkillStore(tmp_path))
    assert kernel.command(one.format("ana@exemplo.com")).compiled
    page.open(PAGE + "?v=2")

    def acted_then_failed(proposal, run, outcome):
        outcome.traces.append(StepTrace(9, "invoke @x", ok=True, risk=Risk.EDIT, method="semantic"))
        return False

    kernel._repair = acted_then_failed
    out = kernel.command(one.format("bia@exemplo.com"))
    assert not out.ok and out.layer == "L0" and value(page, "Seu e-mail") == ""


def test_a_field_whose_name_only_contains_the_asked_one_is_not_written(page, tmp_path):
    kernel = Kernel(page, ScriptedIO(), store=SkillStore(tmp_path))
    out = kernel.command('preencha Sobrenome com "Silva"')
    assert not out.ok and value(page, "Nome") == ""


def test_visual_only_control_goes_through_the_grounder(page):
    class Grounder:
        calls = 0

        def ground(self, description, png, size):
            assert png[:4] == b"\x89PNG" and "gravar" in description
            Grounder.calls += 1
            canvas = next(n for n in page.snapshot() if n.role == "canvas")
            return canvas.bbox.left + 30, canvas.bbox.top + 30, 0.9

    assert Kernel(page, ScriptedIO()).command("clique em gravar").reason == "no_route"
    class Policy:
        def plan(self, request, graph):
            assert Grounder.calls == 0
            return None

    io = ScriptedIO([True])
    kernel = Kernel(page, io, policy=Policy(), grounder=Grounder())
    outcome = kernel.command("clique em gravar")
    assert not outcome.ok and outcome.reason == "unverified"
    assert outcome.layer == "L2v" and outcome.traces[-1].method == "pixel"
    assert not outcome.traces[-1].verified
    assert status(page) == "Gravando" and Grounder.calls == 2
    assert [attempt.layer for attempt in outcome.attempts] == ["L0", "L1", "L2", "L2v"]
    assert io.prompts == ["Clicar em gravar aqui?"]
    assert not outcome.skill and not outcome.compiled and not kernel.store.skills
    assert Kernel(page, ScriptedIO()).store.match("clique em outra coisa", page.snapshot()) is None


@pytest.mark.parametrize("hit_textbox", [True, False])
def test_visual_click_without_an_observable_intended_effect_is_unverified(page, hit_textbox):
    page.page.evaluate("""() => {
        const canvas = document.querySelector('#cv');
        canvas.onclick = () => canvas.getContext('2d').clearRect(0, 0, 200, 60);
    }""")
    target = page.page.locator("#nome" if hit_textbox else "#cv").bounding_box()

    class Grounder:
        def ground(self, description, png, size):
            return round(target["x"] + 30), round(target["y"] + 15), 1.0

    before = page.screenshot()
    outcome = Kernel(page, ScriptedIO(), grounder=Grounder()).command("clique em gravar")
    assert page.screenshot() != before
    assert not outcome.ok and outcome.reason == "unverified"
    assert [(trace.method, trace.verified) for trace in outcome.traces] == [("pixel", False)]


def test_visual_click_verifies_a_specific_new_postcondition(page):
    class Grounder:
        def ground(self, description, png, size):
            canvas = next(n for n in page.snapshot() if n.role == "canvas")
            return canvas.bbox.left + 30, canvas.bbox.top + 30, 1.0

    interpreter = Interpreter(page, ScriptedIO(), grounder=Grounder())
    program = loads_program('invoke visual "gravar" => value status == "Gravando"')
    result = interpreter.run(program)
    assert result.ok and result.traces[0].verified
    result = interpreter.run(program)
    assert not result.ok and result.reason == "unverified" and not result.traces[0].verified


def test_visual_approval_expires_if_the_canvas_redraws(page):
    class Grounder(RecordedGrounder):
        def ground(self, description, png, size):
            found = super().ground(description, png, size)
            return (*found[:2], 0.9) if found else None

    class RedrawOnApproval(ScriptedIO):
        def confirm(self, prompt):
            before = page.snapshot().nodes
            page.page.evaluate("""() => {
                const canvas = document.querySelector('#cv'), ctx = canvas.getContext('2d');
                ctx.drawImage(canvas, 0, 0, 60, 60, 100, 0, 60, 60);
                ctx.clearRect(0, 0, 60, 60);
                canvas.onclick = () => window.visualClicks++;
            }""")
            assert page.snapshot().nodes == before
            return super().confirm(prompt)

    page.page.evaluate("window.visualClicks = 0")
    io = RedrawOnApproval([True])
    outcome = Kernel(page, io, grounder=Grounder()).command("clique em gravar")
    assert io.prompts == ["Clicar em gravar aqui?"]
    assert page.page.evaluate("window.visualClicks") == 0
    assert not outcome.ok and outcome.reason == "unavailable"


@pytest.mark.parametrize("new_offset", [None, 20])
def test_visual_approval_expires_if_regrounding_loses_or_moves_target(page, new_offset):
    calls = []
    page.page.evaluate("""() => {
        const ctx = document.querySelector('#cv').getContext('2d');
        ctx.fillStyle = 'black';
        ctx.fillText('Gravar', 160, 30);
    }""")

    class Grounder:
        def ground(self, description, png, size):
            canvas = next(n for n in page.snapshot() if n.role == "canvas")
            calls.append((description, png))
            offset = 0 if len(calls) == 1 else new_offset
            return None if offset is None else (canvas.bbox.left + 30 + offset, canvas.bbox.top + 30, 0.9)

    class RelabelOnApproval(ScriptedIO):
        def confirm(self, prompt):
            page.page.evaluate("""() => {
                const ctx = document.querySelector('#cv').getContext('2d');
                ctx.clearRect(120, 0, 80, 60);
                ctx.fillText('Cancelar', 160, 30);
            }""")
            return super().confirm(prompt)

    outcome = Kernel(page, RelabelOnApproval([True]), grounder=Grounder()).command("clique em gravar")
    assert not outcome.ok and outcome.reason == "unavailable"
    assert status(page) == ""
    assert [description for description, _ in calls] == ["gravar", "gravar"]
    assert calls[0][1] != calls[1][1]


def test_visual_approval_survives_a_redraw_outside_the_target_region(page):
    class Grounder:
        calls = 0

        def ground(self, description, png, size):
            self.calls += 1
            canvas = next(n for n in page.snapshot() if n.role == "canvas")
            return canvas.bbox.left + 30 + (2 if self.calls == 2 else 0), canvas.bbox.top + 30, 0.9

    class RedrawOnApproval(ScriptedIO):
        def confirm(self, prompt):
            before = page.snapshot().nodes
            frame = page.screenshot()
            page.page.evaluate("""() => {
                const ctx = document.querySelector('#cv').getContext('2d');
                ctx.fillStyle = 'blue';
                ctx.fillRect(160, 0, 40, 60);
            }""")
            assert page.snapshot().nodes == before
            assert page.screenshot() != frame
            return super().confirm(prompt)

    io = RedrawOnApproval([True])
    grounder = Grounder()
    outcome = Kernel(page, io, grounder=grounder).command("clique em gravar")
    assert io.prompts == ["Clicar em gravar aqui?"]
    assert grounder.calls == 2
    assert not outcome.ok and outcome.reason == "unverified"
    assert status(page) == "Gravando"


@pytest.mark.parametrize("op", ["type", "set", "toggle", "focus", "scroll"])
def test_executor_rejects_nonclick_visual_steps_before_grounding(page, op):
    class Grounder:
        def ground(self, description, png, size):
            pytest.fail("Non-click visual step reached grounding")

    program = Program((Step(op, Selector(kind="visual", name="gravar")),))
    assert Interpreter(page, ScriptedIO(), grounder=Grounder()).run(program).reason == "unavailable"


@pytest.mark.parametrize("query,confidence,answer,prompts,clicked", [
    ("aperte gravar", 1.0, False, [], True),
    ("clique em gravar", 0.0, False, ["Clicar em gravar aqui?"], False),
    ("clique em enviar", 1.0, False, ["Clicar em enviar aqui?"], False),
])
def test_visual_confirmation_threshold_and_risk(page, query, confidence, answer, prompts, clicked):
    class Grounder:
        def ground(self, description, png, size):
            canvas = next(n for n in page.snapshot() if n.role == "canvas")
            return canvas.bbox.left + 30, canvas.bbox.top + 30, confidence

    io = ScriptedIO([answer])
    kernel = Kernel(page, io, grounder=Grounder(), envelope=Envelope(max_risk=Risk.COMMIT))
    outcome = kernel.command(query)
    assert not outcome.ok and outcome.reason == ("unverified" if clicked else "declined")
    assert io.prompts == prompts
    assert status(page) == ("Gravando" if clicked else "")


@pytest.mark.parametrize("query", [
    'clique em "Próximo"', "preencha gravar com texto", "marque gravar", "digite texto em gravar",
    "clique em gravar e preencha Nome com texto",
])
def test_visual_abstains_for_ax_targets_and_nonclick_requests(page, query):
    class Grounder:
        def ground(self, description, png, size):
            pytest.fail("Request reached visual grounding")

    page.page.locator("#next").evaluate("(node) => node.disabled = true")
    outcome = Kernel(page, ScriptedIO(), grounder=Grounder()).command(query)
    assert not outcome.ok and outcome.layer != "L2v"


@pytest.mark.parametrize("element", [
    "<h2>Gravar áudio</h2>", "<h2>Gravar</h2>", "<p>Gravar</p>", "<button>Gravar vídeo</button>",
    "<ul><li>Gravar</li></ul>", '<img alt="Gravar" width="10" height="10">',
])
def test_visual_fallback_ignores_headings_text_and_nonmatching_control_names(page, element):
    page.page.evaluate("(html) => document.body.insertAdjacentHTML('afterbegin', html)", element)

    class Grounder:
        def ground(self, description, png, size):
            canvas = next(n for n in page.snapshot() if n.role == "canvas")
            return canvas.bbox.left + 30, canvas.bbox.top + 30, 1.0

    layer = VisualLayer()
    assert layer.propose(Request("clique em gravar"), page.snapshot()) is not None
    outcome = Kernel(page, ScriptedIO(), grounder=Grounder(), layers=[layer]).command("clique em gravar")
    assert outcome.reason == "unverified" and status(page) == "Gravando"


@pytest.mark.parametrize("element,role", [
    ('<select aria-label="Gravar" disabled><option>Áudio</option></select>', "combobox"),
    ('<input aria-label="Gravar" readonly>', "textbox"),
    ('<input type="range" aria-label="Gravar">', "slider"),
    ('<div role="switch" aria-label="Gravar" aria-checked="false">Off</div>', "switch"),
    ('<div role="listbox"><div role="option" aria-label="Gravar">Áudio</div></div>', "option"),
])
def test_named_controls_without_click_actions_block_visual_fallback(page, element, role):
    page.page.evaluate("(html) => document.body.insertAdjacentHTML('afterbegin', html)", element)
    graph = page.snapshot()
    control = next(node for node in graph if node.role == role and node.name == "Gravar")
    assert not control.actions & {"invoke", "toggle"}
    assert VisualLayer().propose(Request("clique em gravar"), graph) is None

    class Grounder:
        def ground(self, description, png, size):
            pytest.fail("Named accessible control reached visual grounding")

    program = loads_program('invoke visual "gravar"')
    assert Interpreter(page, ScriptedIO(), grounder=Grounder()).run(program).reason == "not_found"


@pytest.mark.parametrize("role", ["switch", "option"])
def test_rule_click_invokes_a_native_button_with_an_interactive_aria_role(page, role):
    page.page.evaluate("""(role) => {
        const button = document.createElement('button');
        button.setAttribute('role', role);
        button.textContent = 'Áudio';
        button.onclick = () => document.querySelector('#status').textContent = 'Áudio ativo';
        document.body.append(button);
    }""", role)
    node = next(node for node in page.snapshot() if node.role == role)
    assert (node.name, "invoke" in node.actions) == ("Áudio", True)

    outcome = Kernel(page, ScriptedIO(), layers=[RuleLayer()]).command("clique em Áudio")
    assert outcome.ok and outcome.layer == "L1" and outcome.traces[-1].method == "semantic"
    assert status(page) == "Áudio ativo"


def test_rule_click_selects_an_autocomplete_option_on_mousedown(page):
    page.page.evaluate("""() => {
        const option = document.createElement('button');
        option.setAttribute('role', 'option');
        option.textContent = 'Lisboa';
        option.onmousedown = () => {
            document.querySelector('#nome').value = option.textContent;
            option.remove();
        };
        document.body.append(option);
    }""")

    outcome = Kernel(page, ScriptedIO(), layers=[RuleLayer()]).command("clique em Lisboa")
    assert value(page, "Nome") == "Lisboa"
    assert outcome.ok and outcome.layer == "L1"


def test_policy_model_layer_and_prompt_injection_envelope(page):
    class Policy:
        def plan(self, request, graph):
            node = next(n for n in graph if n.name == "Próximo")
            return f"invoke @{node.id}", 0.9

    outcome = Kernel(page, ScriptedIO(), policy=Policy()).command("vai para a próxima etapa")
    assert outcome.ok and outcome.layer == "L2" and outcome.compiled
    # A model that was talked into sending: the gate asks the human, whatever the model claims.
    class Hijacked:
        def plan(self, request, graph):
            return 'invoke button "Enviar"', 1.0

    io = ScriptedIO([False])
    blocked = Kernel(page, io, policy=Hijacked()).command("resuma esta página")
    assert not blocked.ok and blocked.reason == "declined" and status(page) == ""
    locked = Interpreter(page, ScriptedIO([True])).run(
        loads_program('invoke button "Enviar"'), envelope=Envelope(ceiling=Risk.EDIT))
    assert locked.reason == "denied"


def test_skill_confirm_names_the_real_action(page):
    io = ScriptedIO([True, False])
    program = loads_program('invoke button "Próximo"\nconfirm "Ir para a próxima etapa?"\ninvoke button "Enviar"')
    Interpreter(page, io).run(program)
    assert "Enviar" in io.prompts[0]


def test_commit_that_fails_verification_is_not_repeated(page, tmp_path):
    page.page.evaluate("() => { document.getElementById('send').onclick = () => { window.sent = (window.sent || 0) + 1; }; }")
    Interpreter(page, ScriptedIO()).run(loads_program('invoke button "Próximo"'))
    kernel = Kernel(page, ScriptedIO([True, True, True]), store=SkillStore(tmp_path))
    kernel.store.add(loads('skill enviar():\n  say "enviar"\n  confirm "Enviar?"\n'
                           '  invoke button "Enviar" => exists dialog "Pronto" within 200ms  -- clique em Enviar\n')[0])
    outcome = kernel.command("enviar")
    assert not outcome.ok and outcome.reason == "postcondition"
    assert page.page.evaluate("window.sent") == 1


def test_journal_redacts_inlined_values(page):
    kernel = Kernel(page, ScriptedIO())
    kernel.interpreter.run(loads_program('focus textbox "Nome"'))
    kernel.dictate("segredo 123")
    kernel.command("preencha Nome com outro segredo")
    assert "segredo" not in repr(kernel.journal.rows)


def test_non_editable_textbox_role_falls_back_instead_of_crashing(page):
    page.page.evaluate("document.body.insertAdjacentHTML('afterbegin', '<div role=\"textbox\" aria-label=\"Falso\">x</div>')")
    node = next(n for n in page.snapshot() if n.name == "Falso")
    assert "editable" not in node.states
    run = Interpreter(page, ScriptedIO()).run(loads_program('set textbox "Falso" = "y" within 200ms'))
    assert not run.ok and run.reason in ("postcondition", "unavailable")


def test_policy_holes_are_copied_from_the_request_never_authored(page):
    class Policy:
        def __init__(self, value):
            self.value = value

        def plan(self, request, graph):
            node = next(n for n in graph if n.name == "Nome")
            return f'set @{node.id} = "{{v1}}"', 0.9, {"v1": self.value, "unused": "x"}

    outcome = Kernel(page, ScriptedIO(), policy=Policy("José Ávila")).command("cadastre “José Ávila” como nome")
    assert outcome.ok and outcome.layer == "L2" and value(page, "Nome") == "José Ávila"
    escaped = Kernel(page, ScriptedIO(), policy=Policy("a\nb")).command('ponha "a\\nb" como nome')
    assert escaped.reason == "no_route"  # escapes are never decoded into a value
    invented = Kernel(page, ScriptedIO(), policy=Policy("Maria")).command("ponha “João Lima” como nome")
    assert not invented.ok and invented.reason == "no_route" and value(page, "Nome") == "José Ávila"


def test_pointer_kill_switch_is_armed_only_while_acting(page):
    events = []

    class Armed:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def arm(self, active):
            events.append(active)

    class IO(ScriptedIO):
        def confirm(self, prompt):
            events.append("confirm")
            return super().confirm(prompt)

    Interpreter(Armed(page), IO([False])).run(loads_program('invoke button "Próximo"\ninvoke button "Enviar"'))
    assert events == [True, False, "confirm", True, False]


def test_stop_during_draft_approval_is_not_cleared_before_typing(page):
    class Writer:
        def write(self, request, context):
            return "rascunho"

    Interpreter(page, ScriptedIO()).run(loads_program('focus textbox "Nome"'))
    kernel = Kernel(page, ScriptedIO(), writer=Writer())

    def approve_then_stop(prompt):
        kernel.cancel.cancel()
        return True

    kernel.io.confirm = approve_then_stop
    outcome = kernel.handle(Utterance("escreva algo", COMPOSE))
    assert outcome.reason == "cancelled" and value(page, "Nome") in ("", None)
    kernel.io.confirm = lambda prompt: True
    assert kernel.handle(Utterance("escreva algo", COMPOSE)).ok  # a new request clears the stop


def test_set_on_a_node_without_a_value_fails_instead_of_typing_into_the_focused_field(page):
    heading = next(n for n in page.snapshot() if n.role == "heading")
    page.focus(next(n for n in page.snapshot() if n.name == "Nome"))
    run = Interpreter(page, ScriptedIO()).run(loads_program(f'set @{heading.id} = "x"'))
    assert not run.ok and run.traces[0].reason == "unavailable" and value(page, "Nome") == ""
    page.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=\"cell\" contenteditable id=\"c\">old</div>')")
    cell = next(n for n in page.snapshot() if n.role == "cell")
    assert Interpreter(page, ScriptedIO()).run(loads_program(f'set @{cell.id} = "novo"')).ok
    assert page.page.inner_text("#c") == "novo"
    cell = next(n for n in page.snapshot() if n.role == "cell")
    assert (cell.name, cell.value) == ("", "novo")  # the text is the value: the selector survives the edit
    page.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=\"combobox\" contenteditable aria-label=\"Cidade\"></div>')")
    box = next(n for n in page.snapshot() if n.role == "combobox" and n.name == "Cidade")
    assert Interpreter(page, ScriptedIO()).run(loads_program(f'set @{box.id} = "Recife"')).ok


def test_named_targets_gate_drops_a_confident_pick_the_request_never_named(page):
    def kernel(field, text="Olá"):
        class Policy:
            def plan(self, request, graph):
                node = next(n for n in graph if n.name == field and n.role == "textbox")
                return f'set @{node.id} = "{{v1}}"', 0.99, {"v1": text}
        return Kernel(page, ScriptedIO(), layers=[ModelLayer(Policy(), named_targets=True)])

    assert kernel("E-mail").command('ponha "Olá" em Mensagem').reason == "no_route" and value(page, "E-mail") == ""
    assert kernel("Nome").command('ponha "Olá" em Sobrenome').reason == "no_route"  # whole words only
    assert kernel("Nome", "Nome").command('ponha "Nome"').reason == "no_route"  # a value spelling a label names nothing
    assert kernel("E-mail").command('ponha "Olá" em e-mail').ok and value(page, "E-mail") == "Olá"


def test_bound_guillemet_literal_does_not_trigger_partial_confirmation(page):
    literal = 'Coração “aspas” — 東京 😀'
    page.page.locator("#next").click()

    class Policy:
        def plan(self, request, graph):
            return 'set textbox "Mensagem" = "{v1}"\ninvoke button "Enviar"', 0.99, {"v1": literal}

    io = ScriptedIO([False])
    k = Kernel(page, io, layers=[ModelLayer(Policy())])
    request = f'preencha Mensagem com «{literal}» e clique em Enviar'
    program = loads_program(Policy().plan(request, page.snapshot())[0])
    assert uncovered(request + ' e "outro"', program, {"v1": literal}, page.snapshot()) == ('"outro"',)
    assert k.command(request).reason == "declined"
    assert value(page, "Mensagem") == literal
    assert page.page.locator("#status").text_content() == ""
    assert io.prompts == ["Confirmar: acionar “Enviar”?"]


def test_hole_values_are_taken_out_of_the_request_by_position_not_by_replacement(page):
    def kernel(plan, env):
        class Policy:
            def plan(self, request, graph):
                ids = {n.name.replace("-", ""): n.id for n in graph if n.actions}
                return plan.format(**ids), 0.99, env
        io = ScriptedIO()
        return Kernel(page, io, layers=[ModelLayer(Policy(), named_targets=True)]), io

    k, io = kernel('set @{Nome} = "{{v1}}"', {"v1": "e"})  # "e" is also a letter of every label and verb
    assert k.command('preencha Nome com "e"').ok and value(page, "Nome") == "e" and not io.prompts
    k, io = kernel('set @{Nome} = "{{v1}}"', {"v1": "Revista «Ciência»"})
    assert k.command('preencha Nome com "Revista «Ciência»"').ok and value(page, "Nome") == "Revista «Ciência»"
    # Unquoted, a value that swallows a literal could as well be two clauses run together: abstain.
    k, io = kernel('set @{Nome} = "{{v1}}"', {"v1": "Revista «Ciência»"})
    assert k.command("preencha Nome com Revista «Ciência»").reason == "no_route"
    k, io = kernel('set @{Nome} = "{{v1}}"', {"v1": 'Ana e E-mail com "a@b.c"'})
    assert k.command('preencha Nome com Ana e E-mail com "a@b.c"').reason == "no_route"
    k, io = kernel('set @{Nome} = "{{v1}}"', {"v1": "Nome"})  # the value spells the label it goes into
    assert k.command('preencha Nome com "Nome"').ok and value(page, "Nome") == "Nome" and not io.prompts
    k, io = kernel('set @{Nome} = "{{v1}}"\nset @{Email} = "{{v2}}"', {"v1": "Ana Maria", "v2": "Maria"})
    io.answers = [True]  # a quoted label names the target; coverage still reads it as a value and asks
    assert k.command('ponha Ana Maria em "Nome" e "Maria" em E-mail').ok and len(io.prompts) == 1
    assert (value(page, "Nome"), value(page, "E-mail")) == ("Ana Maria", "Maria")
    k, io = kernel('focus @{Nome}', {})  # a quoted literal left unwritten is asked about, label or not
    assert k.command('o valor deve ser "Nome"').reason == "incomplete"
    k, io = kernel('set @{Nome} = "click here"', {})  # a verb inside the quotes is text, not an action
    assert k.command('preencha Nome com "click here"').ok and not io.prompts
    k, io = kernel('set @{Nome} = "Próximo"', {})  # said twice, written once: the other one is not covered
    assert k.command('preencha Nome com "Próximo" e clique em "Próximo"').reason == "incomplete"
    # One hole written twice: neither quoted "Próximo" names the button, so the click is asked about.
    k, io = kernel('set @{Nome} = "{{v1}}"\nset @{Email} = "{{v1}}"\ninvoke @{Próximo}', {"v1": "Próximo"})
    assert k.command('ponha "Próximo" em Nome e "Próximo" em E-mail').reason == "declined"
    assert io.prompts == ["Acionar “Próximo”?"] and value(page, "Nome") == "click here"
    k, _ = kernel('set @{Nome} = "{{v1}}"', {"v1": "Ana"})  # unquoted and said twice: which one is the value?
    assert k.command("escreva Ana para Ana em Nome").reason == "no_route" and value(page, "Nome") == "click here"

    class Policy:
        def plan(self, request, graph):
            return 'set textbox "Nome" = "{v1}"', 0.99, {"v1": "Ana"}
    assert Kernel(page, ScriptedIO(), layers=[ModelLayer(Policy())]).command("escreva Ana para Ana em Nome").ok
    k, io = kernel('set @{Nome} = "{{v1}}"\nset @{Email} = "{{v2}}"\ninvoke @{Próximo}', {"v1": "Próximo", "v2": "e"})
    out = k.command('preencha Nome com "Próximo", E-mail com "e" e clique em Próximo')
    assert out.ok and [t.verified for t in out.traces] == [True] * 3 and not io.prompts


def test_an_unnamed_target_is_confirmed_before_a_click_and_never_written_to_or_learned(page):
    def kernel(plan, answers=(), confidence=0.99):
        class Policy:
            def plan(self, request, graph):
                ids = {n.name.split()[0]: n.id for n in graph if n.actions}
                return plan.format(**ids), confidence, {}
        io = ScriptedIO(list(answers))
        return Kernel(page, io, layers=[ModelLayer(Policy(), named_targets=True)]), io

    k, io = kernel("invoke @{Próximo}")
    out = k.command("avance para a próxima etapa")  # declined: nothing runs
    assert out.reason == "declined" and io.prompts == ["Acionar “Próximo”?"] and not out.traces
    assert kernel("invoke @{Próximo}", confidence=0.8)[0].command("avance").reason == "no_route"  # not sure enough
    assert kernel("toggle @{Nome} on")[0].command("avance").reason == "no_route"  # the verb does not fit the control
    assert kernel('set @{Nome} = "x"')[0].command("avance").reason == "no_route"  # never a write
    assert kernel("invoke @{Próximo}")[0].command("clique em Enviar").reason == "no_route"  # another control was named
    k, io = kernel("invoke button")  # the prompt names the one control a bare role resolves to
    assert k.command("avance").reason == "declined" and io.prompts == ["Acionar “Próximo”?"]
    k, io = kernel("invoke @{Próximo}", [True])
    out = k.command("avance para a próxima etapa")  # accepted: runs, and is not what the words mean next time
    assert out.ok and not out.compiled and io.prompts == ["Acionar “Próximo”?"]


def test_an_unnamed_risky_target_is_asked_about_once_with_the_kill_switch_disarmed(page):
    events = []

    class Armed:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def arm(self, active):
            events.append(active)

    class IO(ScriptedIO):
        def confirm(self, prompt):
            events.append("confirm")
            return super().confirm(prompt)

    class Policy:
        def plan(self, request, graph):
            ids = {n.name.split()[0]: n.id for n in graph if n.actions}
            return "invoke @{Enviar}".format(**ids), 0.99, {}

    def kernel(answers):
        del events[:]
        io = IO(list(answers))
        return Kernel(Armed(page), io, layers=[ModelLayer(Policy(), named_targets=True)]), io

    Interpreter(page, ScriptedIO()).run(loads_program('invoke button "Próximo"'))
    k, io = kernel([False])
    out = k.command("envie o formulário.")  # declined: one question, nothing runs
    assert out.reason == "declined" and not out.traces
    assert io.prompts == ["Envie o formulário? (Acionar “Enviar”)"] and events == [False, "confirm"]
    k, io = kernel([True])
    out = k.command("envie o formulário")  # the one approval opens both gates, and nothing is learned
    assert out.ok and not out.compiled and io.prompts == ["Envie o formulário? (Acionar “Enviar”)"]
    assert events == [False, "confirm", True, False]
    io = ScriptedIO([False])  # an approval given for another element, even one of the same name, opens nothing
    run = Interpreter(page, io).run(loads_program('invoke button "Enviar"'), approved={0: "not-this-one"})
    assert run.reason == "declined" and io.prompts == ["Confirmar: acionar “Enviar”?"]


def test_a_model_plan_that_omits_part_of_the_request_asks_first_and_never_becomes_a_skill(page):
    def kernel(text, answers=()):
        class Policy:
            def plan(self, request, graph):
                ids = {n.name: n.id for n in graph if n.actions}
                return text.format(**{k.replace("-", "").replace(" ", "_"): v for k, v in ids.items()}), 0.99, {"v1": "Ana"}
        io = ScriptedIO(list(answers))
        return Kernel(page, io, layers=[ModelLayer(Policy())]), io

    # A named control, a quoted value and a verb left out: each is asked about before anything runs.
    k, io = kernel('set @{Nome} = "{{v1}}"')
    out = k.command('preencha Nome com "Ana" e clique em Próximo')
    assert out.reason == "incomplete" and value(page, "Nome") == "" and "Próximo" in io.prompts[0]
    k, io = kernel("invoke @{Nome}")
    assert k.command('o nome é "Ana"').reason == "incomplete" and '"Ana"' in io.prompts[0]
    k, io = kernel('set @{Nome} = "{{v1}}"')
    assert k.command('preencha Nome com "Ana" e clique').reason == "incomplete" and "clique" in io.prompts[0]

    box = loads_program('toggle checkbox "Aceito os termos" on')  # the opposite of what was said
    assert uncovered("desmarque Aceito os termos", box, {}, page.snapshot()) == ("desmarque",)
    assert uncovered("marque Aceito os termos", box, {}, page.snapshot()) == ()
    mixed = loads_program('invoke checkbox "A"\ntoggle checkbox "B" off')
    assert uncovered("marque A e desmarque B", mixed, {}, page.snapshot()) == ("marque",)  # a click is blind

    # Approved: it runs, and is not compiled.
    k, io = kernel('set @{Nome} = "{{v1}}"', [True])
    out = k.command('preencha Nome com "Ana" e clique em Próximo')
    assert out.ok and value(page, "Nome") == "Ana" and not out.compiled and not out.skill

    # Complete: no question, compiled as before.
    page.open(page.page.url)
    k, io = kernel('set @{Nome} = "{{v1}}"\ninvoke @{Próximo}')
    out = k.command('preencha Nome com "Ana" e clique em Próximo')
    assert out.ok and not io.prompts and out.compiled

    # An empty hole value copies nothing: it would clear the field unasked.
    page.open(page.page.url)
    class Blank:
        def plan(self, request, graph):
            return f'set @{next(n.id for n in graph if n.name == "Nome" and n.actions)} = "{{v1}}"', 0.99, {"v1": ""}
    assert Kernel(page, ScriptedIO(), layers=[ModelLayer(Blank())]).command("limpe Nome").reason == "no_route"


def test_quotes_that_do_not_delimit_one_literal_make_the_rules_abstain(page):
    for odd in ('preencha Nome com ""Ana""', 'preencha Nome com ""', 'preencha Nome com "Ana""'):
        refused = Kernel(page, ScriptedIO(), store=SkillStore()).command(odd)
        assert refused.reason == "no_route" and not refused.compiled and value(page, "Nome") == "", odd


def test_a_line_break_for_a_one_line_field_is_refused_before_anything_is_written(page):
    io = ScriptedIO()
    kernel = Kernel(page, io, store=SkillStore())
    outcome = kernel.command('preencha Nome com "Ana" e E-mail com "a\nb"')
    assert not outcome.ok and outcome.reason == "single_line" and not outcome.compiled
    assert value(page, "Nome") == "" and value(page, "E-mail") == "" and "uma linha só" in io.messages[-1]
    typed = kernel.interpreter.run(loads_program('set textbox "Nome" = "Ana"\ntype "a\\nb"'))
    assert typed.reason == "single_line" and value(page, "Nome") == ""
    page.focus(next(n for n in page.snapshot() if n.name == "Nome"))
    assert kernel.dictate("a\nb").reason == "single_line" and value(page, "Nome") == ""


def test_a_set_that_fails_its_postcondition_puts_the_old_value_back(page):
    kernel = Kernel(page, ScriptedIO())
    assert kernel.command('preencha Nome com "Ana"').ok
    run = Interpreter(page, ScriptedIO(), default_within_ms=200).run(
        loads_program('set textbox "Nome" = "Bia" => exists dialog "Nunca" within 200ms'))
    assert not run.ok and run.reason == "postcondition" and value(page, "Nome") == "Ana"
