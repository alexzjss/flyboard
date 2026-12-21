"""Evaluate real llama.cpp completions against isolated held-out synthetic pages."""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import threading
import time
from pathlib import Path

from playwright.sync_api import Error as BrowserError

from datagen.typing_tasks import composition_matches
from flyboard.core.io import ScriptedIO
from flyboard.dsl import loads_program
from flyboard.executor import Interpreter
from flyboard.models import (
    Calibration,
    HoloGrounder,
    HoloPolicy,
    HoloWriter,
    LlamaClient,
)
from flyboard.models.llama import DEFAULT_LLAMA_URL, ModelError
from flyboard.platform.base import ActionUnavailable
from flyboard.platform.browser import BrowserPlatform
from train.fly_data import goal_holds


class SyntheticDesktop(BrowserPlatform):
    def open(self, target: str) -> None:
        raise ActionUnavailable("no apps are registered in the isolated benchmark")

    def press(self, keys: str) -> None:
        try:
            super().press(keys)
        except BrowserError as error:
            raise ActionUnavailable("unsupported synthetic keyboard input") from error


def read_rows(path, split):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if not rows or any(row["split"] != split for row in rows):
        raise ValueError(f"{path}: expected nonempty {split} split")
    return rows


def policy_case(policy, desktop, row):
    desktop.page.set_viewport_size(dict(zip(("width", "height"), row["viewport"])))
    desktop.page.goto("about:blank")
    desktop.page.set_content(row["html"])
    graph = desktop.snapshot()
    start = time.perf_counter()
    try:
        completion, slots = policy.generate(row["request"], graph)
        loads_program(completion.text)
        latency = (time.perf_counter() - start) * 1000
        parsed = completion.complete
        proposal = policy.proposal(completion, slots)
    except (ModelError, ValueError, RecursionError):
        latency = (time.perf_counter() - start) * 1000
        return {"latency_ms": latency, "score": None, "parsed": False, "passed": False, "exact": False}
    if not row["steps"]:
        passed = parsed and not loads_program(completion.text).steps
    elif proposal:
        run = Interpreter(desktop, ScriptedIO([True] * 4), default_within_ms=250).run(
            proposal.program, proposal.env)
        passed = bool(run.ok and all(trace.verified for trace in run.traces) and goal_holds(desktop.page, row["goal"]))
    else:
        passed = False
    exact = bool(row["goal"].get("values") and proposal and goal_holds(
        desktop.page, row["goal"], values_only=True))
    return {"latency_ms": latency, "score": completion.score if proposal else None,
            "parsed": parsed, "passed": passed, "exact": exact}


def ground_case(grounder, root, row):
    png = (root / row["image"]).read_bytes()
    start = time.perf_counter()
    absent = False
    try:
        completion = grounder.generate(row["request"], png)
        point = grounder.point(completion, tuple(row["size"]))
        absent = completion.complete and completion.text.strip() == "null"
    except (ModelError, ValueError):
        point = None
    latency = (time.perf_counter() - start) * 1000
    box = row["bbox"]
    passed = bool(point and box and box[0] <= point[0] < box[2] and box[1] <= point[1] < box[3])
    return {"latency_ms": latency, "score": completion.score if point else None, "passed": passed,
                "returned_null": absent,
                "declined_absent": absent and box is None}


def writer_case(writer, row):
    start = time.perf_counter()
    draft = writer.write(row["request"], "")
    latency = (time.perf_counter() - start) * 1000
    return {"latency_ms": latency, "passed": bool(draft and composition_matches(draft, row["criteria"]["composition"]))}


def score_rows(rows, root, desktop, policy, grounder, writer):
    for row in rows:
        if row["task"] == "policy":
            result = policy_case(policy, desktop, row)
        elif row["task"] == "ground":
            result = ground_case(grounder, root, row)
        else:
            result = writer_case(writer, row)
        yield dict(result, task=row["task"], id=row["id"], steps=row.get("steps"),
                   typing=bool(row.get("goal", {}).get("values")), present=row.get("bbox") is not None)


def curve(rows, confidence_key, bins=10):
    groups = [[] for _ in range(bins)]
    for row in rows:
        score = row.get(confidence_key)
        if score is not None:
            groups[min(int(score * bins), bins - 1)].append(row)
    return [
        {"lower": i / bins, "upper": (i + 1) / bins, "count": len(group),
             "confidence": statistics.mean(row[confidence_key] for row in group) if group else None,
             "pass_rate": statistics.mean(row["passed"] for row in group) if group else None}
        for i, group in enumerate(groups)
    ]


def rates(rows, task):
    cases = [r for r in rows if r["task"] == task]
    return Calibration(tuple(entry["pass_rate"] for entry in curve(cases, "score")))


def pass_rate(rows, key="passed"):
    return statistics.mean(row[key] for row in rows) if rows else None


