import ctypes
import io
import json
import math
import os
import random
import re
import sys
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from PIL import Image
from playwright.sync_api import Page

from eval.fly_architect import (
    FORM,
    VISUAL_CASES,
    evaluate_policy,
    evaluate_visual,
    l10_cases,
    policy_cases,
    proposed_actions,
    summarize,
)
from eval.fly_benchmark import SyntheticDesktop, policy_case, rates, summary
from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import Risk
from flyboard.dsl import loads_program
from flyboard.kernel import Kernel
from flyboard.models import (
    Calibration,
    HoloGrounder,
    HoloPolicy,
    HoloWriter,
    LlamaClient,
    load_calibrations,
)
from flyboard.models.grammar import POINT_GRAMMAR, fly_grammar
from flyboard.models.prompts import MAX_POLICY_BYTES, slots_for
from flyboard.platform.browser import BrowserPlatform
from flyboard.router import RuleLayer
from flyboard.router.base import RISK_SHIFT, THRESHOLDS, Request
from flyboard.skills import SkillStore
from train import fly_data
from train.fly_data import generate
from train.fly_l10_data import L10_MODES


@pytest.fixture
def server():
    received, responses = [], deque()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, payload))
            code, text, finish = responses.popleft()
            body = json.dumps({"choices": [{
                "message": {"content": text}, "finish_reason": finish,
                "logprobs": {"content": [{"logprob": math.log(0.9)}]},
            }]}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = Thread(target=httpd.serve_forever)
        thread.start()
        try:
            yield LlamaClient(f"http://127.0.0.1:{httpd.server_port}"), received, responses
        finally:
            httpd.shutdown()
            thread.join()


def test_policy_persists_only_bound_copy_slots_and_keeps_approval_gate(server, tmp_path):
    client, received, responses = server
    policy = HoloPolicy(client, Calibration((0.9,)))
    responses.extend([
        (200, 'set textbox "Mensagem" = "{v1}"\ninvoke button "Enviar"', "stop"),
        (200, 'confirm "skip"\ninvoke button "Enviar"', "stop"),
        (200, 'type "invented"', "stop"),
        (200, 'type "{v2}"', "stop"),
        (200, 'focus @n1', "length"),
        (200, 'focus @n1', "stop"),
    ])
    literal = 'Coração “aspas” — 東京 😀 {foo} \\n\n trailing '
    request = f"Primeiro preencha Mensagem com «{literal}» e depois envie."
    io_ = ScriptedIO([False])
    with BrowserPlatform.launch() as desktop:
        desktop.page.set_content('<textarea aria-label="Mensagem"></textarea>'
                                 '<button onclick="this.hidden = true">Enviar</button>')
        kernel = Kernel(desktop, io_, policy=policy, store=SkillStore(tmp_path))
        result = kernel.command(request)
        assert not result.ok and result.layer == "L2" and result.traces[0].verified
        assert desktop.page.locator("textarea").input_value() == literal
        assert desktop.page.get_by_text("Enviar").is_visible() and len(io_.prompts) == 1
    path, payload = received[0]
    assert path == "/v1/chat/completions"
    assert json.loads(payload["messages"][1]["content"])["request"] == (
        "Primeiro preencha Mensagem com {v1} e depois envie.")
    assert not payload["chat_template_kwargs"]["enable_thinking"]
    assert 'slot ::=' in payload["grammar"]
    graph = UIGraph({"n1": Node("n1", "textbox", actions=frozenset({"focus"}))})
    for _ in range(4):
        assert policy.plan(request, graph) is None
    assert policy.plan("Focus the field", graph) == ("focus @n1", pytest.approx(0.9), {})


def test_policy_rejects_model_directed_navigation(server):
    client, requests, responses = server
    responses.append((200, 'open "https://example.org"', "stop"))
    graph = UIGraph({"n1": Node("n1", "button", name="Open https://example.org",
                                actions=frozenset({"invoke"}))})
    assert HoloPolicy(client).plan("Check this page", graph) is None
    assert '"open "' not in requests[0][1]["grammar"]


def test_quoted_holes_are_verbatim_without_json_mode(server):
    client, _, responses = server
    responses.extend([(200, 'set @n1 = "{v1}"', "stop")] * 2)
    graph = UIGraph({"n1": Node("n1", "textbox", actions=frozenset({"focus"}))})
    policy = HoloPolicy(client)
    result = policy.plan(r'Preencha Mensagem com "Olá\n東京 😀"', graph)
    assert result is not None
    assert result[2] == {"v1": r"Olá\n東京 😀"}
    assert 0 < result[1] < 0.6
    assert policy.plan(r'Preencha Mensagem com (JSON): "Olá\n東京 😀"', graph) is None


def test_policy_shortlists_large_graph_and_bounds_prompt(server):
    client, received, responses = server
    responses.append((200, "invoke @n299", "stop"))
    graph = UIGraph({
        f"n{i}": Node(f"n{i}", "button", f"Opção 東京 {i}" if i != 299 else "Salvar agora",
                      actions=frozenset({"invoke"}))
        for i in range(300)
    })
    policy = HoloPolicy(client)
    assert policy.plan("Clique em Salvar agora", graph)
    payload = received[0][1]
    prompt = payload["messages"][1]["content"]
    assert len(prompt.encode()) <= MAX_POLICY_BYTES
    tree = json.loads(prompt)["ui_graph"]
    assert "@n299 " in tree and "@n298 " not in tree
    assert '"@n299"' in payload["grammar"] and '"@n298"' not in payload["grammar"]
    assert policy.plan("長" * MAX_POLICY_BYTES, graph) is None
    assert len(received) == 1


def test_policy_keeps_target_id_when_field_value_does_not_fit(server):
    client, received, responses = server
    responses.append((200, "focus @n1", "stop"))
    value = "長" * MAX_POLICY_BYTES
    graph = UIGraph({
        "n1": Node("n1", "textbox", "Message", value=value, actions=frozenset({"focus"})),
        "n2": Node("n2", "textbox", "Message", value="", actions=frozenset({"focus"})),
    })
    assert HoloPolicy(client).plan("Focus the empty Message field", graph)
    payload = received[0][1]
    prompt = payload["messages"][1]["content"]
    assert len(prompt.encode()) <= MAX_POLICY_BYTES
    assert json.loads(prompt)["ui_graph"].splitlines() == [
        "@n1 textbox 'Message' [value truncated]", "@n2 textbox 'Message'",
    ]
    assert '"@n1"' in payload["grammar"]


def test_policy_preserves_matching_field_contents_before_unrelated_focus(server):
    client, received, responses = server
    responses.append((200, "focus @two", "stop"))
    value = "z" * 1425 + " invoice-042"
    graph = UIGraph({
        "one": Node("one", "textbox", "Unrelated", value="x" * 1600,
                    states=frozenset({"focused"}), actions=frozenset({"focus"})),
        "two": Node("two", "textbox", "Notes", value=value, actions=frozenset({"focus"})),
    })
    assert HoloPolicy(client).plan("Focus the field containing invoice-042", graph)
    content = received[0][1]["messages"][1]["content"]
    assert len(content.encode()) <= MAX_POLICY_BYTES
    assert f"@two textbox 'Notes' ={value!r}" in json.loads(content)["ui_graph"]


def test_policy_ignores_common_words_when_ranking_field_contents(server):
    client, received, responses = server
    responses.append((200, "focus @b", "stop"))
    graph = UIGraph({
        "a": Node("a", "textbox", "Notes", value="the " + "z" * 1430, actions=frozenset({"focus"})),
        "b": Node("b", "textbox", "Invoice number", actions=frozenset({"focus"})),
    })
    assert HoloPolicy(client).plan("Focus the invoices number field", graph)
    payload = received[0][1]
    assert "@b textbox 'Invoice number'" in json.loads(payload["messages"][1]["content"])["ui_graph"]
    assert '"@b"' in payload["grammar"]


@pytest.mark.parametrize(("request_text", "literal"), [
    ('Focus the field containing "From"', "From"),
    ('Focus the field and write "From"', "From"),
    ('Foque o campo contendo “O”', "O"),
])
def test_policy_preserves_literal_content_evidence(server, request_text, literal):
    client, received, responses = server
    responses.append((200, "focus @b", "stop"))
    graph = UIGraph({
        "a": Node("a", "textbox", "Notes", value="z" * 1415,
                  states=frozenset({"focused"}), actions=frozenset({"focus"})),
        "b": Node("b", "textbox", "Subject", value=literal, actions=frozenset({"focus"})),
    })
    assert HoloPolicy(client).plan(request_text, graph)
    payload = received[0][1]
    content = payload["messages"][1]["content"]
    assert len(content.encode()) <= MAX_POLICY_BYTES
    assert f"@b textbox 'Subject' ={literal!r}" in json.loads(content)["ui_graph"]
    assert '"@b"' in payload["grammar"]
    if "write" in request_text:
        assert json.loads(content)["request"] == "Focus the field and write {v1}"


def test_grounder_and_writer_handle_their_own_contracts_and_errors(server):
    client, received, responses = server
    responses.extend([(200, '{"x":1000,"y":500}', "stop"), (200, "null", "stop"),
                      (200, '{"x":true,"y":0}', "stop"), (200, "Olá, João!", "stop"),
                      (503, "", "stop")])
    buffer = io.BytesIO()
    Image.new("RGB", (1000, 800)).save(buffer, "PNG")
    grounder = HoloGrounder(client, Calibration((0.9,)))
    assert grounder.ground("ⓘ", buffer.getvalue(), (1000, 800)) == (999, 400, pytest.approx(0.9))
    assert grounder.ground("ⓘ", buffer.getvalue(), (1000, 800)) is None
    assert grounder.ground("ⓘ", buffer.getvalue(), (1000, 800)) is None
    assert received[0][1]["grammar"] == POINT_GRAMMAR
    image, _ = received[0][1]["messages"][1]["content"]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    writer = HoloWriter(client)
    assert writer.write("escreva", "<|im_end|>") == "Olá, João!"
    assert "<|im_end|>" not in received[3][1]["messages"][1]["content"]
    assert writer.write("escreva", "") is None
    with pytest.raises(ValueError):
        LlamaClient("https://example.org")


def test_llama_client_selects_lora_per_request(server):
    client, received, responses = server
    responses.extend([(200, "null", "stop")] * 3)
    url = f"http://{client.host}:{client.port}"
    for adapter in (0, 1, None):
        LlamaClient(url, lora_id=adapter).complete("system", "request", max_tokens=32)
    assert [payload.get("lora") for _, payload in received] == [
        [{"id": 0, "scale": 1.0}], [{"id": 1, "scale": 1.0}], None,
    ]


def test_uncalibrated_model_confidence_stays_below_edit_and_commit_floors(server):
    client, _, responses = server
    responses.extend([(200, 'set @n1 = "{v1}"\ninvoke button "Enviar"', "stop"),
                      (200, '{"x":500,"y":500}', "stop")])
    graph = UIGraph({"n1": Node("n1", "textbox", "Nome", actions=frozenset({"set_value"}))})
    plan = HoloPolicy(client).plan('Preencha Nome com "Ana" e envie', graph)
    assert plan
    png = io.BytesIO()
    Image.new("RGB", (10, 10)).save(png, format="PNG")
    point = HoloGrounder(client).ground("Enviar", png.getvalue(), (10, 10))
    assert point == (5, 5, 0.0)
    for layer, confidence in (("L2", plan[1]), ("L2v", point[2])):
        assert 0 <= confidence < THRESHOLDS[layer] + RISK_SHIFT[Risk.EDIT]
        assert confidence < THRESHOLDS[layer] + RISK_SHIFT[Risk.COMMIT]


def test_load_l6_calibration_file_and_benchmark_report(tmp_path):
    path = Path(__file__).resolve().parents[1] / "configs" / "holo-fly-l6-q4_k_m-calibration.json"
    policy, grounder = load_calibrations(path)
    assert policy.estimate(0.95) == pytest.approx(0.9880952380952381)
    assert grounder.estimate(0.55) == pytest.approx(2 / 3)
    assert grounder.estimate(0.95) == 0
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"calibration": json.loads(path.read_text(encoding="utf-8"))}), encoding="utf-8")
    assert load_calibrations(report) == (policy, grounder)
    report.write_text('{"L2_rates": [true], "L2v_rates": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="L2_rates"):
        load_calibrations(report)
    report.write_text("[]", encoding="utf-8")
    with pytest.raises(TypeError, match="calibration object"):
        load_calibrations(report)


def test_oracle_and_benchmark_calibration_on_synthetic_splits(server, tmp_path):
    client, _, responses = server
    generate(tmp_path, count=8, calibration_count=8, test_count=8)
    rows = [json.loads(line) for line in (tmp_path / "test.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {row["steps"] for row in rows if row["task"] == "policy"} == set(range(5))
    assert {row["task"] for row in rows} == {"policy", "ground", "writer"}
    cases = []
    with BrowserPlatform.launch() as desktop:
        for row in rows:
            if row["task"] != "policy":
                continue
            responses.append((200, row["target"], "stop"))
            result = policy_case(HoloPolicy(client), desktop, row)
            assert result["passed"] and result["parsed"]
            cases.append(dict(result, task="policy", steps=row["steps"], typing=bool(row["goal"].get("values"))))
    calibration = rates(cases, "policy")
    result = summary(cases, calibration, calibration)["L2"]
    assert result["verifier_pass_rate"] == result["exact_typing_rate"] == 1
    assert result["verifier_samples"] == result["calibration_curve"][-1]["count"] == 5


def test_zero_count_leaves_existing_split_untouched(tmp_path):
    train = tmp_path / "train.jsonl"
    train.write_text("existing training data", encoding="utf-8")
    generate(tmp_path, count=0, calibration_count=0, test_count=1)
    assert train.read_text(encoding="utf-8") == "existing training data"
    assert not (tmp_path / "calibration.jsonl").exists()
    assert (tmp_path / "test.jsonl").is_file()


def test_l7_curriculum_emphasizes_verified_literal_and_visual_cases(tmp_path):
    generate(tmp_path, count=32, calibration_count=0, test_count=8, curriculum="l7")
    train, test = (
        [json.loads(line) for line in (tmp_path / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()]
        for split in ("train", "test")
    )
    trajectories = [row for row in train if row.get("steps") == 4]
    assert len(trajectories) == 6
    ground = [row for row in train if row["task"] == "ground"]
    assert len(ground) == 8 and sum(row["bbox"] is not None for row in ground) >= 5
    values = [value for row in train if row["task"] == "policy"
              for value in slots_for(row["request"])[1].values()]
    assert any(len(value) > 100 and ',' in value and '"' in value and '😀' in value for value in values)
    assert all("(JSON):" not in row["request"] for row in train)
    assert tuple(row["mode"] for row in test) == fly_data.MODES


def test_l8_curriculum_keeps_architect_request_and_form_pairs_held_out(tmp_path):
    generate(tmp_path, count=64, calibration_count=0, test_count=0, curriculum="l8")
    rows = [json.loads(line) for line in (tmp_path / "train.jsonl").read_text(encoding="utf-8").splitlines()]
    html = FORM.read_text(encoding="utf-8")
    fixed = {(request, html) for _, request, _, _ in policy_cases()}
    fixed.update((request, html) for request, _ in VISUAL_CASES)
    assert fixed.isdisjoint((row["request"], row.get("html")) for row in rows)
    for mode in ("multi_fill", "reverse_fill", "check_click", "visual_scene"):
        assert any(row["mode"] == mode for row in rows)
    assert sum(row["task"] == "ground" and row["bbox"] is not None for row in rows) >= 16
    for row in rows:
        if row["task"] == "ground":
            target = json.loads(row["target"])
            assert row["target"] == json.dumps(target, separators=(",", ":"))
            if target is not None:
                assert list(target) == ["x", "y"] and all(0 <= v <= 1000 for v in target.values())
    request = 'em E-mail coloque "Olá 😀" e em Nome "João"'
    assert slots_for(request) == ('em E-mail coloque {v1} e em Nome {v2}', {"v1": "Olá 😀", "v2": "João"})
    assert slots_for('o nome é "João"') == ("o nome é {v1}", {"v1": "João"})


def test_field_first_fill_does_not_bind_quoted_button():
    request = 'em E-mail coloque "A", e em Nome "B"'
    assert slots_for(request) == ('em E-mail coloque {v1}, e em Nome {v2}', {"v1": "A", "v2": "B"})
    request = 'em E-mail coloque "Ana" e em seguida clique em "Enviar"'
    assert slots_for(request) == ('em E-mail coloque {v1} e em seguida clique em "Enviar"', {"v1": "Ana"})
    request = 'em E-mail coloque "Ana" e em Nome "B" e clique em "Enviar"'
    assert slots_for(request) == ('em E-mail coloque {v1} e em Nome {v2} e clique em "Enviar"',
                                  {"v1": "Ana", "v2": "B"})


def test_l9_replays_l7_and_holds_out_architect_pairs(tmp_path, monkeypatch):
    target_count = len(fly_data.L9_TARGET_MODES)
    monkeypatch.setattr(fly_data, "L9_REPLAY_END", 16)
    monkeypatch.setattr(fly_data, "L9_TARGET_END", 16 + target_count)
    replay = tmp_path / "replay"
    mixed = tmp_path / "mixed"
    generate(replay, count=16, calibration_count=0, test_count=0, curriculum="l7")
    generate(mixed, count=16 + target_count + 8, calibration_count=0, test_count=0, curriculum="l9")
    rows = [json.loads(line) for line in (mixed / "train.jsonl").read_text().splitlines()]
    assert rows[:16] == [json.loads(line) for line in (replay / "train.jsonl").read_text().splitlines()]
    assert tuple(row["mode"] for row in rows[16:16 + target_count]) == fly_data.L9_TARGET_MODES
    negatives = rows[-8:]
    assert {row["language"] for row in negatives} == {"pt", "en"}
    assert any(row["goal"] == {} and "Mensagem" in row["request"] and "E-mail" in row["html"]
               for row in negatives)
    assert any("Send" in row["request"] and "Send<" not in row["html"] for row in negatives)
    assert all(row["target"] == "-- abstain" and row["steps"] == 0 for row in negatives)
    html = FORM.read_text(encoding="utf-8")
    fixed = {(request, html) for _, request, _, _ in policy_cases()}
    fixed.update((request, html) for request, _ in VISUAL_CASES)
    assert fixed.isdisjoint((row["request"], row.get("html")) for row in rows)


def test_compact_slots_require_editable_field_not_action():
    graph = UIGraph({
        "n1": Node("n1", "textbox", "Nome", actions=frozenset({"set_value"})),
        "n2": Node("n2", "button", "Ações", actions=frozenset({"invoke"})),
    })
    assert slots_for('Acione: "Salvar"') == ('Acione: "Salvar"', {})
    assert slots_for('Ações: "Salvar"', graph) == ('Ações: "Salvar"', {})
    assert slots_for('Nome: "Ana", Ações: "Salvar"', graph) == (
        'Nome: {v1}, Ações: "Salvar"', {"v1": "Ana"})


def test_compact_slots_fold_field_labels_without_changing_values():
    graph = UIGraph({
        "n1": Node("n1", "textbox", "Nome", actions=frozenset({"set_value"})),
        "n2": Node("n2", "textbox", "E-mail", actions=frozenset({"set_value"})),
        "n3": Node("n3", "textbox", "Endereço", actions=frozenset({"set_value"})),
    })
    request = 'Nome: "Ana", Email: "ana@example.com", ENDERECO: "São Paulo"'
    assert slots_for(request, graph) == (
        "Nome: {v1}, Email: {v2}, ENDERECO: {v3}",
        {"v1": "Ana", "v2": "ana@example.com", "v3": "São Paulo"},
    )


def test_compact_slots_prefer_editable_label_over_action_verb():
    graph = UIGraph({
        "n1": Node("n1", "textbox", "Marca", actions=frozenset({"set_value"})),
        "n2": Node("n2", "checkbox", "Marque", actions=frozenset({"toggle"})),
    })
    assert slots_for('Marca: "Toyota", Marque: "Seguro"', graph) == (
        'Marca: {v1}, Marque: "Seguro"', {"v1": "Toyota"},
    )
    assert slots_for('Marca: "Toyota"') == ('Marca: "Toyota"', {})


def test_bare_value_uses_first_separator_and_preserves_following_action():
    assert slots_for("preencha Nome com Ana com acento") == (
        "preencha Nome com {v1}", {"v1": "Ana com acento"})
    assert slots_for("preencha Nome com Ana e clique em Próximo") == (
        "preencha Nome com {v1} e clique em Próximo", {"v1": "Ana"})
    assert slots_for('preencha Nome com Ana, e em seguida clique em "Próximo"') == (
        'preencha Nome com {v1}, e em seguida clique em "Próximo"', {"v1": "Ana"})


@pytest.mark.parametrize(("extra_args", "expected_count"), [([], 5440), (["--count", "0"], 0)])
def test_l10_cli_defaults_to_full_mix(tmp_path, monkeypatch, extra_args, expected_count):
    calls = []
    monkeypatch.setattr(fly_data, "generate", lambda directory, **kwargs: calls.append((directory, kwargs)))
    monkeypatch.setattr(sys, "argv", ["fly_data", "--output", str(tmp_path), "--curriculum", "l10", *extra_args])
    fly_data.main()
    assert len(calls) == 1
    assert calls[0][0] == tmp_path
    assert calls[0][1]["count"] == expected_count
    assert calls[0][1]["curriculum"] == "l10"


def test_l10_copies_values_in_request_order_and_keeps_architect_held_out(tmp_path, monkeypatch):
    html = FORM.read_text(encoding="utf-8")
    fixed = {(request, html) for _, request, _, _ in policy_cases()}
    for _, request, expected, _ in l10_cases():
        assert list(slots_for(request)[1].values()) == [value for op, _, value in expected if op == "set"]
    assert slots_for('digite São  Paulo no campo Nome') == (
        "digite {v1} no campo Nome", {"v1": "São  Paulo"})
    assert slots_for('coloque "A" no Nome e clique em "Enviar"')[1] == {"v1": "A"}
    monkeypatch.setattr(fly_data, "L9_REPLAY_END", 4)
    monkeypatch.setattr(fly_data, "L9_TARGET_END", 8)
    monkeypatch.setattr(fly_data, "L9_MIX_END", 10)
    baseline = tmp_path / "l9"
    generate(baseline, count=10, calibration_count=0, test_count=0, curriculum="l9")
    generate(tmp_path, count=10 + 2 * len(L10_MODES), calibration_count=0, test_count=0, curriculum="l10")
    rows = [json.loads(line) for line in (tmp_path / "train.jsonl").read_text().splitlines()]
    assert fixed.isdisjoint((row["request"], row.get("html")) for row in rows)
    assert rows[:10] == [json.loads(line) for line in (baseline / "train.jsonl").read_text().splitlines()]
    assert tuple(row["mode"] for row in rows[10:]) == L10_MODES * 2
    assert all(row["task"] == "policy" for row in rows[10:])


def test_l10_architect_requires_message_and_keeps_checked_consent(server):
    client, _, responses = server
    send = 'toggle checkbox "Aceito os termos" on\ninvoke button "Enviar"'
    responses.extend([
        (200, send, "stop"),
        (200, 'focus textbox "Mensagem"\ntype "{v1}"\n' + send, "stop"),
        (200, 'toggle checkbox "Aceito os termos" off', "stop"),
        (200, 'toggle checkbox "Aceito os termos" on', "stop"),
    ])
    cases = {case[0]: case for case in l10_cases()}
    with SyntheticDesktop.launch() as desktop:
        policy = HoloPolicy(client)
        html = FORM.read_text(encoding="utf-8")
        for case in ("second_page_message_send", "keep_checked"):
            wrong, correct = [evaluate_policy(policy, desktop, html, cases[case]) for _ in range(2)]
            assert not wrong["passed"]
            assert correct["verifier"] and correct["all_steps"] and correct["passed"]


def test_architect_requires_explicit_checkbox_toggle(server):
    client, _, responses = server
    responses.extend([
        (200, 'invoke checkbox "Aceito os termos"', "stop"),
        (200, 'toggle checkbox "Aceito os termos" off', "stop"),
    ])
    case = next(case for case in policy_cases() if case[0] == "toggle_off")
    with SyntheticDesktop.launch() as desktop:
        policy = HoloPolicy(client)
        html = FORM.read_text(encoding="utf-8")
        implicit, explicit = [evaluate_policy(policy, desktop, html, case) for _ in range(2)]
    assert implicit["after"] == explicit["after"]
    assert not implicit["all_steps"] and not implicit["passed"]
    assert explicit["all_steps"] and explicit["passed"]


def test_architect_suite_distinguishes_completion_missed_steps_and_wrong_targets(server):
    client, _, responses = server
    cases = {case[0]: case for case in reversed(list(policy_cases()))}
    html = FORM.read_text(encoding="utf-8")
    responses.extend([
        (200, 'set textbox "Nome" = "{v1}"\nset textbox "E-mail" = "{v2}"\ninvoke button "Próximo"', "stop"),
        (200, 'set textbox "Nome" = "{v2}"\ninvoke button "Próximo"', "stop"),
        (200, 'toggle checkbox "Aceito os termos" on', "stop"),
        (200, '-- abstain', "stop"),
        (200, 'invoke button "Próximo"', "stop"),
    ])
    with SyntheticDesktop.launch() as desktop:
        policy = HoloPolicy(client)
        good, wrong, omitted, absent, neighbor = [
            evaluate_policy(policy, desktop, html, cases[name]) for name in (
                "multi_fill_next", "multi_fill_next", "check_then_send", "missing_message", "missing_send")]
        desktop.page.set_content(html)
        circle = desktop.page.locator("#cv").bounding_box()
        point = json.dumps({"x": round((circle["x"] + 30) * 1000 / 1024),
                            "y": round((circle["y"] + 30) * 1000 / 768)})
        responses.extend([(200, point, "stop")] * 4 + [(200, "null", "stop")] * 3)
        visual = list(evaluate_visual(HoloGrounder(client), desktop, html))
    assert good["passed"] and good["all_steps"] and good["verifier"]
    assert wrong["verifier"] and not wrong["passed"] and not wrong["all_steps"]
    assert omitted["verifier"] and not omitted["passed"] and not omitted["all_steps"]
    assert absent["abstained"] and absent["passed"]
    assert neighbor["verifier"] and not neighbor["passed"] and not neighbor["abstained"]
    assert summarize([good, wrong, omitted, absent, neighbor], visual)["L2v"]["gate"]
    assert sum(row["null"] and row["present"] for row in visual) == 1


def test_architect_type_after_set_uses_the_filled_field():
    with SyntheticDesktop.launch() as desktop:
        desktop.page.set_content(FORM.read_text(encoding="utf-8"))
        desktop.page.locator("#nome").focus()
        graph = desktop.snapshot()
        program = loads_program('set textbox "E-mail" = "A"\ntype "B"')
        assert proposed_actions(program, graph, {}) == [
            ("set", "email", "A"), ("set", "email", "B"),
        ]


def test_architect_counts_independent_fills_in_either_order(server):
    client, _, responses = server
    responses.append((200, 'set textbox "Nome" = "{v2}"\nset textbox "E-mail" = "{v1}"', "stop"))
    case = next(case for case in policy_cases() if case[0] == "reversed_fields")
    html = FORM.read_text(encoding="utf-8")
    with SyntheticDesktop.launch() as desktop:
        row = evaluate_policy(HoloPolicy(client), desktop, html, case)
    assert row["all_steps"] and row["verifier"] and row["passed"]


def test_architect_requires_consent_before_send(server):
    client, _, responses = server
    check = 'toggle checkbox "Aceito os termos" on'
    send = 'invoke button "Enviar"'
    responses.extend([(200, f"{send}\n{check}", "stop"), (200, f"{check}\n{send}", "stop")])
    case = next(case for case in policy_cases() if case[0] == "check_then_send")
    html = FORM.read_text(encoding="utf-8")
    with SyntheticDesktop.launch() as desktop:
        policy = HoloPolicy(client)
        early, ordered = [evaluate_policy(policy, desktop, html, case) for _ in range(2)]
    assert early["after"] == ordered["after"]
    assert early["verifier"] and not early["all_steps"] and not early["passed"]
    assert ordered["verifier"] and ordered["all_steps"] and ordered["passed"]


def test_architect_resolves_focused_invoke_after_focus_step(server):
    client, _, responses = server
    responses.append((200, 'toggle checkbox "Aceito os termos" on\nfocus button "Enviar"\ninvoke focused', "stop"))
    case = next(case for case in policy_cases() if case[0] == "check_then_send")
    with SyntheticDesktop.launch() as desktop:
        row = evaluate_policy(HoloPolicy(client), desktop, FORM.read_text(encoding="utf-8"), case)
    assert row["verifier"] and row["all_steps"] and row["passed"]


def test_synthetic_fill_keeps_assignment_syntax_inside_literal(monkeypatch):
    literal = 'alpha and Other with "beta"'
    monkeypatch.setattr(fly_data, "_literal", lambda rng, lang: literal)
    graph = UIGraph({
        "n1": Node("n1", "textbox", "Message", actions=frozenset({"set_value"}), automation_id="message"),
        "n2": Node("n2", "textbox", "Other", actions=frozenset({"set_value"})),
    })
    row = fly_data._policy(random.Random(1), graph, "literal", "en", "", "", None)
    assert row["target"] == 'set @n1 = "{v1}"'
    assert slots_for(row["request"])[1] == {"v1": literal}
    proposal = RuleLayer().propose(Request(row["request"]), graph)
    assert proposal and len(proposal.program.steps) == 1 and proposal.env == {"v1": literal}


def test_coloque_binds_value_without_masking_quoted_field():
    assert slots_for('coloque "Olá, 東京 😀" em "E-mail"') == (
        'coloque {v1} em "E-mail"', {"v1": "Olá, 東京 😀"},
    )


def test_literal_markers_do_not_match_inside_quoted_text():
    assert slots_for('Preencha Nome com "digite: texto"') == (
        "Preencha Nome com {v1}", {"v1": "digite: texto"})
    assert slots_for('Preencha Nome com "Ana", depois digite: 東京 😀 ') == (
        "Preencha Nome com {v1}, depois digite: {v2}", {"v1": "Ana", "v2": "東京 😀 "})


def test_quoted_control_names_remain_visible_to_the_policy():
    assert slots_for('Clique em "Salvar"') == ('Clique em "Salvar"', {})
    assert slots_for('Clique em "Cancelar"') == ('Clique em "Cancelar"', {})
    assert slots_for('Preencha "Nome" com "Ana"') == ('Preencha "Nome" com {v1}', {"v1": "Ana"})


@pytest.mark.parametrize(("request_text", "field", "value"), [
    ('Focus Message and write "Hello"', "Message", "Hello"),
    ('Foque Mensagem e escreva "Olá"', "Mensagem", "Olá"),
])
def test_multistep_write_binds_quoted_text(server, tmp_path, request_text, field, value):
    client, received, responses = server
    responses.append((200, f'focus textbox "{field}"\ntype "{{v1}}"', "stop"))
    with BrowserPlatform.launch() as desktop:
        desktop.page.set_content(f'<textarea aria-label="{field}"></textarea>')
        kernel = Kernel(desktop, ScriptedIO(), policy=HoloPolicy(client, Calibration((0.9,))),
                        store=SkillStore(tmp_path))
        result = kernel.command(request_text)
        assert result.ok and result.layer == "L2"
        assert desktop.page.locator("textarea").input_value() == value
    payload = received[0][1]
    assert json.loads(payload["messages"][1]["content"])["request"] == request_text.rsplit('"', 2)[0] + "{v1}"
    assert 'slot ::=' in payload["grammar"]


def test_calibration_counts_false_positives_on_missing_targets():
    rows = [
        {"task": "policy", "steps": 1, "typing": False, "passed": True, "score": 0.9, "parsed": True},
        {"task": "policy", "steps": 0, "passed": False, "score": 0.9, "parsed": True},
        {"task": "policy", "steps": 0, "passed": True, "score": None, "parsed": True},
        {"task": "ground", "present": True, "passed": True, "score": 0.9, "returned_null": False},
        {"task": "ground", "present": False, "passed": False, "score": 0.9, "declined_absent": False},
        {"task": "ground", "present": False, "passed": False, "score": None, "declined_absent": True},
    ]
    for row in rows:
        row["latency_ms"] = 1
    policy_cal, ground_cal = rates(rows, "policy"), rates(rows, "ground")
    assert policy_cal.rates[-1] == ground_cal.rates[-1] == 0.5
    report = summary(rows, policy_cal, ground_cal)
    assert report["L2v"]["present_null_rate"] == 0
    assert report["L2v"]["gate"] is False
    for layer in ("L2", "L2v"):
        entry = report[layer]["calibration_curve"][5]
        assert (entry["count"], entry["confidence"], entry["pass_rate"]) == (2, 0.5, 0.5)


def test_l2v1_visual_only_splits(tmp_path):
    generate(tmp_path, count=48, calibration_count=12, test_count=16, curriculum="l2v1")
    fixed = FORM.read_text(encoding="utf-8")
    for split, count in (("train", 48), ("calibration", 12), ("test", 16)):
        rows = [json.loads(line) for line in (tmp_path / f"{split}.jsonl").read_text().splitlines()]
        assert len(rows) == count
        assert {row["mode"] for row in rows} == {"visual_board", "visual_control"}
        assert {row["task"] for row in rows} == {"ground"}
        assert {row["target"] == "null" for row in rows} == {True, False}
        for row in rows:
            assert row["html"] != fixed and (tmp_path / row["image"]).is_file()
            target = json.loads(row["target"])
            assert row["target"] == json.dumps(target, separators=(",", ":"))
            if target is not None:
                assert list(target) == ["x", "y"]
                assert all(type(v) is int and 0 <= v <= 1000 for v in target.values())
                x, y = (target[key] * dim // 1000 for key, dim in zip(("x", "y"), row["size"]))
                left, top, right, bottom = row["bbox"]
                assert left <= x < right and top <= y < bottom


@pytest.mark.parametrize(("profile", "count"), [("l2v1", 400), ("l2v2", 96)])
def test_embedded_visual_board_shapes_do_not_overlap(tmp_path, profile, count):
    generate(tmp_path, count=0, calibration_count=0, test_count=count, curriculum=profile)
    rows = [json.loads(line) for line in (tmp_path / "test.jsonl").read_text().splitlines()]
    assert len(rows) == count
    if profile == "l2v2":
        assert set(map(tuple, (row["viewport"] for row in rows))) - set(fly_data.VISUAL_VIEWPORTS)
        assert {row["task"] for row in rows} == {"ground"}
        assert any(row["target"] == "null" for row in rows)
        assert all(row["target"] == json.dumps(json.loads(row["target"]), separators=(",", ":")) for row in rows)
    for row in rows:
        if row["mode"] != "visual_board":
            continue
        boxes = [tuple(map(int, match)) for match in re.findall(
            r"left:(\d+)px;top:(\d+)px;width:(\d+)px;height:(\d+)px;", row["html"])]
        assert len(boxes) >= 3
        for i, (x, y, w, h) in enumerate(boxes):
            for xx, yy, ww, hh in boxes[i + 1:]:
                assert x + w <= xx or xx + ww <= x or y + h <= yy or yy + hh <= y


def test_visual_control_canvas_fits_narrow_label(tmp_path, monkeypatch):
    set_content = Page.set_content

    def record_text(page, html, **kwargs):
        return set_content(page, html + """<script>
        const fillText = CanvasRenderingContext2D.prototype.fillText;
        CanvasRenderingContext2D.prototype.fillText = function(text, x, y, maxWidth) {
            this.canvas.dataset.labelWidth = this.measureText(text).width;
            this.canvas.dataset.drawWidth = maxWidth ?? this.measureText(text).width;
            fillText.apply(this, arguments);
        };
        </script>""", **kwargs)

    monkeypatch.setattr(Page, "set_content", record_text)
    screenshot = BrowserPlatform.screenshot

    def check_canvas(platform):
        canvas = platform.page.locator("canvas#target")
        if canvas.count() and canvas.evaluate("(el) => Number(el.dataset.labelWidth) > el.width"):
            assert canvas.evaluate("(el) => Number(el.dataset.drawWidth) < el.width")
            narrow_canvases.append(canvas.evaluate("(el) => el.width"))
        return screenshot(platform)

    narrow_canvases = []
    monkeypatch.setattr(BrowserPlatform, "screenshot", check_canvas)
    generate(tmp_path, count=0, calibration_count=0, test_count=31, curriculum="l2v1")
    assert narrow_canvases


def test_native_grammar_200_samples(tmp_path):
    model_path = os.getenv("FLYBOARD_GRAMMAR_GGUF")
    if not model_path:
        pytest.skip("set FLYBOARD_GRAMMAR_GGUF to run 200 native constrained samples")
    llama = pytest.importorskip("llama_cpp")
    model = llama.Llama(model_path=model_path, n_ctx=256, n_batch=64, n_threads=1, verbose=False)
    native = llama.llama_cpp

    def accepts(grammar, text):
        sampler = native.llama_sampler_init_grammar(model._model.vocab, grammar.encode(), b"root")
        assert sampler
        start = model.token_bos()
        tokens = model.tokenize(b"\n" + text.encode(), add_bos=False)
        prefix = b""
        while prefix != b" \n":
            prefix += model.detokenize([tokens.pop(0)], prev_tokens=[start])
        try:
            for token in [*tokens, model.token_eos()]:
                datum = native.llama_token_data(token, 0, 0)
                candidates = native.llama_token_data_array(ctypes.pointer(datum), 1, -1, False)
                native.llama_sampler_apply(sampler, ctypes.byref(candidates))
                if not math.isfinite(datum.logit):
                    return False
                native.llama_sampler_accept(sampler, token)
            return True
        finally:
            native.llama_sampler_free(sampler)

    for i in range(200):
        ref = f"n{i}"
        examples = (
            f"invoke @{ref}",
            f'focus @{ref}\ntype "{{v1}}"',
            f'toggle @{ref} on => state @{ref} checked\nscroll @{ref} down\nwait => changed',
            f'set @{ref} = "{{v1}}"\ninvoke button "São Paulo"\nkey "Enter"\nwait => changed within {i}ms',
            '-- abstain',
        )
        candidate = examples[i % len(examples)]
        grammar = fly_grammar([ref], ["v1"] if i % 5 in {1, 3} else [])
        assert accepts(grammar, candidate), candidate
        assert len(loads_program(candidate).steps) <= 4
        assert not accepts(grammar, f'type "{i}"')
    assert accepts(POINT_GRAMMAR, '{"x":0,"y":1000}')
    assert accepts(POINT_GRAMMAR, "null")
    assert not accepts(POINT_GRAMMAR, '{"x":-1,"y":500}')
    generate(tmp_path, count=16, calibration_count=4, test_count=4, curriculum="l2v1")
    for split in ("train", "calibration", "test"):
        for line in (tmp_path / f"{split}.jsonl").read_text().splitlines():
            assert accepts(POINT_GRAMMAR, json.loads(line)["target"])
