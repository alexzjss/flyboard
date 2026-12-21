"""Skill compiler baseline: turn one verified run into a reusable, parameterised Fly skill.

Because holes only ever hold text copied from the request, generalising is mechanical: a value
found verbatim in the utterance becomes a parameter and the utterance becomes the trigger.
Ticket B4 extends this (post-conditions learned from deltas, merging variants, scope inference).
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import replace

from flyboard.core.graph import UIGraph
from flyboard.dsl import (
    Program,
    Selector,
    Skill,
    Step,
    errors,
    holes,
    quote,
    rewrite,
    substitute,
)
from flyboard.router.rules import selector_for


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
        return selector_for(node, graph)

    try:
        return tuple(rewrite(step, lambda t: substitute(t, mapping), semantic) for step in steps)
    except LookupError:
        return None


def compile_skill(utterance: str, program: Program, env: Mapping[str, str], graph: UIGraph,
                  confirmed: Mapping[int, str] | None = None) -> tuple[Skill, dict[str, str]] | None:
    """Skill for a program that just ran and verified, plus the bindings of this run.

    `graph` is the snapshot the program was planned on; `confirmed` maps step index to the prompt
    the user approved at run time, which becomes an explicit `confirm` step.
    Returns None when the result would not pass the static checker, or when a value occurs in the
    request more often than it is used (e.g. it equals a field label): its position is then a guess.
    """
    utterance = utterance.strip()
    values = [value for value in env.values() if value]
    if any(utterance.count(value) != values.count(value) for value in values if value in utterance):
        return None
    # A hole that names a target stays literal: "clique em {x}" must not become a catch-all skill.
    targets = frozenset(name for step in program.steps for sel in (step.selector, *(c.selector for c in step.expect))
                        if sel for name in _selector_holes(sel))
    trigger, mapping, bindings = generalise(utterance, env, targets)
    steps = rebind(program.steps, mapping, graph)
    if steps is None:
        return None
    out: list[Step] = []
    for index, step in enumerate(steps):
        if confirmed and index in confirmed:
            out.append(Step("confirm", text=quote(confirmed[index])))
        out.append(step)
    skill = Skill(_slug(trigger), tuple(bindings), (trigger,), None, tuple(out))
    return None if errors(skill) else (skill, bindings)


def patch(skill: Skill, index: int, steps: tuple[Step, ...]) -> Skill | None:
    """Replace one step by its repair. None if the patched skill fails the static checker."""
    intent = skill.steps[index].intent
    fixed = tuple(replace(step, intent=step.intent or intent) for step in steps)
    patched = replace(skill, steps=skill.steps[:index] + fixed + skill.steps[index + 1:],
                      version=skill.version + 1)
    return None if errors(patched) else patched
