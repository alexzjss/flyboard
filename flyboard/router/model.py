"""L2: a policy model that writes Fly. The llama.cpp client is ticket B3; tests use scripted doubles."""
from __future__ import annotations

import re
from collections import Counter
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
from flyboard.router.rules import _CLICK, _FILL, _OFF, _ON, _PATTERNS, _QUOTED, _SPLIT, _WRITE, _fold, _shortcut
from flyboard.verifier import resolve

ASK = 0.9  # an unnamed target is put to the user only when the model is at least this sure
_REQUEST_QUOTED = re.compile(r'«([^»]*)»|' + _QUOTED.pattern)
_CONTROL_ROLES = frozenset({
    "button", "link", "textbox", "checkbox", "radio", "combobox", "list", "listitem", "menu",
    "menuitem", "tab", "toolbar", "slider",
})

# A verb the request says -> the steps able to carry it out (`op`, or `op arg`).
_SAID = tuple((re.compile(rf"(?<!\w)(?:{verbs})(?!\w)"), ops) for verbs, ops in (
    (_CLICK, {"invoke"}), (f"{_WRITE}|{_FILL}", {"set", "type"}),
    (_OFF, {"toggle off"}), (_ON, {"toggle on"})))  # an `invoke` flips whatever the box holds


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


def _outside(request: str, values) -> str | None:
    """`request` with the span of each hole value blanked, or None when a value has no one place.

    A value is every quoted literal that spells it, else its only occurrence outside the quotes.
    Blanking by position keeps a value such as "e" or "Nome" from erasing the same letters in the
    labels and verbs around it.
    """
    values = set(values)
    quoted = [(m.start(), m.end(), next(g for g in m.groups() if g is not None))
              for m in _REQUEST_QUOTED.finditer(request)]
    spans = [(a, b) for a, b, text in quoted if text in values]
    bare = _REQUEST_QUOTED.sub(lambda m: " " * len(m.group()), request)
    for value in values - {text for _, _, text in quoted}:
        found = [m.start() for m in re.finditer(re.escape(value), bare)]
        if len(found) != 1:
            return None
        spans.append((found[0], found[0] + len(value)))
    chars = list(request)
    for a, b in spans:
        chars[a:b] = " " * (b - a)
    return "".join(chars)


def uncovered(request: str, program: Program, env: Mapping[str, str], graph: UIGraph) -> tuple[str, ...]:
    """What the request names and `program` leaves out: quoted values, on-screen labels, action verbs.

    A model may return a valid, verifiable program for half of a request. Empty means every value is
    written, every named control is a target and every verb has a step of its own.
    """
    missing: list[str] = []
    targets = set()
    for step in program.steps:
        if (sel := step.selector) and sel.kind in ("ref", "node"):
            node = graph.get(sel.ref) if sel.kind == "ref" else None
            targets.add(norm(node.name if node else render(sel.name or "", env)))
    written = Counter(render(step.text, env) for step in program.steps if step.text is not None)
    for match in _REQUEST_QUOTED.finditer(request):
        value = next(group for group in match.groups() if group is not None)
        if written[value]:  # every quoted literal is a value here, and each one needs a write of its own
            written[value] -= 1
        else:
            missing.append(f'"{value}"')
    spoken = norm(_REQUEST_QUOTED.sub(" ", _outside(request, env.values()) or request))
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
            op = next((op for op in free if op in ops), None)
            if op is None:
                missing.append(verb)
            else:
                free.remove(op)
    return tuple(missing)


class ModelLayer:
    name = "L2"

    def __init__(self, model: PolicyModel, named_targets: bool = False) -> None:
        """`named_targets`: a target whose name the request does not say is never written to, and is
        clicked or toggled only after the user confirms it (`Proposal.unnamed`)."""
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
        env = {name: env[name] for name in sorted(used)}
        spoken = _outside(request.text, env.values())  # a value that happens to spell a label names no target
        if self.named_targets and spoken is None:
            return None
        unnamed = [i for i, step in enumerate(program.steps)
                   if step.selector and not _named(step.selector, graph, norm(spoken))] if self.named_targets else []
        for index in unnamed:  # a paraphrase ("envie"): one control the verb fits, and a sure model
            step = program.steps[index]
            nodes = resolve(step.selector, graph, env, step.op) if step.selector.kind != "visual" else []
            verbs = _CLICK if step.op == "invoke" else f"{_ON}|{_OFF}"  # "clique em X" names X: not this control
            if confidence < ASK or step.op not in {"invoke", "toggle"} or len(nodes) != 1 \
                    or step.op not in nodes[0].actions or re.search(rf"(?<!\w)(?:{verbs})(?!\w)", norm(spoken)):
                return None
        return Proposal(program, confidence, env=env, missing=uncovered(request.text, program, env, graph),
                        unnamed=tuple(unnamed))


class VisualLayer:
    """Last resort for "click X" when X is not in the tree: defer to pixel grounding at run time.

    The confidence here is only a prior; the grounder's own confidence gates the click.
    """
    name = "L2v"

    def __init__(self, prior: float = 1.0) -> None:
        self.prior = prior

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        text = request.text.strip().rstrip(".!?")
        match = dict(_PATTERNS)["click"].fullmatch(text)
        if not match:
            return None
        target = match["t"].strip()
        quoted = _REQUEST_QUOTED.fullmatch(target)
        if quoted:
            target = next(value for value in quoted.groups() if value is not None)
        elif _SPLIT.search(text) or "+" in target or _shortcut(target):
            return None
        if not target or visual_in_tree(target, graph):
            return None
        step = Step("invoke", Selector(kind="visual", name="{v1}"), intent="clique em {v1}")
        return Proposal(Program((step,)), self.prior, env={"v1": target})


def visual_in_tree(target: str, graph: UIGraph) -> bool:
    name = _fold(target.replace("-", " "))
    return bool(name) and any(
        _fold(node.name.replace("-", " ")) == name
        and node.role not in {"heading", "text"}
        and (node.role in _CONTROL_ROLES or node.actions & {"invoke", "toggle", "set_value"})
        for node in graph
    )
