"""Compile verified executions into scoped, parameterised Fly skills."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import replace

from flyboard.core.graph import STATES, Node, UIGraph, diff
from flyboard.dsl import (
    Cond,
    FlySyntaxError,
    Program,
    Selector,
    Skill,
    Step,
    dumps,
    errors,
    holes,
    loads,
    quote,
    rewrite,
    substitute,
)
from flyboard.router.rules import is_relative_navigation, selector_for
from flyboard.verifier import PASS, holds, resolve

Observations = Mapping[int, tuple[UIGraph, UIGraph]]


def _slug(trigger: str) -> str:
    plain = unicodedata.normalize("NFD", re.sub(r"\{\w+\}", " ", trigger))
    words = re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c)).lower())
    name = "_".join(words)[:40].strip("_") or "skill"
    return name if not name[0].isdigit() else "s_" + name


def generalise(utterance: str, env: Mapping[str, str], literal: frozenset[str] = frozenset()) -> tuple[str, dict[str, str], dict[str, str]]:
    """Trigger template, hole rewrite map, and bindings under the new parameter names.

    Values present verbatim in the utterance become parameters `p1..pn` in order of appearance;
    the rest, and every hole in `literal`, are inlined as literals.
    """
    spans: list[tuple[int, int, str]] = []
    # Stable sort over request order, so equal values bind to their occurrences left to right.
    for key in sorted((k for k in env if k not in literal), key=lambda k: -len(env[k])):
        start = 0
        while env[key] and (at := utterance.find(env[key], start)) >= 0:
            end = at + len(env[key])
            if all(end <= s or at >= e for s, e, _ in spans):
                spans.append((at, end, key))
                break
            start = at + 1
    spans.sort()
    mapping = {key: quote(value) for key, value in env.items()}
    bindings, trigger, cursor = {}, "", 0
    for number, (start, end, key) in enumerate(spans, 1):
        mapping[key] = f"{{p{number}}}"
        bindings[f"p{number}"] = env[key]
        trigger += quote(utterance[cursor:start]) + mapping[key]
        cursor = end
    return trigger + quote(utterance[cursor:]), mapping, bindings


def _selector_holes(selector: Selector | None):
    while selector:
        yield from holes(selector.name or "")
        selector = selector.within


def rebind(steps: tuple[Step, ...], mapping: Mapping[str, str], graph: UIGraph | None = None) -> tuple[Step, ...] | None:
    """Apply a hole rewrite and replace snapshot-local `@id` selectors by semantic ones."""
    def semantic(selector: Selector) -> Selector:
        if selector.kind != "ref":
            return selector
        node = graph.get(selector.ref) if graph else None
        if node is None:
            raise LookupError(selector.ref)
        bound = selector_for(node, graph)
        if resolve(bound, graph, {}) != [node]:
            raise LookupError(selector.ref)
        return bound

    try:
        return tuple(rewrite(step, lambda t: substitute(t, mapping), semantic) for step in steps)
    except LookupError:
        return None


def _stable_selector(node: Node, graph: UIGraph) -> Selector | None:
    selector = selector_for(node, graph)
    if not (selector.name or selector.automation_id):
        return None
    return selector if resolve(selector, graph, {}) == [node] else None


def _scope(graph: UIGraph) -> Selector | None:
    for roles in ({"dialog"}, {"heading"}, {"window"}, {"group"}):
        candidates = [(node, s) for node in graph if node.role in roles and "offscreen" not in node.states
                      and (s := _stable_selector(node, graph)) is not None]
        if len(candidates) == 1:
            (node, selector), = candidates
            window = next((s for parent in graph.ancestors(node) if parent.role == "window"
                           and (s := _stable_selector(parent, graph))), None)
            return replace(selector, within=window)
    return None


def _infer_condition(step: Step, env: Mapping[str, str], before: UIGraph, after: UIGraph) -> Cond | None:
    if step.expect or step.op not in {"invoke", "open", "key"}:
        return None
    if step.op == "key" and (step.text or "").strip().lower() in {"tab", "shift+tab"}:
        return None
    if step.op == "invoke" and is_relative_navigation(step.intent):
        return None
    delta = diff(before, after)
    marker_roles = ("window", "dialog", "heading", "list", "textbox", "button", "tab", "menu", "menuitem")
    candidates = []
    for old, node in delta.changed:
        if (selector := _stable_selector(node, after)) is None:
            continue
        if "focused" in node.states - old.states:
            candidates.append(Cond("focused", selector))
        for state in sorted((old.states ^ node.states) & STATES & {"checked", "selected", "expanded", "disabled"}):
            candidates.append(Cond("state", selector, state=state, negate=state not in node.states))
        if old.name != node.name and node.role in marker_roles[:3]:
            candidates.append(Cond("exists", selector))
    for role in marker_roles:
        for kind, nodes, graph in (("exists", delta.added, after), ("gone", delta.removed, before)):
            candidates.extend(Cond(kind, selector) for node in nodes if node.role == role
                              and (selector := _stable_selector(node, graph)))
    return next((c for c in candidates if holds(c, before, after, env) == PASS
                 and holds(c, before, before, env) != PASS), None)


def learned_steps(program: Program, mapping: Mapping[str, str], env: Mapping[str, str], graph: UIGraph,
                  observations: Observations | None = None,
                  confirmed: Mapping[int, str] | None = None) -> tuple[Step, ...] | None:
    out: list[Step] = []
    for index, original in enumerate(program.steps):
        observation = (observations or {}).get(index)
        if observations is not None and original.op != "confirm" and observation is None:
            return None
        before, after = observation or (graph, graph)
        if (condition := _infer_condition(original, env, before, after)) is not None:
            original = replace(original, expect=(condition,))
        steps = rebind((original,), mapping, before)
        if steps is None:
            return None
        if confirmed and index in confirmed:
            out.append(Step("confirm", text=quote(confirmed[index])))
        out.extend(replace(step, intent=" ".join(step.intent.split())) for step in steps)
    return tuple(out)


def _storable(skill: Skill) -> bool:
    if errors(skill):
        return False
    try:
        return loads(dumps(skill)) == [skill]
    except FlySyntaxError:
        return False


def compile_skill(utterance: str, program: Program, env: Mapping[str, str], graph: UIGraph,
                  confirmed: Mapping[int, str] | None = None, *,
                  observations: Observations | None = None) -> tuple[Skill, dict[str, str]] | None:
    """Skill for a program that just ran and verified, plus the bindings of this run.

    `graph` is the snapshot the program was planned on; `confirmed` maps step index to the prompt
    the user approved at run time, which becomes an explicit `confirm` step.
    Returns None if the result cannot safely be stored or a value's position is ambiguous.
    """
    utterance = utterance.strip()
    values = [value for value in env.values() if value]
    if any(utterance.count(value) != values.count(value) for value in values if value in utterance):
        return None
    # A hole that names a target stays literal: "clique em {x}" must not become a catch-all skill.
    targets = frozenset(name for step in program.steps for sel in (step.selector, *(c.selector for c in step.expect))
                        if sel for name in _selector_holes(sel))
    trigger, mapping, bindings = generalise(utterance, env, targets)
    scope = _scope(graph)
    if observations is not None and scope is None:
        return None
    steps = learned_steps(program, mapping, env, graph, observations, confirmed)
    if steps is None:
        return None
    skill = Skill(_slug(trigger), tuple(bindings), (trigger,), scope, steps)
    return (skill, bindings) if _storable(skill) else None


def patch(skill: Skill, index: int, steps: tuple[Step, ...]) -> Skill | None:
    """Replace one step by its repair. None if the patched skill fails the static checker."""
    intent = skill.steps[index].intent
    fixed = tuple(replace(step, intent=step.intent or intent) for step in steps)
    patched = replace(skill, steps=skill.steps[:index] + fixed + skill.steps[index + 1:],
                      version=skill.version + 1)
    return patched if _storable(patched) else None
