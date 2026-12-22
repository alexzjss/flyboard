import json
import sys

import pytest

from flyboard.bench import (
    aggregate_journal,
    browser_desktop,
    format_report,
    main,
    run_benchmark,
    run_scenarios,
)
from flyboard.core.graph import Node
from flyboard.core.safety import Cancelled, CancelToken
from flyboard.journal import Journal
from scripts import run_demo


def test_d1_to_d4_browser_and_journal(tmp_path, capsys):
    path = tmp_path / "journal.jsonl"
    approved = []
    with browser_desktop() as platform:
        outcomes = run_scenarios(platform, Journal(path), on_scenario=run_demo._show,
                                 confirm=lambda prompt: approved.append(prompt) or True)
    assert list(outcomes) == ["D1", "D2", "D3", "D4"]
    assert [outcome.layer for outcome in outcomes.values()] == ["direct", "L2", "L0", "L2v"]
    assert outcomes["D2"].compiled and outcomes["D2"].skill == outcomes["D3"].skill
    assert not outcomes["D1"].attempts and not any(a.layer == "L2" for a in outcomes["D3"].attempts)
    assert outcomes["D4"].traces[0].method == "pixel" and not outcomes["D4"].traces[0].verified
    assert not outcomes["D4"].ok and outcomes["D4"].reason == "unverified"
    output = capsys.readouterr().out.splitlines()
    assert " | verificado (input)" in next(line for line in output if line.startswith("D1 |"))
    assert next(line for line in output if line.startswith("D4 |")).endswith(" | não verificado")
    assert len(approved) == 2 and all("Enviar" in prompt for prompt in approved)
    assert all(row["count"] == 1 and row["ok_rate"] == (layer != "L2v")
               for layer, row in aggregate_journal(path).items())


def test_declining_d2_never_sends(tmp_path):
    path = tmp_path / "journal.jsonl"
    with browser_desktop() as platform:
        with pytest.raises(RuntimeError, match="D2"):
            run_scenarios(platform, Journal(path), confirm=lambda _: False)
        assert all(not node.name.startswith("Enviado:") for node in platform.snapshot())
    report = aggregate_journal(path)
    assert report["L2"]["ok_rate"] == 0
    assert "L0" not in report


def test_demo_reopens_fixture_for_each_scenario(tmp_path):
    opened = []
    with browser_desktop() as platform:
        def open_page(url):
            opened.append(url)
            platform.open(url)

        outcomes = run_scenarios(platform, Journal(tmp_path / "journal.jsonl"),
                                 open_page=open_page, dictation_text="Ditado de uma linha: 東京 😀")
    assert len(opened) == 4 and len(set(opened)) == 1
    assert all(outcome.ok == (name != "D4") for name, outcome in outcomes.items())


def test_native_demo_waits_for_its_edge_window(monkeypatch, capsys):
    title = "Flyboard Demo · 12345678"
    url = "file:///form.html"
    titles = iter(["Cadastro - Microsoft Edge", "Explorador", title, title])
    calls = []

    class Page:
        def goto(self, target):
            calls.append(target)

        def evaluate(self, expression, value):
            assert "document.title" in expression
            calls.append(value)

        def bring_to_front(self):
            calls.append("bring_to_front")

    class Platform:
        def snapshot(self):
            calls.append("snapshot")
            return [Node("name", "textbox", "Nome")]

    def foreground_title():
        assert calls[:3] == [url, title, "bring_to_front"]
        result = next(titles)
        calls.append(result)
        return result

    monkeypatch.setattr(run_demo, "_foreground_title", foreground_title)
    monkeypatch.setattr(run_demo, "_activate_demo_window", lambda target: calls.append(target) or True)
    run_demo._open_edge_form(Page(), Platform(), CancelToken(), url, title)

    assert calls[3:] == ["Cadastro - Microsoft Edge", title, "Explorador", title, "snapshot", title]
    assert title in capsys.readouterr().out


def test_demo_stop_between_requests_preserves_the_shared_token(tmp_path):
    cancel = CancelToken()
    path = tmp_path / "journal.jsonl"
    with browser_desktop() as platform, pytest.raises(Cancelled):
        run_scenarios(platform, Journal(path), cancel=cancel, on_scenario=lambda *_: cancel.cancel())
    assert cancel.cancelled and list(aggregate_journal(path)) == ["direct"]


def test_aggregate_empty_and_failed_rows(tmp_path):
    journal = tmp_path / "empty.jsonl"
    journal.write_text("\n", encoding="utf-8")
    assert aggregate_journal(journal) == {}
    journal.write_text("\n".join(json.dumps({"layer": "", "ms": n, "ok": n != 19})
                                 for n in range(1, 21)), encoding="utf-8")
    assert aggregate_journal(journal) == {
        "L4": {"count": 20, "p50_ms": 10.5, "p95_ms": 19, "max_ms": 20, "ok_rate": 0.95},
    }


def test_benchmark_comparison_and_report():
    report = run_benchmark(runs=2, per_step_model_ms=15)
    assert all(row["count"] == 2 for row in report["layers"].values())
    assert all(0 <= row["p50_ms"] <= row["p95_ms"] <= row["max_ms"] for row in report["layers"].values())
    for key, calls in (("baseline", 3), ("first_run", 1), ("replay", 0)):
        row = report["comparison"][key]
        assert row["model_calls"] == calls
        assert row["simulated_p50_ms"] == pytest.approx(row["measured_p50_ms"] + calls * 15)
    markdown = format_report(report)
    assert "Chromium headless" in markdown and "estilo PR #1" in markdown and "p50 simulado" in markdown


@pytest.mark.parametrize(("runs", "model_ms"), [(0, 600), (1, -1), (1, float("nan"))])
def test_benchmark_rejects_invalid_options(runs, model_ms):
    with pytest.raises(ValueError):
        run_benchmark(runs, model_ms)


def test_benchmark_cli_saves_json(tmp_path, monkeypatch, capsys):
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["flyboard.bench", "--runs", "1", "--json", "--out", str(report)])
    main()
    assert json.loads(capsys.readouterr().out) == json.loads(report.read_text(encoding="utf-8"))
