"""L2: a policy model that writes Fly. The llama.cpp client is ticket B3; tests use scripted doubles."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol

from flyboard.core.graph import UIGraph, norm
from flyboard.dsl import (
    FlySyntaxError,
    Program,
    Selector,
    Step,
    holes,
    loads_program,
    render,
    rewrite,
)
from flyboard.router.base import Proposal, Request
from flyboard.router.rules import _CLICK, _FILL, _OFF, _ON, _PATTERNS, _QUOTED, _WRITE

# A verb the request says -> the steps able to carry it out (`op`, or `op arg`).
_SAID = tuple((re.compile(rf"(?<!\w)(?:{verbs})(?!\w)"), ops) for verbs, ops in (
    (_CLICK, {"invoke"}), (f"{_WRITE}|{_FILL}", {"set", "type"}),
    (_OFF, {"toggle off", "invoke"}), (_ON, {"toggle on", "invoke"})))


class PolicyModel(Protocol):
    def plan(self, request: str, graph: UIGraph) -> tuple[str, float] | tuple[str, float, Mapping[str, str]] | None:
        """Fly program text (targets as `@id` of `graph`), its confidence and, optionally, hole values.

        Hole values are verbatim spans of `request`; `ModelLayer` drops the proposal otherwise, so a
        model can never author the text it types and a learned skill replays the same raw span.
        """
        ...


def _named(selector: Selector, graph: UIGraph, spoken: str) -> bool:
    """The user said the target's name. A model picks among named targets; it does not guess one."""
    if selector.kind == "focused":
        return True
    node = graph.get(selector.ref) if selector.kind == "ref" else None
    name = norm((node.name if node else selector.name) or "")
    return bool(name) and "{" not in name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", spoken) is not None


def uncovered(request: str, program: Program, env: Mapping[str, str], graph: UIGraph) -> tuple[str, ...]:
    """What the request names and `program` leaves out: quoted values, on-screen labels, action verbs.

    A model may return a valid, verifiable program for half of a request. Empty means every value is
    written, every named control is a target and every verb has a step of its own.
    """
    missing: list[str] = []
    written = {render(step.text, env) for step in program.steps if step.text is not None}
    for match in _QUOTED.finditer(request):
        value = next(group for group in match.groups() if group is not None)
        if value not in written:
            missing.append(f'"{value}"')
    spoken = _QUOTED.sub(" ", request)
    for value in env.values():
        spoken = spoken.replace(value, " ")
    spoken = norm(spoken)
    targets = set()
    for step in program.steps:
        if (sel := step.selector) and sel.kind in ("ref", "node"):
            node = graph.get(sel.ref) if sel.kind == "ref" else None
            targets.add(norm(node.name if node else render(sel.name or "", env)))
    labels = {norm(node.name): node.name for node in graph if node.actions and len(node.name.strip()) > 1}
    for key in sorted(labels, key=len, reverse=True):  # longest first: "Nome completo" before "Nome"
        said = re.compile(rf"(?<!\w){re.escape(key)}(?!\w)")
        if said.search(spoken):
            spoken = said.sub(" ", spoken)  # a label is not a verb ("clique em Enter")
            if key not in targets:
                missing.append(labels[key])
    free = [f"{step.op} {step.arg}".strip() for step in program.steps]
    for pattern, ops in _SAID:
        for verb in pattern.findall(spoken):
            # The specific step first: an `invoke` may be what another verb needs.
            op = next((op for op in sorted(free, key="invoke".__eq__) if op in ops), None)
            if op is None:
                missing.append(verb)
            else:
                free.remove(op)
    return tuple(missing)


class ModelLayer:
    name = "L2"

    def __init__(self, model: PolicyModel, named_targets: bool = False) -> None:
        """`named_targets`: accept only targets whose name the request says (no paraphrase), for a
        checkpoint whose confident picks are not yet trustworthy."""
        self.model, self.named_targets = model, named_targets

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        answer = self.model.plan(request.text, graph)
        if not answer:
            return None
        text, confidence, *rest = answer
        env = dict(rest[0]) if rest else {}
        try:
            program = loads_program(text)
        except FlySyntaxError:
            return None  # grammar-constrained decoding makes this unreachable in production
        used: set[str] = set()
        for step in program.steps:
            rewrite(step, lambda part: used.update(holes(part)) or part)
        if not used <= env.keys() or not all(env[name] and env[name] in request.text for name in used):
            return None
        spoken = request.text
        for name in used:  # a value that happens to spell a label names no target
            spoken = spoken.replace(env[name], " ")
        if self.named_targets and not all(_named(step.selector, graph, norm(spoken)) for step in program.steps if step.selector):
            return None
        env = {name: env[name] for name in used}
        return Proposal(program, confidence, env=env, missing=uncovered(request.text, program, env, graph))


class VisualLayer:
    """Last resort for "click X" when X is not in the tree: defer to pixel grounding at run time.

    The confidence here is only a prior; the grounder's own confidence gates the click.
    """
    name = "L2v"

    def __init__(self, prior: float = 0.6) -> None:
        self.prior = prior

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        match = dict(_PATTERNS)["click"].fullmatch(request.text.strip().rstrip(".!"))
        if not match:
            return None
        step = Step("invoke", Selector(kind="visual", name="{v1}"), intent="clique em {v1}")
        return Proposal(Program((step,)), self.prior, env={"v1": match["t"].strip()})
