"""Fly: the skill language. Small, total (no loops, no recursion) and statically checkable."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from flyboard.core.system import SystemOp

OPS = ("open", "invoke", "focus", "set", "type", "toggle", "key", "scroll", "wait", "confirm",
       *(op.value for op in SystemOp))
CONDS = ("exists", "gone", "focused", "value", "state", "changed")
_HOLE = re.compile(r"\{\{|\}\}|\{(\w+)\}")


def holes(template: str) -> list[str]:
    return [m[1] for m in _HOLE.finditer(template) if m[1]]


def render(template: str, env: Mapping[str, str]) -> str:
    """Fill `{param}` holes. `{{` and `}}` are literal braces. Values are inserted verbatim."""
    return _HOLE.sub(lambda m: env[m[1]] if m[1] else m[0][0], template)


def quote(text: str) -> str:
    """Escape literal text for use inside a template."""
    return text.replace("{", "{{").replace("}", "}}")


@dataclass(frozen=True)
class Selector:
    """How a step finds its target.

    node:    role + optional name template (`*` globs) + optional automation id + optional ancestor
    focused: whatever has keyboard focus
    ref:     a node id of the current snapshot; valid in one-shot programs only
    visual:  a description grounded on pixels by the vision model; last resort
    """
    kind: str = "node"
    role: str = "any"
    name: str | None = None
    automation_id: str = ""
    within: Selector | None = None
    ref: str = ""


@dataclass(frozen=True)
class Cond:
    kind: str
    selector: Selector | None = None
    op: str = ""            # value: "==" | "contains"
    text: str | None = None  # value: template to compare
    state: str = ""         # state: name from core.graph.STATES
    negate: bool = False    # state: "not"


@dataclass(frozen=True)
class Step:
    op: str
    selector: Selector | None = None
    text: str | None = None  # open/set/type/key/confirm: template
    arg: str = ""            # toggle: on|off; scroll: up|down
    expect: tuple[Cond, ...] = ()
    within_ms: int | None = None
    intent: str = ""         # the request fragment this step came from; drives repair


@dataclass(frozen=True)
class Program:
    steps: tuple[Step, ...] = ()


@dataclass(frozen=True)
class Skill:
    name: str
    params: tuple[str, ...] = ()
    triggers: tuple[str, ...] = ()   # utterance templates with {param} slots
    scope: Selector | None = None    # precondition: must resolve before the skill may run
    steps: tuple[Step, ...] = ()
    version: int = field(default=1, compare=False)

    @property
    def program(self) -> Program:
        return Program(self.steps)


def rewrite(step: Step, fn: Callable[[str], str], selector_fn: Callable[[Selector], Selector] | None = None) -> Step:
    """Map `fn` over every template of a step (and `selector_fn` over every selector)."""
    def sel(s: Selector | None) -> Selector | None:
        if s is None:
            return None
        if selector_fn:
            s = selector_fn(s)
        return replace(s, name=fn(s.name) if s.name is not None else None, within=sel(s.within))

    return replace(
        step, selector=sel(step.selector), text=fn(step.text) if step.text is not None else None,
        intent=fn(step.intent) if step.intent else "",
        expect=tuple(replace(c, selector=sel(c.selector), text=fn(c.text) if c.text is not None else None)
                     for c in step.expect))


def substitute(template: str, mapping: Mapping[str, str]) -> str:
    """Replace holes by template fragments (`{new}` to rename, quoted text to inline)."""
    return _HOLE.sub(lambda m: mapping.get(m[1], m[0]) if m[1] else m[0], template)
