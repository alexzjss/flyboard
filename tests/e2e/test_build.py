from flyboard import config
from flyboard.app.build import ABSENT, DOUBLE, PAGE, demo


def test_demo_d1_to_d4_runs_without_model_servers_and_labels_every_part():
    rows = demo(url=str(PAGE), llama_port=1)  # a local path, as --url takes; nothing listens on the port
    assert [row["cenario"][:2] for row in rows] == ["D1", "D2", "D3", "D4"]
    assert all(row["ok"] for row in rows), rows
    assert rows[0]["texto"].endswith("😀") and DOUBLE in rows[0]["pecas"]
    assert rows[1]["confirmacoes"] == 1 and rows[2]["camada"] == "L0/L0/L0"
    assert rows[3]["camada"] == "L2v" and DOUBLE in rows[3]["pecas"] and ABSENT not in rows[3]["pecas"]


def test_keys_avoid_modifiers_and_ports_are_distinct():
    keys = [*config.PUSH_TO_TALK, config.CONFIRM_YES, config.CONFIRM_NO, config.STOP]
    assert len(set(keys)) == 6 and not any("+" in key for key in keys)
    assert config.LLAMA_PORT != config.WHISPER_PORT
