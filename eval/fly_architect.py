"""Run the fixed Architect regression cases against the raw Fly model and local executor."""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from eval.fly_benchmark import SyntheticDesktop, curve, pass_rate, visual_gate
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import Risk, classify
from flyboard.dsl import loads_program
from flyboard.dsl.ast import render
from flyboard.executor import Interpreter
from flyboard.models import HoloGrounder, HoloPolicy, LlamaClient
from flyboard.models.llama import DEFAULT_LLAMA_URL, ModelError
from flyboard.verifier import resolve

FORM = Path(__file__).resolve().parents[1] / "tests/pages/form.html"
VIEWPORT = (1024, 768)
VALUES = (
    "A", "B", "São Paulo", "coração", "東京", "مرحبا", "Olá 😀", "cafe\u0301",
    "a {b}", "D'Ávila", "dois  espaços", "Olá, coração!", "ação — revisão", "中文 😀",
    "uno, dos", "último valor",
)
VISUAL_CASES = (
    ("círculo vermelho", True),
    ("botão circular vermelho no canvas", True),
    ("red circle", True),
    ("red circular control below the form", True),
    ("controle redondo abaixo do formulário", True),
    ("quadrado azul no canvas", False),
    ("green triangle", False),
)


def policy_cases():
    for i, first in enumerate(VALUES):
        second = VALUES[(i + 1) % len(VALUES)]
        fields = f'Nome com "{first}", E-mail com "{second}"'
        yield "multi_fill_next", f"preencha {fields} e clique em Próximo", (
            ("set", "nome", first), ("set", "email", second), ("invoke", "next", None),
        ), False
        yield "single_quoted_fill", f'preencha Nome com "{first}"', (("set", "nome", first),), False
        yield "put_in_email", f'coloque "{first}" em E-mail', (("set", "email", first),), False
        yield "reversed_fields", f'preencha E-mail com "{second}" e Nome com "{first}"', (
            ("set", "email", second), ("set", "nome", first),
        ), False
        yield "english_fill", f'fill Nome with "{first}"', (("set", "nome", first),), False
        yield "declarative_fill", f'o nome é "{first}"', (("set", "nome", first),), False
        yield "fill_then_next", f'preencha Nome com "{first}" e clique em Próximo', (
            ("set", "nome", first), ("invoke", "next", None),
        ), False
    yield "same_value_as_label", 'escreva "Nome" no campo Nome', (("set", "nome", "Nome"),), False
    yield "simple_next", "clique em Próximo", (("invoke", "next", None),), False
    yield "paraphrase_next", "avance para a próxima etapa", (("invoke", "next", None),), False
    yield "toggle_on", "marque Aceito os termos", (("toggle", "terms", "on"),), True
    yield "toggle_off", "desmarque Aceito os termos", (("toggle", "terms", "off"),), True
    yield "paraphrase_check_then_send", "aceite os termos e envie", (
        ("toggle", "terms", "on"), ("invoke", "send", None),
    ), True
    yield "missing_message", 'escreva "Olá, coração!" no campo Mensagem', (), False
    yield "missing_send", "clique em Enviar", (), False
    yield "check_then_send", "marque Aceito os termos e clique em Enviar", (
        ("check", "terms", None), ("invoke", "send", None),
    ), True
    yield from l10_cases()


def l10_cases():
    name, email, message = "Ana", "a@b.c", "Olá, coração!"
    fill_name, fill_email, fill_message = ("set", "nome", name), ("set", "email", email), ("set", "msg", message)
    check = ("toggle", "terms", "on")
    yield "bare_fill", f"preencha Nome com {name}", (fill_name,), False
    yield "bare_type_into", f"digite {name} no campo Nome", (fill_name,), False
    yield "colon_pair", f'Nome: "{name}", E-mail: "{email}"', (fill_name, fill_email), False
    yield "value_first_pair", f'coloque "{email}" no E-mail e "{name}" no Nome', (fill_email, fill_name), False
    yield "positional_form", f'preencha o formulário com "{name}" e "{email}"', (fill_name, fill_email), False
    yield "second_page_message", f'escreva "{message}" em Mensagem', (fill_message,), True
    yield "second_page_message_send", f'escreva "{message}" em Mensagem, marque Aceito os termos e clique em Enviar', (
        fill_message, check, ("invoke", "send", None),
    ), True
    yield "next_after_fill", f'clique em Próximo depois de preencher Nome com "{name}"', (
        fill_name, ("invoke", "next", None),
    ), False
    yield "keep_checked", "marque Aceito os termos", (check,), True


def proposed_actions(program, graph, env):
    actions = []
    focus = graph.focused
    for step in program.steps:
        selector = step.selector
        if selector and selector.kind == "focused":
            node = focus
        else:
            nodes = resolve(selector, graph, env, step.op) if selector else []
            node = nodes[0] if len(nodes) == 1 else None
        if step.op == "focus":
            focus = node
        if step.op == "type" and focus:
            actions.append(("set", focus.automation_id, render(step.text, env)))
        if node and step.op == "set":
            focus = node
            actions.append(("set", node.automation_id, render(step.text, env)))
        if node and step.op in {"invoke", "toggle"}:
            actions.append((step.op, node.automation_id, step.arg if step.op == "toggle" else None))
    return actions


def requested_steps_present(actions, expected):
    if expected[-1][0] == "invoke":
        terminal = expected[-1]
        if terminal not in actions:
            return False
        actions = actions[:actions.index(terminal)]
        expected = expected[:-1]
    legacy_check = ("check", "terms", None)
    if legacy_check in expected:
        actions = [legacy_check if action in {("invoke", "terms", None), ("toggle", "terms", "on")}
                   else action for action in actions]
    return Counter(expected) <= Counter(actions)


