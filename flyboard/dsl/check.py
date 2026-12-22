"""Static checks a skill must pass before it is stored or shared."""
from __future__ import annotations

from dataclasses import dataclass

from flyboard.core.safety import COMMIT_STEMS, Risk, _fold, classify
from flyboard.core.system import SYSTEM_OPS
from flyboard.dsl.ast import Selector, Skill, Step, holes


@dataclass(frozen=True)
class Issue:
    code: str
    step: int | None  # index into skill.steps; None for the header
    message: str


def static_risk(step: Step) -> Risk:
    """Upper bound knowable without a screen. The runtime gate re-classifies against the real node."""
    if step.op in {"wait", "confirm"}:
        return Risk.OBSERVE
    if step.op in SYSTEM_OPS:
        return classify(step.op, step.text or "")
    if step.op in {"focus", "scroll", "open"}:
        return Risk.NAVIGATE
    if step.op == "key":
        return Risk.COMMIT if any(k in (step.text or "").lower() for k in ("enter", "return", "delete")) \
            else Risk.EDIT
    if step.op == "invoke":
        sel = step.selector
        if sel.kind not in {"node", "visual"} or sel.name is None or "{" in sel.name or "*" in sel.name:
            return Risk.COMMIT  # target only known at run time
        return Risk.COMMIT if COMMIT_STEMS.search(_fold(sel.name)) else Risk.EDIT
    return Risk.EDIT


def _templates(step: Step):
    if step.text is not None:
        yield step.text
    if step.intent:
        yield step.intent
    selectors = [step.selector, *(c.selector for c in step.expect)]
    for sel in selectors:
        while sel:
            if sel.name:
                yield sel.name
            sel = sel.within
    for cond in step.expect:
        if cond.text is not None:
            yield cond.text


def _has_kind(sel: Selector | None, kind: str) -> bool:
    while sel:
        if sel.kind == kind:
            return True
        sel = sel.within
    return False


def check(skill: Skill) -> list[Issue]:
    issues = []
    params = set(skill.params)
    used = set()
    if len(params) != len(skill.params):
        issues.append(Issue("E005", None, "duplicate parameter"))
    for trigger in skill.triggers:
        if unknown := set(holes(trigger)) - params:
            issues.append(Issue("E004", None, f"trigger uses unknown parameter {sorted(unknown)}"))
        if missing := params - set(holes(trigger)):
            issues.append(Issue("E006", None, f"trigger does not bind {sorted(missing)}"))
    scope = skill.scope
    while scope:
        if holes(scope.name or ""):
            issues.append(Issue("E008", None, "scope cannot use parameters"))
        scope = scope.within
    if not skill.steps:
        issues.append(Issue("E007", None, "skill has no steps"))
    for index, step in enumerate(skill.steps):
        names = {name for template in _templates(step) for name in holes(template)}
        used |= names
        if unknown := names - params:
            issues.append(Issue("E001", index, f"unbound parameter {sorted(unknown)}"))
        if any(_has_kind(sel, "ref") for sel in (step.selector, *(c.selector for c in step.expect))):
            issues.append(Issue("E002", index, "snapshot-local @id cannot be stored in a skill"))
        if static_risk(step) is Risk.COMMIT and (index == 0 or skill.steps[index - 1].op != "confirm"):
            issues.append(Issue("E003", index, "commit-class step must directly follow a confirm"))
        if step.op == "invoke" and not step.expect:
            issues.append(Issue("W002", index, "invoke without a post-condition only checks `changed`"))
    for name in sorted(params - used):
        issues.append(Issue("W001", None, f"parameter {name!r} is never used"))
    return issues


def errors(skill: Skill) -> list[Issue]:
    return [issue for issue in check(skill) if issue.code.startswith("E")]
