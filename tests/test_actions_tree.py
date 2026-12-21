import json

import pytest

from datagen.actions import FIELDS, native, parse_action, tool_schema
from datagen.reward import binary_reward
from datagen.tree import Node, normalize_box, serialize


@pytest.mark.parametrize("action", [
    {"action": "click", "x": 0, "y": 1000},
    {"action": "double_click", "x": 100, "y": 200},
    {"action": "right_click", "x": 100, "y": 200},
    {"action": "drag", "x": 312, "y": 9, "end_x": 999, "end_y": 700},
    {"action": "scroll", "x": 100, "y": 200, "direction": "down"},
    {"action": "hotkey", "keys": "Control+Enter"},
    {"action": "type", "text": "ação\nUnidade 42"},
    {"action": "type", "text": 'Olá, João!\n"Até amanhã." '},
    {"action": "ask_user", "question": "Qual pasta?"},
    {"action": "wait"}, {"action": "not_found"}, {"action": "done"},
])
def test_native_and_json_round_trip(action):
    assert parse_action(native(action)) == action
    assert parse_action(json.dumps(action)) == action
    assert {tool["function"]["name"] for tool in tool_schema()} == FIELDS.keys()


@pytest.mark.parametrize("bad", [
    '[]', '{"action":"click","x":true,"y":90}', '{"action":"click","x":1001,"y":90}',
    '{"action":"click","x":1,"x":2,"y":90}', '{"action":"done","bad":0}',
    '<tool_call><function=done></function></tool_call> suffix', '{"action":[]}',
])
def test_invalid_action(bad):
    with pytest.raises(ValueError):
        parse_action(bad)


def test_dom_reward():
    verifier = {"action": "click", "bbox": [5, 10, 15, 20]}
    assert binary_reward({"action": "click", "x": 5, "y": 20}, verifier) == 1
    assert binary_reward({"action": "click", "x": 5, "y": 21}, verifier) == 0
    assert binary_reward({"action": "not_found"}, verifier) == 0
    assert binary_reward({"action": "not_found"}, {"action": "not_found"}) == 1
    drag = {"action": "drag", "bbox": [10, 10, 20, 20], "end_bbox": [25, 25, 30, 30]}
    assert binary_reward({"action": "drag", "x": 11, "y": 11, "end_x": 30, "end_y": 30}, drag) == 1
    assert binary_reward({"action": "drag", "x": 11, "y": 11, "end_x": 24, "end_y": 30}, drag) == 0
    assert binary_reward({"action": "type", "text": "name"}, {"action": "type", "arguments": {"text": "other"}}) == 0


def test_literal_and_composed_rewards():
    literal = 'Olá, João!\n"Até amanhã." '
    exact = {"action": "type", "arguments": {"text": literal}}
    assert binary_reward(native({"action": "type", "text": literal}), exact) == 1
    assert binary_reward(native({"action": "type", "text": literal.strip()}), exact) == 0
    rule = {"action": "type", "composition": {
        "language": "pt", "slot": "amanhã", "min_words": 8, "max_words": 45, "max_chars": 300,
    }}
    assert binary_reward({"action": "type", "text": "Olá! Vamos reagendar a reunião para amanhã, por favor."}, rule) == 1
    for text in ("Olá!", "Let's reschedule the meeting to tomorrow. Thank you.",
                 "Olá! Vamos reagendar a reunião para sexta-feira, por favor.",
                 "Olá! Vamos reagendar a reunião para amanhã " + "por favor " * 40):
        assert binary_reward({"action": "type", "text": text}, rule) == 0


@pytest.mark.parametrize(("language", "slot", "text"), [
    ("en", "friday", "Hi, the meeting has been rescheduled to Friday. Thanks!"),
    ("en", "friday", "Hi, we are moving the meeting to Friday. Thanks!"),
    ("en", "friday", "Hello, we postponed the meeting to Friday. Thank you."),
    ("pt", "sexta(?: feira)?", "Olá, a reunião foi remarcada para sexta-feira. Até lá!"),
    ("pt", "sexta(?: feira)?", "Olá, remarquei a reunião para sexta-feira. Até lá!"),
    ("pt", "sexta(?: feira)?", "Olá, a reunião foi adiada para sexta-feira. Até lá!"),
    ("pt", "sexta(?: feira)?", "Olá, a reunião foi transferida para sexta-feira. Até lá!"),
    ("pt", "sexta(?: feira)?", "Olá, transferimos a reunião para sexta-feira. Obrigado pela compreensão."),
    ("pt", "sexta(?: feira)?", "Olá, a reunião mudou para sexta-feira. Até lá!"),
])
def test_compose_accepts_common_rescheduling_forms(language, slot, text):
    rule = {"action": "type", "composition": {
        "language": language, "slot": slot, "min_words": 8, "max_words": 45, "max_chars": 300,
    }}
    assert binary_reward({"action": "type", "text": text}, rule) == 1


@pytest.mark.parametrize(("language", "slot", "text"), [
    ("pt", "sexta", "Olá, a reunião de sexta foi cancelada. Obrigado pelo aviso."),
    ("pt", "sexta", "Olá, a reunião de sexta foi cancelada. A transferência do pagamento segue normal."),
    ("pt", "sexta", "Olá, a reunião de sexta segue normalmente. Obrigado pela transferência do pagamento."),
    ("pt", "sexta", "Olá, a reunião de sexta foi cancelada. Transferimos o pagamento para outra conta."),
    ("en", "friday", "Hi, the meeting on Friday was cancelled. We moved the payment to another account."),
])
def test_compose_rejects_cancellation_and_unrelated_transfer_nouns(language, slot, text):
    rule = {"action": "type", "composition": {
        "language": language, "slot": slot, "min_words": 8, "max_words": 45, "max_chars": 300,
    }}
    assert binary_reward({"action": "type", "text": text}, rule) == 0


def test_tree_delta_and_bounds():
    assert normalize_box((-3, 5, 120, 35), 100, 50) == (0, 100, 999, 699)
    before = Node("a", "textbox", "Título", (0, 0, 50, 50))
    after = Node("a", "textbox", "Título", before.bbox, focused=True, state="value=A")
    removed = Node("b", "button", "Cancel", before.bbox)
    added = Node("d", "dialog", "Renomear", before.bbox, parent="a")
    tree, delta = serialize([after, added], [before, removed])
    drop, change, add = delta.splitlines()
    assert drop == '- "b"'
    assert json.loads(change[2:])["focused"]
    assert json.loads(add[2:])["parent"] == "a"
    assert [json.loads(line)["name"] for line in tree.splitlines()] == ["Título", "Renomear"]
    assert serialize([after], [after])[1] == ""


@pytest.mark.parametrize(("point", "reward"), [
    ((101, 300), 0),
    ((100, 301), 0),
    ((101, 301), 1),
    ((199, 399), 1),
    ((200, 399), 0),
    ((199, 400), 0),
])
def test_normalized_box_rewards_only_points_inside_the_dom_rect(point, reward):
    bbox = normalize_box((10.03, 30.02, 20.0, 40.0), 100, 100)
    verifier = {"action": "click", "bbox": bbox}
    assert binary_reward({"action": "click", "x": point[0], "y": point[1]}, verifier) == reward
