"""Audit InAppLoop JSONL and optionally join human-reviewed supervision."""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path

from flyboard.core.graph import Node, UIGraph
from flyboard.dsl import dump_step, loads_program
from flyboard.router.next_step import AppContext, NextDecision, _validated
from train.fly_l11_data import example, write_rows


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        for line, text in enumerate(stream, 1):
            try:
                row = json.loads(text)
                if not isinstance(row, dict):
                    raise ValueError
            except ValueError:
                raise ValueError(f"{path}:{line}: expected a JSON object") from None
            yield line, row


def context_from_json(app):
    return AppContext(**{**app, "nodes": tuple(
        (ref, role, name, tuple(actions), tuple(states)) for ref, role, name, actions, states in app["nodes"]
    ), "completed": tuple(app["completed"])})


def checked_target(log, review, context):
    if log["terminal"]:
        terminal = "done" if log["verified"] and log["reason"] == "done" else (
            "ask" if not log["verified"] and log["reason"] == "ask" else None)
        if terminal and review["target"] == terminal:
            return terminal
        raise ValueError("terminal label is not supported by the log")
    if not log["verified"] or not log["step"]:
        raise ValueError("unverified actions cannot be used for SFT")
    steps = loads_program(review["target"]).steps
    if len(steps) != 1:
        raise ValueError("expected a single Fly action")
    step = steps[0]
    shape = {"op": step.op, "target": step.selector.ref if step.selector else None,
             "arg": step.arg, "text": "[redacted]" if step.text is not None else None}
    if shape != log["step"]:
        raise ValueError("reviewed action differs from the logged action")
    if step.op in {"type", "set"}:
        if not step.text or re.search(r'["\\\x00-\x1f]', step.text):
            raise ValueError("literal is not representable by the runtime grammar")
        decision = NextDecision("step", replace(step, text="{v1}"), {"v1": step.text})
    else:
        decision = NextDecision("step", step)
    if (step.op not in {"type", "set", "invoke", "focus", "scroll", "key"}
            or step.op == "key" and step.text not in {"ctrl+t", "ctrl+l", "enter"}):
        raise ValueError("action is not supported by the model grammar")
    graph = UIGraph({ref: Node(ref, role, name, actions=frozenset(actions), states=frozenset(states))
                     for ref, role, name, actions, states in context.nodes}, focus_id=context.focused)
    if _validated(decision, review["request"], context, graph) is None:
        raise ValueError("action would be rejected by the loop")
    return dump_step(step)


def ingest(path, reviews=None):
    """Return training rows and structural counts; unlabeled traces are never turned into examples."""
    labels, counts, turns, rows, completed, closed = {}, Counter(), Counter(), [], {}, set()
    if reviews:
        for lineno, row in read_jsonl(reviews):
            try:
                key = row["run"], row["turn"]
                if key in labels:
                    raise ValueError("duplicate review key")
                labels[key] = row
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{reviews}:{lineno}: invalid review key") from error
    for lineno, log in read_jsonl(path):
        try:
            run = log["run"]
            if not isinstance(run, str) or not run or run in closed:
                raise ValueError("invalid or closed run")
            shape = log["context"]
            if (not isinstance(shape["process"], str) or not isinstance(shape["focused"], str)
                    or any(len(node) != 4 for node in shape["nodes"])
                    or not isinstance(log["verified"], bool) or not isinstance(log["terminal"], bool)
                    or log["terminal"] and log["step"] is not None):
                raise ValueError("not a trajectory logger record")
            turn = turns[run]
            turns[run] += 1
            counts["records"] += 1
            counts["verified"] += log["verified"]
            counts["terminal"] += log["terminal"]
            history = completed.setdefault(run, [])
            if log["terminal"]:
                closed.add(run)
                counts["done"] += log["verified"] and log["reason"] == "done"
                counts["ask"] += not log["verified"] and log["reason"] == "ask"
            if (review := labels.pop((run, turn), None)) is not None:
                context = context_from_json(review["app"])
                redacted = [[ref, role, list(actions), list(states)] for ref, role, _, actions, states in context.nodes]
                if (context.process != shape["process"] or context.focused != shape["focused"]
                        or redacted != shape["nodes"] or list(context.completed) != history
                        or len(context.encode().encode()) > 3600
                        or not isinstance(review["request"], str) or not review["request"].strip()):
                    raise ValueError("reviewed input is inconsistent with the redacted trajectory")
                target = checked_target(log, review, context)
                rows.append(example("train", f"real-{run}", turn, "reviewed",
                                    review["request"], context, target, "ingested"))
            if not log["terminal"] and log["verified"]:
                step = log["step"]
                history.append(step["op"] + (f" @{step['target']}" if step["target"] else ""))
        except (KeyError, TypeError, AttributeError, ValueError) as error:
            raise ValueError(f"{path}:{lineno}: {error}") from error
    if labels:
        raise ValueError(f"{reviews}: {len(labels)} reviews did not match a logged run and turn")
    return rows, dict(counts, episodes=len(turns), trainable=len(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.reviews) != bool(args.output):
        parser.error("--reviews and --output must be specified together")
    rows, counts = ingest(args.log, args.reviews)
    if args.output:
        write_rows(args.output, rows)
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
