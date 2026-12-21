"""Selector resolution and post-condition checking over UI graphs. Pure functions, no I/O."""
from __future__ import annotations

import re
from collections.abc import Mapping

from flyboard.core.graph import Node, UIGraph, diff, norm
from flyboard.dsl.ast import Cond, Selector, Step, render

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
_NEEDS = {"invoke": "invoke", "set": "set_value", "toggle": "toggle", "scroll": "scroll"}


def _name_matches(template: str, env: Mapping[str, str], name: str) -> bool:
    # `*` in the template is a wildcard; parameter values are always literal.
    pattern = ".*".join(re.escape(norm(render(piece, env))) for piece in template.split("*"))
    return re.fullmatch(pattern, norm(name), re.DOTALL) is not None


def _matches(selector: Selector, node: Node, graph: UIGraph, env: Mapping[str, str]) -> bool:
    if selector.role != "any" and node.role != selector.role:
        return False
    if selector.name is not None and not _name_matches(selector.name, env, node.name):
        return False
    if selector.automation_id and node.automation_id != selector.automation_id:
        return False
    if selector.within and not any(_matches(selector.within, ancestor, graph, env)
                                   for ancestor in graph.ancestors(node)):
        return False
    return True


def resolve(selector: Selector, graph: UIGraph, env: Mapping[str, str], op: str = "") -> list[Node]:
    """All nodes a selector denotes, in document order. `visual` selectors never resolve here.

    When several nodes match, those that support what `op` needs win (a label and its field
    often share a name).
    """
    if selector.kind == "focused":
        return [graph.focused] if graph.focused else []
    if selector.kind == "ref":
        return [graph.nodes[selector.ref]] if selector.ref in graph.nodes else []
    if selector.kind == "visual":
        return []
    found = [node for node in graph if _matches(selector, node, graph, env)]
    need = _NEEDS.get(op)
    if len(found) > 1 and need and (able := [node for node in found if need in node.actions]):
        return able
    return found


def intrinsic(step: Step) -> tuple[Cond, ...]:
    """Post-conditions implied by the operation itself, used when a step declares none."""
    if step.op == "set":
        return (Cond("value", step.selector, op="==", text=step.text),)
    if step.op == "type":
        return (Cond("value", Selector(kind="focused"), op="contains", text=step.text),)
    if step.op == "focus":
        return (Cond("focused", step.selector),)
    if step.op == "toggle":
        return (Cond("state", step.selector, state="checked", negate=step.arg == "off"),)
    if step.op in {"invoke", "key", "scroll", "open"}:
        return (Cond("changed"),)
    return ()


def holds(cond: Cond, before: UIGraph, after: UIGraph, env: Mapping[str, str]) -> str:
    """PASS, FAIL, or UNKNOWN when the UI does not expose what the condition needs."""
    if cond.kind == "changed":
        return PASS if diff(before, after) else FAIL
    if cond.selector.kind == "visual":
        return UNKNOWN
    nodes = resolve(cond.selector, after, env)
    if cond.kind == "exists":
        return PASS if nodes else FAIL
    if cond.kind == "gone":
        return FAIL if nodes else PASS
    if not nodes:
        return FAIL
    if cond.kind == "focused":
        return PASS if any("focused" in node.states for node in nodes) else FAIL
    if cond.kind == "state":
        return PASS if any((cond.state in node.states) != cond.negate for node in nodes) else FAIL
    if cond.kind == "value":
        want = render(cond.text or "", env)
        values = [node.value for node in nodes if node.value is not None]
        if not values:
            return UNKNOWN  # password field or a control without a readable value
        same = (lambda v: _text(v) == _text(want)) if cond.op == "==" else (lambda v: _text(want) in _text(v))
        return PASS if any(same(value) for value in values) else FAIL
    raise ValueError(f"unknown condition {cond.kind!r}")


def _text(value: str) -> str:
    # Exact Unicode comparison; only the line-ending convention is normalised.
    return value.replace("\r\n", "\n")