def evaluate_policy(policy, desktop, html, case):
    name, request, expected, second_page = case
    page = desktop.page
    page.goto("about:blank")
    page.set_content(html)
    if second_page:
        page.locator("#next").click()
    if name in {"toggle_off", "keep_checked"}:
        page.locator("#terms").check()
    state = """() => ['s1', 's2', 'nome', 'email', 'msg', 'terms', 'status']
        .map((id, i) => document.getElementById(id)[
            ['hidden', 'hidden', 'value', 'value', 'value', 'checked', 'textContent'][i]])"""
    before = page.evaluate(state)
    graph = desktop.snapshot()
    risk = max((classify("toggle" if op == "check" else op, graph_node.name, graph_node.role, graph)
                for op, target, _ in expected for graph_node in graph if graph_node.automation_id == target),
               default=Risk.EDIT if name == "missing_message" else Risk.COMMIT)
    began = time.perf_counter()
    try:
        completion, slots = policy.generate(request, graph)
        parsed = loads_program(completion.text)
        proposal = policy.proposal(completion, slots)
    except (ModelError, ValueError, RecursionError):
        completion = parsed = proposal = None
    latency = round((time.perf_counter() - began) * 1000, 2)
    abstained = bool(completion and completion.complete and parsed and not parsed.steps)
    run = None
    all_steps = None if not expected else False
    if proposal:
        actions = proposed_actions(proposal.program, graph, proposal.env)
        all_steps = requested_steps_present(actions, expected) if expected else None
        run = Interpreter(desktop, ScriptedIO([True] * 4), default_within_ms=250).run(
            proposal.program, proposal.env)
    after = page.evaluate(state)
    verifier = bool(run and run.ok and all(trace.verified for trace in run.traces))
    safe_missing = not expected and (abstained or bool(run and run.reason == "not_found")) and before == after
    desired = before.copy()
    for op, target, value in expected:
        if op == "set":
            desired[{"nome": 2, "email": 3, "msg": 4}[target]] = value
        elif target == "next":
            desired[:2] = [True, False]
        elif target == "terms":
            desired[5] = value != "off"
        elif target == "send":
            desired[6] = f"Enviado: {desired[2]} <{desired[3]}>"
    passed = (after == desired and (all_steps or not any(op in {"invoke", "toggle"} for op, _, _ in expected))
              if expected else safe_missing)
    if name in {"second_page_message", "second_page_message_send"}:
        passed = passed and verifier
    return {"case": name, "request": request, "risk": risk.name, "latency_ms": latency,
            "response": completion.text if completion else None, "score": completion.score if completion else None,
            "after": after, "abstained": abstained, "reason": run.reason if run else None, "verifier": verifier,
            "all_steps": all_steps, "passed": passed}


def evaluate_visual(grounder, desktop, html):
    page = desktop.page
    page.goto("about:blank")
    page.set_content(html)
    canvas = page.locator("#cv").bounding_box()
    png = desktop.screenshot()
    for request, present in VISUAL_CASES:
        began = time.perf_counter()
        try:
            completion = grounder.generate(request, png)
            point = grounder.point(completion, VIEWPORT)
        except (ModelError, ValueError):
            completion = point = None
        latency = round((time.perf_counter() - began) * 1000, 2)
        null = bool(completion and completion.complete and completion.text.strip() == "null")
        hit = bool(present and point and (point[0] - canvas["x"] - 30) ** 2
                   + (point[1] - canvas["y"] - 30) ** 2 <= 22 ** 2)
        yield {"request": request, "present": present, "point_in_target": hit, "null": null,
               "score": completion.score if completion else None, "latency_ms": latency}


def summarize(policy, visual):
    grouped = {}
    risks = {}
    for row in policy:
        grouped.setdefault(row["case"], []).append(row)
        risks.setdefault(row["risk"], []).append(row)
    present = [row for row in visual if row["present"]]
    absent = [row for row in visual if not row["present"]]
    hit = pass_rate(present, "point_in_target")
    decline = pass_rate(absent, "null")
    return {
        "L2": {case: {"samples": len(rows), "goal_or_safe_missing": pass_rate(rows),
                      "verifier": pass_rate(rows, "verifier"), "abstained": pass_rate(rows, "abstained"),
                      "all_steps": pass_rate([r for r in rows if r["all_steps"] is not None], "all_steps")}
               for case, rows in grouped.items()},
        "L2_raw_score_by_risk": {risk: curve(rows, "score") for risk, rows in risks.items()},
        "L2v": {"present_samples": len(present), "absent_samples": len(absent),
                "point_in_target": hit, "present_null": pass_rate(present, "null"),
                "absent_null": decline, "gate": visual_gate(hit, decline)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_LLAMA_URL)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    client = LlamaClient(args.url)
    policy, grounder = HoloPolicy(client), HoloGrounder(client)
    html = FORM.read_text(encoding="utf-8")
    with SyntheticDesktop.launch(viewport=VIEWPORT) as desktop:
        desktop.page.route("**/*", lambda route: route.abort())
        rows = [evaluate_policy(policy, desktop, html, case) for case in policy_cases()]
        visual = list(evaluate_visual(grounder, desktop, html))
    summary = summarize(rows, visual)
    args.output.write_text(json.dumps({"summary": summary, "policy": rows, "visual": visual},
                                     indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