def visual_gate(hit, decline):
    return hit is not None and decline is not None and hit >= 0.8 and decline >= 0.9


def summary(rows, policy_cal, ground_cal):
    policy = [r for r in rows if r["task"] == "policy"]
    ground = [r for r in rows if r["task"] == "ground"]
    writer = [r for r in rows if r["task"] == "writer"]
    present = [r for r in ground if r["present"]]
    point_rate = pass_rate(present)
    absent_decline_rate = pass_rate([r for r in ground if not r["present"]], "declined_absent")
    actionable = [r for r in policy if r["steps"]]
    typing = [r for r in actionable if r["typing"]]
    for cases, calibration in ((policy, policy_cal), (ground, ground_cal)):
        for row in cases:
            row["confidence"] = calibration.estimate(row["score"]) if row["score"] is not None else None

    def timing(cases):
        return round(statistics.median(r["latency_ms"] for r in cases), 2) if cases else None

    return {
        "L2": {"samples": len(policy), "parse_rate": pass_rate(policy, "parsed"), "p50_ms": timing(policy),
               "verifier_samples": len(actionable), "verifier_pass_rate": pass_rate(actionable),
               "by_steps": {str(n): {"samples": len(group), "pass_rate": pass_rate(group)}
                            for n in range(1, 5) if (group := [row for row in actionable if row["steps"] == n])},
               "typing_samples": len(typing), "exact_typing_rate": pass_rate(typing, "exact"),
               "absent_correct_rate": pass_rate([r for r in policy if not r["steps"]]),
               "calibration_curve": curve(policy, "confidence"), "raw_score_curve": curve(policy, "score")},
        "L2v": {"samples": len(ground), "p50_ms": timing(ground), "present_samples": len(present),
                "point_in_target_rate": point_rate,
                "present_null_rate": pass_rate(present, "returned_null"),
                "absent_decline_rate": absent_decline_rate,
                "gate": visual_gate(point_rate, absent_decline_rate),
                "calibration_curve": curve(ground, "confidence"), "raw_score_curve": curve(ground, "score")},
        "writer": {"samples": len(writer), "p50_ms": timing(writer), "rubric_pass_rate": pass_rate(writer)},
    }


def gpu_memory(index, stop, peak):
    try:
        with subprocess.Popen(
            ["nvidia-smi", "-i", str(index), "--query-gpu=memory.used,name", "--format=csv,noheader,nounits", "-lms", "100"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ) as proc:
            try:
                for line in proc.stdout:
                    if stop.is_set():
                        break
                    memory, _, name = line.partition(",")
                    if memory.strip().isdigit():
                        peak["gpu"] = name.strip()
                        peak["peak_total_mib"] = max(peak.get("peak_total_mib", 0), int(memory))
            finally:
                proc.terminate()
    except OSError:
        return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--url", default=DEFAULT_LLAMA_URL)
    parser.add_argument("--model", default="holo")
    parser.add_argument("--quantization", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu-index", type=int, default=0)
    parser.add_argument("--stt", required=True, help="STT co-running workload, or 'off'")
    parser.add_argument("--skip-calibration", action="store_true")
    args = parser.parse_args()
    test = read_rows(args.data / "test.jsonl", "test")
    calibration = [] if args.skip_calibration else read_rows(args.data / "calibration.jsonl", "calibration")
    client = LlamaClient(args.url, model=args.model)
    policy, grounder, writer = HoloPolicy(client), HoloGrounder(client), HoloWriter(client)
    stop, peak = threading.Event(), {}
    monitor = threading.Thread(target=gpu_memory, args=(args.gpu_index, stop, peak), daemon=True)
    monitor.start()
    try:
        with SyntheticDesktop.launch() as desktop:
            desktop.page.route("**/*", lambda route: route.abort())
            start = time.perf_counter()
            fitted = list(score_rows(calibration, args.data, desktop, policy, grounder, writer))
            rows = list(score_rows(test, args.data, desktop, policy, grounder, writer))
    finally:
        stop.set()
        monitor.join(timeout=1)
    p_cal, g_cal = rates(fitted, "policy") if fitted else Calibration(), rates(fitted, "ground") if fitted else Calibration()
    report = {"environment": {"os": platform.platform(), "backend": "Chromium headless",
                              "quantization": args.quantization, "model": args.model, "stt": args.stt, "vram": peak or None,
                              "vram_method": "nvidia-smi total GPU memory.used sampled every 100 ms",
                              "latency_method": "perf_counter: L2 graph serialization through parsing; L2v PNG preprocessing through point; excludes capture/execution",
                              "elapsed_seconds": round(time.perf_counter() - start, 2)},
              "calibration": {"samples": len(fitted), "L2_rates": p_cal.rates, "L2v_rates": g_cal.rates},
              "metrics": summary(rows, p_cal, g_cal), "rows": rows}
    output = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    args.output.write_text(output, encoding="utf-8")
    print(json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    main()
