"""L2: a policy model that writes Fly. The llama.cpp client is ticket B3; tests use scripted doubles."""
from __future__ import annotations

from typing import Protocol

from flyboard.core.graph import UIGraph
from flyboard.dsl import FlySyntaxError, Program, Selector, Step, loads_program
from flyboard.router.base import Proposal, Request
from flyboard.router.rules import _PATTERNS


class PolicyModel(Protocol):
    def plan(self, request: str, graph: UIGraph) -> tuple[str, float] | None:
        """Fly program text for the request (targets as `@id` of `graph`) and its confidence."""
        ...


class ModelLayer:
    name = "L2"

    def __init__(self, model: PolicyModel) -> None:
        self.model = model

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        answer = self.model.plan(request.text, graph)
        if not answer:
            return None
        try:
            return Proposal(loads_program(answer[0]), answer[1])
        except FlySyntaxError:
            return None  # grammar-constrained decoding makes this unreachable in production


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
