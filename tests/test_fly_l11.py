import json
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest

from eval.fly_l11 import compare_l9, fraction, next_step_metrics, score_turn
from flyboard.core.graph import Node, UIGraph
from flyboard.dsl import loads_program
from flyboard.models.llama import Completion, ModelError
from flyboard.router.next_step import (
    NEXT_STEP_SYSTEM,
    AppContext,
    NextDecision,
    Trajectories,
    _validated,
    next_step_prompt,
)
from train.fly_l11_data import DEFAULT_COUNTS, generate
from train.fly_l11_ingest import context_from_json, ingest
from train import fly_l11_kaggle


def test_frozen_splits_have_real_contexts_and_only_executable_supervision():
    processes, literals = {}, {}
    for split, count in DEFAULT_COUNTS.items():
        episodes = defaultdict(list)
        processes[split], literals[split] = set(), set()
        for row in generate(split, count):
            episodes[row["episode"]].append(row)
        assert len(episodes) == count
        assert {"ask", "done"} == {rows[-1]["target"] for rows in episodes.values()}
        for rows in episodes.values():
            assert len({row["prompt"] for row in rows}) == len(rows)
            history = []
            for turn, row in enumerate(rows):
                data = json.loads(row["prompt"])
                app = data["app"]
                context = context_from_json(app)
                assert row["turn"] == turn
                assert context.completed == tuple(history)
                assert row["prompt"] == next_step_prompt(data["request"], context)
                assert len(context.encode().encode()) <= 3600
                processes[split].add(context.process)
                if row["target"] in {"ask", "done"}:
                    assert turn == len(rows) - 1
                    if row["target"] == "done":
                        assert turn > 0 and any("selected" in node[4] for node in context.nodes)
                    continue
                step, = loads_program(row["target"]).steps
                graph = UIGraph({ref: Node(ref, role, name, actions=frozenset(actions), states=frozenset(states))
                                 for ref, role, name, actions, states in context.nodes}, focus_id=context.focused)
                history.append(step.op + (f" @{step.selector.ref}" if step.selector else ""))
                if step.op in {"set", "type"}:
                    literals[split].add(step.text)
                    assert step.text in data["request"]
                    decision = NextDecision("step", replace(step, text="{v1}"), {"v1": step.text})
                else:
                    decision = NextDecision("step", step)
                assert _validated(decision, data["request"], context, graph) is not None
    assert processes["test"] - processes["train"] == {"firefox.exe"}
    assert not literals["train"] & (literals["val"] | literals["test"])
    assert list(generate("test", 12)) == list(generate("test", 12))


def test_ingest_reads_native_logger_without_inventing_private_training_fields(tmp_path):
    path, review = tmp_path / "trajectory.jsonl", tmp_path / "approved.jsonl"
    logger = Trajectories(path)
    context = AppContext("spot.exe", "Synthetic", "a", (("a", "textbox", "Find", ("focus",), ("editable",)),))
    typed, = loads_program('type "{v1}"').steps
    logger.write("run1", context, typed, "", True)
    done = replace(context, completed=("type",))
    logger.write("run1", done, None, "done", True, terminal=True)
    logger.write("run2", context, typed, "stalled", False)
    logger.write("run2", context, None, "stalled", False, terminal=True)
    rows, counts = ingest(path)
    assert not rows and counts == {"ask": 0, "done": 1, "episodes": 2, "records": 4,
                                   "terminal": 2, "trainable": 0, "verified": 2}
    literal = 'Search for "Café  do Sul"'
    annotations = [
        {"run": "run1", "turn": 0, "app": json.loads(context.encode()), "request": literal,
         "target": 'type "Café  do Sul"'},
        {"run": "run1", "turn": 1, "app": json.loads(done.encode()), "request": literal, "target": "done"},
    ]
    review.write_text("\n".join(map(json.dumps, annotations)), encoding="utf-8")
    rows, counts = ingest(path, review)
    assert counts["trainable"] == 2
    assert [row["target"] for row in rows] == ['type "Café  do Sul"', "done"]
    assert {row["source"] for row in rows} == {"ingested"}
    annotations[0]["target"] = 'type "Café do Sul"'
    review.write_text("\n".join(map(json.dumps, annotations)), encoding="utf-8")
    with pytest.raises(ValueError, match="rejected by the loop"):
        ingest(path, review)


