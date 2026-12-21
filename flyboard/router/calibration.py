"""Fit per-layer acceptance floors from local, attributable verifier outcomes."""
from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from pathlib import Path

from flyboard.core.safety import Risk


def calibrate(rows: Iterable[dict], defaults: Mapping[str, float], shifts: Mapping[Risk, float],
              *, min_samples: int = 20, precision: float = 0.85) -> dict[str, float]:
    by_layer: dict[str, list[tuple[float, bool]]] = {layer: [] for layer in defaults}
    for row in rows:
        if row.get("mode") != "command" or row.get("repaired"):
            continue
        attempts = [a for a in row.get("attempts", []) if a.get("accepted")]
        steps = [s for s in row.get("steps", []) if s.get("method") != "none" or not s.get("ok")]
        if len(attempts) != 1 or not steps:
            continue
        layer = attempts[0].get("layer")
        if layer not in by_layer or row.get("layer") not in {layer, ""}:
            continue
        success = all(s.get("ok") and s.get("verified") for s in steps) and row.get("ok")
        if not success and row.get("reason") not in {"not_found", "ambiguous", "postcondition"}:
            continue
        confidence = attempts[0].get("confidence")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            continue
        risk = max((s.get("risk", Risk.OBSERVE) for s in steps), default=Risk.OBSERVE)
        by_layer[layer].append((confidence - shifts.get(risk, 0.0), bool(success)))
    result = dict(defaults)
    for layer, samples in by_layer.items():
        if len(samples) < min_samples:
            continue
        # Accepted-only logs cannot estimate what would happen below the current floor.
        floor = defaults[layer]
        candidates = sorted({floor, *(math.ceil(score * 100 - 1e-9) / 100 for score, _ in samples if floor < score <= 1)})
        for candidate in candidates:
            retained = [passed for score, passed in samples if score + 1e-9 >= candidate]
            if len(retained) >= min_samples and sum(retained) / len(retained) >= precision:
                result[layer] = candidate
                break
    return result


def journal_thresholds(path: str, defaults: Mapping[str, float], shifts: Mapping[Risk, float]) -> dict[str, float]:
    def rows():
        with Path(path).open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    yield row

    return calibrate(rows(), defaults, shifts)
