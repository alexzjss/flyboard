import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from flyboard import config
from flyboard.app import __main__ as app_cli
from flyboard.app.build import ABSENT, CALIBRATIONS, DOUBLE, PAGE, _models, demo


@pytest.mark.parametrize("override", [None, Path("custom.json")])
def test_app_cli_passes_server_and_calibration_options(monkeypatch, override):
    argv = ["flyboard.app", "--llama-port", "9091", "--vision-port", "9092", "--single-server", "--no-gui"]
    if override is not None:
        argv += ["--calibration", str(override)]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: False))
    monkeypatch.setattr(app_cli, "FlyboardApp", Mock())
    monkeypatch.setattr(app_cli, "PynputHotkeyBackend", Mock())
    build = Mock()
    monkeypatch.setattr(app_cli, "build", build)

    app_cli.main()
    factory = app_cli.FlyboardApp.call_args.args[0]
    factory(Mock(), Mock())
    options = build.call_args.kwargs
    assert (options["llama_port"], options["vision_port"]) == (9091, 9092)
    assert options["single_server"] and options["calibration"] == override


def test_demo_d1_to_d4_runs_without_model_servers_and_labels_every_part():
    rows = demo(url=str(PAGE), llama_port=1)  # a local path, as --url takes; nothing listens on the port
    assert [row["cenario"][:2] for row in rows] == ["D1", "D2", "D3", "D4"]
    assert all(row["ok"] for row in rows), rows
    assert rows[0]["texto"].endswith("😀") and DOUBLE in rows[0]["pecas"]
    assert rows[1]["confirmacoes"] == 1 and rows[2]["camada"] == "L0/L0/L0"
    assert rows[3]["camada"] == "L2v" and DOUBLE in rows[3]["pecas"] and ABSENT not in rows[3]["pecas"]
    assert rows[3]["verificado"] and rows[3]["confirmacoes"] == 1 and not rows[3]["compilada"]
    assert not rows[3]["verificado_executor"] and rows[3]["motivo"] == "unverified"


def test_default_models_use_separate_merged_servers(monkeypatch):
    ports = []

    def ready(port, *, single_server=False):
        assert not single_server
        ports.append(port)
        return True

    monkeypatch.setattr("flyboard.app.build._llama_up", ready)
    models = _models(config.LLAMA_PORT, None, True)
    policy, grounder = models["policy"], models["grounder"]
    assert ports == [config.LLAMA_PORT, config.VISION_PORT]
    assert (policy.client.port, grounder.client.port) == tuple(ports)
    assert policy.client.lora_id is None and grounder.client.lora_id is None
    assert policy.calibration.estimate(0.95) == 1
    assert grounder.calibration.estimate(0.75) == 0
    profile = "holo-fly-l9-q4_k_m-calibration.json"
    original = Path(__file__).resolve().parents[2] / "configs" / profile
    assert json.loads((CALIBRATIONS / profile).read_text()) == json.loads(original.read_text())


def test_single_server_opt_in_selects_adapters_per_request(monkeypatch):
    def ready(port, *, single_server=False):
        assert port == config.LLAMA_PORT and single_server
        return True

    monkeypatch.setattr("flyboard.app.build._llama_up", ready)
    models = _models(config.LLAMA_PORT, None, True, single_server=True)
    policy, grounder = models["policy"], models["grounder"]
    assert (policy.client.host, policy.client.port) == (grounder.client.host, grounder.client.port)
    assert (policy.client.lora_id, grounder.client.lora_id) == (0, 1)
    assert policy.calibration.estimate(0.95) == 0.93
    assert grounder.calibration.estimate(0.75) == 1


def test_keys_avoid_modifiers_and_ports_are_distinct():
    keys = [*config.PUSH_TO_TALK, config.CONFIRM_YES, config.CONFIRM_NO, config.STOP]
    assert len(set(keys)) == 6 and not any("+" in key for key in keys)
    assert config.LLAMA_PORT != config.WHISPER_PORT
    assert config.VISION_PORT not in {config.LLAMA_PORT, config.WHISPER_PORT}
