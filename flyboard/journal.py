"""Append-only JSONL log of every request: the raw material for calibration and training."""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any


class Journal:
    """Local file only. Parameter values (what was typed) are not written unless `log_values`."""

    def __init__(self, path: Path | str | None = None, log_values: bool = False) -> None:
        self.path = Path(path) if path else None
        self.log_values = log_values
        self.rows: list[dict[str, Any]] = []  # kept in memory when there is no path (tests)

    def write(self, outcome, utterance: str, env: dict[str, str] | None = None) -> None:
        row = {
            "ts": time.time(), "mode": outcome.mode, "ok": outcome.ok, "layer": outcome.layer,
            "reason": outcome.reason, "ms": round(outcome.ms, 2), "route_ms": round(outcome.route_ms, 2),
            "skill": outcome.skill, "compiled": outcome.compiled, "repaired": outcome.repaired,
            "attempts": [asdict(a) for a in outcome.attempts],
            "steps": [{**asdict(t), "risk": int(t.risk), "ms": round(t.ms, 2)} for t in outcome.traces],
        }
        if not self.log_values:  # step text can hold inlined literals; keep only the operation
            for step in row["steps"]:
                step["source"] = step["source"].split(" ", 1)[0]
        if self.log_values:
            row["utterance"], row["env"] = utterance, env or {}
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        else:
            self.rows.append(row)
