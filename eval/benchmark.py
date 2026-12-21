import gc
import json
import math
import statistics
import time

import torch

from datagen.actions import parse_action
from datagen.reward import binary_reward
from train.common import args_for, encode, observation_mode, read_rows, response_budget, rollout, setup


def rate(a, b):
    return round(a / b, 4) if b else None


def p95(values):
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def metrics(results):
    click = [r for r in results if r["expected"] == "click"]
    present = [r for r in results if r["expected"] != "not_found"]
    refusals = [r for r in results if r["predicted"] == "not_found"]
    absent = [r for r in results if r["expected"] == "not_found"]
    latencies = [r["latency_ms"] for r in results]
    lengths = [r["output_tokens"] for r in results]
    return {
        "samples": len(results), "click_samples": len(click), "absent_samples": len(absent),
        "click_accuracy": rate(sum(r["reward"] for r in click), len(click)),
        "not_found_precision": rate(sum(r["reward"] for r in refusals), len(refusals)),
        "not_found_recall": rate(sum(r["reward"] for r in absent), len(absent)),
        "false_refusal_rate": rate(sum(r["predicted"] == "not_found" for r in present), len(present)),
        "action_type_accuracy": rate(sum(r["predicted"] == r["expected"] for r in results), len(results)),
        "verified_step_accuracy": rate(sum(r["reward"] for r in results), len(results)),
        "invalid_outputs": sum(r["predicted"] is None for r in results),
        "p50_latency_ms": round(statistics.median(latencies), 2),
        "p95_latency_ms": round(p95(latencies), 2),
        "p50_output_tokens": statistics.median(lengths),
        "p95_output_tokens": p95(lengths),
        "total_output_tokens": sum(lengths),
    }


def benchmark(rows, cfg, data_path, adapter=None):
    model, processor = setup(cfg, adapter=adapter)
    model.eval()
    results = []
    for i, row in enumerate(rows):
        mode = observation_mode(cfg, i)
        started = time.perf_counter()
        prompt = encode(processor, row, data_path.parent, mode, cfg["max_image_edge"], model.device)
        tokens, response = rollout(model, processor, prompt, response_budget(row, cfg["max_new_tokens"]))
        elapsed = (time.perf_counter() - started) * 1000
        try:
            predicted = parse_action(response)["action"]
        except ValueError:
            predicted = None
        results.append({"expected": row["action"]["action"], "predicted": predicted, "mode": mode,
                        "reward": binary_reward(response, row["verifier"]), "latency_ms": elapsed,
                        "output_tokens": tokens.shape[1]})
    return {"overall": metrics(results),
            "by_mode": {mode: metrics([r for r in results if r["mode"] == mode])
                        for mode in sorted({r["mode"] for r in results})},
            "by_expected_action": {action: metrics([r for r in results if r["expected"] == action])
                                   for action in sorted({r["expected"] for r in results})}}


def main():
    args, cfg = args_for("Evaluate Holo on held-out synthetic screens", benchmark=True)
    rows = read_rows(args.data, args.limit)
    if any(row["split"] != "test" for row in rows):
        raise SystemExit("Evaluation requires the held-out test split")
    if args.smoke:
        selection = [next((row for row in rows if row["kind"] == kind and row["action"]["action"] == action), None)
                     for kind, action in (("direct", "click"), ("absent", "not_found"),
                                          ("literal", "type"), ("compose", "type"))]
        if any(row is None for row in selection):
            raise SystemExit("Smoke evaluation requires a direct, absent, literal and compose sample")
        rows = selection
    report = {"base": benchmark(rows, cfg, args.data)}
    if args.adapter:
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        report["fine_tuned"] = benchmark(rows, cfg, args.data, args.adapter)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
