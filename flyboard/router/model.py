"""L2: a policy model that writes Fly. The llama.cpp client is ticket B3; tests use scripted doubles."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Protocol

from flyboard.core.graph import UIGraph
from flyboard.dsl import FlySyntaxError, Program, Selector, Step, holes, loads_program, rewrite
from flyboard.router.base import Proposal, Request
from flyboard.router.rules import _PATTERNS


class PolicyModel(Protocol):
    def plan(self, request: str, graph: UIGraph) -> tuple[str, float] | tuple[str, float, Mapping[str, str]] | None:
        """Fly program text (targets as `@id` of `graph`), its confidence and, optionally, hole values.

        Hole values are copies of spans of `request` (raw, or as written inside a JSON string there);
        `ModelLayer` drops the proposal otherwise, so a model can never author the text it types.
        """
        ...


def _copied(value: str, request: str) -> bool:
    return value in request or json.dumps(value, ensure_ascii=False)[1:-1] in request


class ModelLayer:
    name = "L2"

    def __init__(self, model: PolicyModel) -> None:
        self.model = model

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
        if not used <= env.keys() or not all(_copied(env[name], request.text) for name in used):
            return None
        return Proposal(program, confidence, env={name: env[name] for name in used})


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
