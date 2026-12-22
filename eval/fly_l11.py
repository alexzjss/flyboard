"""Gate next-step predictions and compare the L9 text suites at matched quantization."""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path

from eval.fly_architect import FORM, VIEWPORT, evaluate_policy, policy_cases
from eval.fly_benchmark import SyntheticDesktop, policy_case, read_rows
from flyboard.dsl import loads_program
from flyboard.models.llama import HoloNextStep, HoloPolicy, LlamaClient
from train.fly_l11_ingest import context_from_json

LIMITS = {"next_step": .90, "literal": .98, "absent_ask": .95, "done": .90}


class RecordedClient:
    def __init__(self, client):
        self.client = client
        self.response = None

    def complete(self, *args, **kwargs):
        self.response = self.client.complete(*args, **kwargs)
        return self.response


def score_turn(client, row):
    prompt = json.loads(row["prompt"])
    recorded = RecordedClient(client)
    started = time.perf_counter()
    decision = HoloNextStep(recorded).next_step(prompt["request"], context_from_json(prompt["app"]))
    latency = (time.perf_counter() - started) * 1000
    output = recorded.response
    target = row["target"]
    action = target not in {"ask", "done"}
    expected = loads_program(target).steps[0] if action else None
    predicted = decision.step
    if action and expected.op in {"type", "set"}:
        literal = bool(predicted and predicted.op == expected.op and decision.env == {"v1": expected.text})
        correct = literal and predicted.selector == expected.selector
    elif action:
        literal, correct = None, predicted == expected
    else:
        literal = None
        # The runtime's error fallback is safe, but is not a learned "ask".
        correct = bool(output and output.complete and output.text.strip() == target)
    return {"episode": row["episode"], "turn": row["turn"], "process": prompt["app"]["process"],
            "workflow": row["workflow"], "action": action, "correct": correct, "literal": literal,
            "terminal": None if action else target, "latency_ms": round(latency, 2)}


def fraction(values, minimum=None):
    values = list(values)
    n, correct = len(values), sum(values)
    report = {"correct": correct, "samples": n, "rate": correct / n if n else None}
    if minimum is not None:
        report.update(minimum=minimum, passed=bool(n and correct / n >= minimum))
    return report


def next_step_metrics(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["episode"]].append(row["correct"])
    gates = {
        "next_step": fraction((r["correct"] for r in rows if r["action"]), LIMITS["next_step"]),
        "literal": fraction((r["literal"] for r in rows if r["literal"] is not None), LIMITS["literal"]),
        "absent_ask": fraction((r["correct"] for r in rows if r["terminal"] == "ask"), LIMITS["absent_ask"]),
        "done": fraction((r["correct"] for r in rows if r["terminal"] == "done"), LIMITS["done"]),
    }
    return {"gates": gates, "all_turns": fraction(r["correct"] for r in rows),
            "all_episode_turns": fraction(all(group) for group in groups.values()),
            "by_process": {app: fraction(r["correct"] for r in rows if r["process"] == app)
                           for app in sorted({r["process"] for r in rows})},
            "passed": all(gate["passed"] for gate in gates.values())}


def l9_metrics(client, path):
    policy = HoloPolicy(client)
    cases = [row for row in read_rows(path, "test") if row["task"] == "policy"]
    with SyntheticDesktop.launch(viewport=VIEWPORT) as desktop:
        desktop.page.route("**/*", lambda route: route.abort())
        rows = [(row, policy_case(policy, desktop, row)) for row in cases]
        desktop.page.set_viewport_size(dict(zip(("width", "height"), VIEWPORT)))
        html = FORM.read_text(encoding="utf-8")
        architect = [evaluate_policy(policy, desktop, html, case) for case in policy_cases()]
    actionable = [(row, result) for row, result in rows if row["steps"]]
    return {
        "parse": fraction(result["parsed"] for _, result in rows),
        "verified_goal": fraction(result["passed"] for _, result in actionable),
        "exact_typing": fraction(result["exact"] for row, result in actionable if row["goal"].get("values")),
        "absent": fraction(result["passed"] for row, result in rows if not row["steps"]),
        **{f"steps_{n}": fraction(result["passed"] for row, result in actionable if row["steps"] == n)
           for n in range(1, 5)},
        **{f"architect/{case}": fraction(row["passed"] for row in architect if row["case"] == case)
           for case in sorted({row["case"] for row in architect})},
    }


def compare_l9(baseline, candidate):
    if baseline.keys() != candidate.keys():
        raise ValueError("baseline and candidate gate families differ")
    gates = {}
    for key, before in baseline.items():
        after = candidate[key]
        if before["samples"] != after["samples"] or not before["samples"]:
            raise ValueError(f"{key}: comparison requires the same nonempty fixture")
        minimum = max(before["rate"], .98 if key == "steps_4" else 0)
        gates[key] = {"baseline": before, "candidate": after, "minimum": minimum, "passed": after["rate"] >= minimum}
    return {"gates": gates, "passed": all(gate["passed"] for gate in gates.values())}


def score(url, data, regression):
    client = LlamaClient(url, timeout=60)
    report = {}
    for split in ("val", "test"):
        rows = [score_turn(client, row) for row in read_rows(data / f"{split}.jsonl", split)]
        report[split] = {"metrics": next_step_metrics(rows), "rows": rows}
    report["l9"] = l9_metrics(client, regression)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8091")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--regression", type=Path, required=True, help="Frozen existing L9 test.jsonl")
    parser.add_argument("--baseline", type=Path, help="Output from evaluating the shipped L9 GGUF on these fixtures")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = score(args.url, args.data, args.regression)
    if args.baseline:
        report["no_regression"] = compare_l9(json.loads(args.baseline.read_text(encoding="utf-8"))["l9"], report["l9"])
        report["passed"] = report["test"]["metrics"]["passed"] and report["no_regression"]["passed"]
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({split: report[split]["metrics"] for split in ("val", "test")}, indent=2))
    if args.baseline:
        print(json.dumps({"passed": report["passed"], "no_regression": report["no_regression"]}, indent=2))
        raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
