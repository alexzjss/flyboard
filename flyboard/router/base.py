"""Layered router: cheapest layer that is confident enough wins."""
from __future__ import annotations

import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from flyboard.core.graph import UIGraph
from flyboard.core.safety import Risk
from flyboard.dsl import Program, Skill, quote, rewrite, static_risk, substitute


@dataclass(frozen=True)
class Request:
    text: str
    lang: str = "pt"


@dataclass
class Proposal:
    """A Fly program plus the values for its holes. Holes hold text copied from the request."""
    program: Program
    confidence: float              # calibrated estimate of P(verifier passes), in [0, 1]
    layer: str = ""
    env: dict[str, str] = field(default_factory=dict)
    skill: Skill | None = None     # set by L0
    missing: tuple[str, ...] = ()  # what the request names and the program leaves out (model layers)
    unnamed: tuple[int, ...] = ()  # steps whose target the request never named: ask before running


class Layer(Protocol):
    name: str

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        """Return a proposal with an honest confidence, or None if this layer has nothing."""
        ...


@dataclass
class Attempt:
    layer: str
    confidence: float | None  # None: the layer had no proposal
    ms: float
    accepted: bool = False


@dataclass
class Decision:
    proposal: Proposal | None  # None means L4: ask the user
    attempts: list[Attempt] = field(default_factory=list)


THRESHOLDS: Mapping[str, float] = {"L0": 0.9, "L1": 0.75, "L2": 0.6, "L2v": 0.5}
RISK_SHIFT: Mapping[Risk, float] = {Risk.OBSERVE: -0.1, Risk.NAVIGATE: -0.1, Risk.EDIT: 0.0, Risk.COMMIT: 0.15}


class Router:
    def __init__(self, layers: Sequence[Layer], thresholds: Mapping[str, float] = THRESHOLDS,
                 risk_shift: Mapping[Risk, float] = RISK_SHIFT, default_threshold: float = 0.75) -> None:
        self.layers, self.thresholds, self.risk_shift = list(layers), thresholds, risk_shift
        self.default_threshold = default_threshold

    def threshold(self, layer: str, program: Program, env: Mapping[str, str] | None = None) -> float:
        """Reversible programs may run on less confidence (the verifier catches misses); commits need more."""
        bound = {key: quote(value) for key, value in (env or {}).items()}
        steps = [rewrite(step, lambda text: substitute(text, bound), lambda sel: sel) for step in program.steps]
        risk = max((static_risk(step) for step in steps), default=Risk.OBSERVE)
        return min(1.0, self.thresholds.get(layer, self.default_threshold) + self.risk_shift[risk])

    def route(self, request: Request, graph: UIGraph, skip: Collection[str] = ()) -> Decision:
        decision = Decision(None)
        for layer in self.layers:
            if layer.name in skip:
                continue
            began = time.perf_counter()
            proposal = layer.propose(request, graph)
            attempt = Attempt(layer.name, proposal.confidence if proposal else None,
                              (time.perf_counter() - began) * 1000)
            decision.attempts.append(attempt)
            if proposal and proposal.program.steps:
                visual = [step for step in proposal.program.steps
                          if step.selector and step.selector.kind == "visual"]
                if layer.name == "L2v":
                    if len(proposal.program.steps) != 1 or len(visual) != 1 or visual[0].op != "invoke":
                        continue
                elif visual:
                    continue
                proposal.layer = layer.name
                if proposal.confidence >= self.threshold(layer.name, proposal.program, proposal.env):
                    attempt.accepted, decision.proposal = True, proposal
                    break
        return decision