@pytest.mark.parametrize(("response", "correct"), [
    (Completion("ask", None, True), True),
    (Completion("ask", None, False), False),
    (ModelError(), False),
])
def test_abstention_does_not_count_error_fallback(response, correct):
    class Backend:
        def complete(self, system, prompt, **kwargs):
            assert system == NEXT_STEP_SYSTEM
            assert prompt == row["prompt"]
            assert kwargs["max_tokens"] == 96
            if isinstance(response, Exception):
                raise response
            return response

    row = next(row for row in generate("test", 120) if row["target"] == "ask")
    result = score_turn(Backend(), row)
    assert result["correct"] is correct
    summary = next_step_metrics([result])
    assert summary["gates"]["absent_ask"]["passed"] is correct
    assert not summary["passed"]


def test_l9_gate_no_regression_and_existing_four_step_floor():
    l9 = {"parse": fraction([True, True]), "steps_4": fraction([True] * 39 + [False])}
    l11 = {"parse": fraction([False, True]), "steps_4": fraction([True] * 39 + [False])}
    result = compare_l9(l9, l11)
    assert not result["passed"]
    assert not any(gate["passed"] for gate in result["gates"].values())
    assert compare_l9(l9, {**l9, "steps_4": fraction([True] * 40)})["passed"]


def test_notebook_uses_l9_adapter_and_compiles():
    notebook = json.loads((Path(__file__).resolve().parents[1] / "notebooks/kaggle_l11.ipynb").read_text())
    code = "\n".join("".join(cell["source"]) for cell in notebook["cells"] if cell["cell_type"] == "code")
    compile(code, "kaggle_l11.ipynb", "exec")
    assert "fly-sft.zip" in code and "--l9-archive" in code
    assert "l11-adapter.zip" in code and "--resume-export" in code
    assert fly_l11_kaggle.L9_KERNEL.endswith("/flyboard-l9-fly-sft")


@pytest.mark.parametrize("extracted", [False, True])
def test_resume_preserves_adapter_and_regenerates_frozen_eval_inputs(tmp_path, monkeypatch, extracted):
    archive = tmp_path / ("l11-adapter" if extracted else "l11-adapter.zip")
    if extracted:
        archive.mkdir()
        (archive / "adapter_config.json").write_text("{}")
    else:
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("adapter_config.json", "{}")
    output, work = tmp_path / "output", tmp_path / "work"
    output.mkdir()
    work.mkdir()
    calls = []
    monkeypatch.setattr(fly_l11_kaggle, "module", lambda *args: calls.append(args))
    adapter, data, regression = fly_l11_kaggle.resume(work, output, archive)
    assert (adapter / "adapter_config.json").read_text() == "{}"
    with ZipFile(output / "l11-adapter.zip") as bundle:
        assert bundle.read("adapter_config.json") == b"{}"
    assert regression == work / "l9/test.jsonl"
    assert calls[-1][-6:] == ("--count", "0", "--calibration-count", "0", "--test-count", "320")
    for split in ("val", "test"):
        rows = [json.loads(line) for line in (data / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()]
        assert rows == list(generate(split, DEFAULT_COUNTS[split]))


@pytest.mark.parametrize("offloaded", [0, 25])
def test_server_requires_actual_cuda_offload(tmp_path, monkeypatch, offloaded):
    proc, health = MagicMock(), MagicMock()
    proc.poll.return_value = None
    health.__enter__.return_value.status = 200
    monkeypatch.setattr(fly_l11_kaggle.urllib.request, "urlopen", lambda *a, **kw: health)

    def launch(args, *, stdout, **kwargs):
        assert args[args.index("--device") + 1] == "CUDA0"
        assert args[args.index("-lv") + 1] == "4"
        stdout.write(f"load_tensors: offloaded {offloaded}/25 layers to GPU\n")
        stdout.flush()
        return proc

    monkeypatch.setattr(fly_l11_kaggle.subprocess, "Popen", launch)
    server = fly_l11_kaggle.server("llama-server", tmp_path, "model.gguf", tmp_path / "server.log")
    if offloaded:
        with server:
            proc.terminate.assert_not_called()
    else:
        with pytest.raises(RuntimeError, match="no CUDA offload"), server:
            pass
    proc.terminate.assert_called_once()
