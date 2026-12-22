"""Fly text <-> AST. `dumps(loads(x))` is canonical and `loads(dumps(x)) == x`."""
from __future__ import annotations

import json
import re

from flyboard.core.graph import ROLES, STATES
from flyboard.core.system import SYSTEM_OPS, SystemAction
from flyboard.dsl.ast import Cond, Program, Selector, Skill, Step, holes, render

_TOKEN = re.compile(r"""
    (?P<str>"(?:[^"\\]|\\.)*") | (?P<intent>--.*$) | (?P<sym>=>|==|[=(),:]) |
    (?P<ref>@[\w.:-]+) | (?P<ms>\d+ms) | (?P<word>[A-Za-z_]\w*) | (?P<ws>\s+) | (?P<bad>.)
""", re.VERBOSE)


class FlySyntaxError(ValueError):
    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line


class _Line:
    def __init__(self, text: str, number: int) -> None:
        self.number, self.tokens, self.i = number, [], 0
        for match in _TOKEN.finditer(text):
            kind = match.lastgroup
            if kind == "bad":
                raise FlySyntaxError(f"unexpected {match[0]!r}", number)
            if kind != "ws":
                self.tokens.append((kind, match[0]))

    def fail(self, message: str):
        raise FlySyntaxError(message, self.number)

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.i] if self.i < len(self.tokens) else ("end", "")

    def take(self, kind: str | None = None, value: str | None = None) -> str:
        got_kind, got = self.peek()
        if (kind and got_kind != kind) or (value is not None and got != value):
            self.fail(f"expected {value or kind}, got {got or 'end of line'}")
        self.i += 1
        return got

    def accept(self, value: str) -> bool:
        if self.peek()[1] == value and self.peek()[0] in {"word", "sym"}:
            self.i += 1
            return True
        return False

    def string(self) -> str:
        try:
            return json.loads(self.take("str"), strict=False)
        except json.JSONDecodeError as error:
            self.fail(f"bad string: {error.msg}")

    def selector(self) -> Selector:
        kind, value = self.peek()
        if kind == "ref":
            self.i += 1
            return Selector(kind="ref", ref=value[1:])
        word = self.take("word")
        if word == "focused":
            return Selector(kind="focused")
        if word == "visual":
            return Selector(kind="visual", name=self.string())
        if word != "any" and word not in ROLES:
            self.fail(f"unknown role {word!r}")
        name = self.string() if self.peek()[0] == "str" else None
        automation_id = self.string() if self.accept("id") else ""
        within = self.selector() if self.accept("in") else None
        return Selector(role=word, name=name, automation_id=automation_id, within=within)

    def cond(self) -> Cond:
        kind = self.take("word")
        if kind == "changed":
            return Cond("changed")
        if kind in {"exists", "gone", "focused"}:
            return Cond(kind, self.selector())
        if kind == "value":
            selector = self.selector()
            op = "==" if self.accept("==") else "contains" if self.accept("contains") else self.fail(
                "expected == or contains")
            return Cond("value", selector, op=op, text=self.string())
        if kind == "state":
            selector = self.selector()
            negate = self.accept("not")
            state = self.take("word")
            if state not in STATES:
                self.fail(f"unknown state {state!r}")
            return Cond("state", selector, state=state, negate=negate)
        self.fail(f"unknown condition {kind!r}")

    def step(self) -> Step:
        op = self.take("word")
        selector = text = None
        arg = ""
        if op in {"open", "type", "key", "confirm"}:
            text = self.string()
        elif op in SYSTEM_OPS:
            text = self.string()
            if not holes(text):
                try:
                    SystemAction.parse(op, render(text, {}))
                except ValueError as error:
                    self.fail(str(error))
        elif op in {"invoke", "focus"}:
            selector = self.selector()
        elif op == "set":
            selector = self.selector()
            self.take("sym", "=")
            text = self.string()
        elif op in {"toggle", "scroll"}:
            selector = self.selector()
            arg = self.take("word")
            if arg not in ({"on", "off"} if op == "toggle" else {"up", "down"}):
                self.fail(f"bad {op} argument {arg!r}")
        elif op != "wait":
            self.fail(f"unknown step {op!r}")
        expect = []
        if self.accept("=>"):
            if op in SYSTEM_OPS:
                self.fail("system actions verify their own effect")
            expect.append(self.cond())
            while self.accept("and"):
                expect.append(self.cond())
        within = int(self.take("ms")[:-2]) if self.accept("within") else None
        intent = self.take("intent")[2:].strip() if self.peek()[0] == "intent" else ""
        self.take("end")
        if op == "wait" and not expect:
            self.fail("wait needs a condition")
        return Step(op, selector, text, arg, tuple(expect), within, intent)


def _lines(text: str):
    for number, raw in enumerate(text.split("\n"), 1):  # not splitlines(): U+2028 may sit inside a string
        line = _Line(raw, number)
        if line.tokens and line.tokens[0][0] != "intent":
            yield line


def loads(text: str) -> list[Skill]:
    """Parse a `.fly` file: one or more skills."""
    skills: list[Skill] = []
    current: dict | None = None

    def close():
        if current:
            skills.append(Skill(current["name"], tuple(current["params"]), tuple(current["say"]),
                                current["scope"], tuple(current["steps"]), current["version"]))

    for line in _lines(text):
        head = line.peek()[1]
        if head == "skill":
            close()
            line.take()
            current = {"name": line.take("word"), "params": [], "say": [], "scope": None,
                       "steps": [], "version": 1}
            line.take("sym", "(")
            while not line.accept(")"):
                current["params"].append(line.take("word"))
                if not line.accept(","):
                    line.take("sym", ")")
                    break
            line.take("sym", ":")
            line.take("end")
        elif current is None:
            line.fail("expected `skill name(params):`")
        elif head == "say" and not current["steps"]:
            line.take()
            current["say"].append(line.string())
            line.take("end")
        elif head == "in" and not current["steps"]:
            line.take()
            current["scope"] = line.selector()
            line.take("end")
        else:
            current["steps"].append(line.step())
    close()
    return skills


def loads_program(text: str) -> Program:
    """Parse a headerless step list (what router layers emit)."""
    return Program(tuple(line.step() for line in _lines(text)))


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _selector(s: Selector) -> str:
    if s.kind == "focused":
        return "focused"
    if s.kind == "ref":
        return "@" + s.ref
    if s.kind == "visual":
        return "visual " + _q(s.name or "")
    parts = [s.role]
    if s.name is not None:
        parts.append(_q(s.name))
    if s.automation_id:
        parts.append("id " + _q(s.automation_id))
    if s.within:
        parts.append("in " + _selector(s.within))
    return " ".join(parts)


def _cond(c: Cond) -> str:
    if c.kind == "changed":
        return "changed"
    if c.kind == "value":
        return f"value {_selector(c.selector)} {c.op} {_q(c.text or '')}"
    if c.kind == "state":
        return f"state {_selector(c.selector)} {'not ' if c.negate else ''}{c.state}"
    return f"{c.kind} {_selector(c.selector)}"


def dump_step(s: Step) -> str:
    out = s.op
    if s.selector:
        out += " " + _selector(s.selector)
    if s.op == "set":
        out += " = " + _q(s.text or "")
    elif s.text is not None:
        out += " " + _q(s.text)
    if s.arg:
        out += " " + s.arg
    if s.expect:
        out += " => " + " and ".join(map(_cond, s.expect))
    if s.within_ms is not None:
        out += f" within {s.within_ms}ms"
    if s.intent:
        out += "  -- " + " ".join(s.intent.split())
    return out


def dumps_program(program: Program) -> str:
    return "\n".join(map(dump_step, program.steps))


def dumps(skill: Skill) -> str:
    lines = [f"skill {skill.name}({', '.join(skill.params)}):"]
    lines += [f"  say {_q(t)}" for t in skill.triggers]
    if skill.scope:
        lines.append("  in " + _selector(skill.scope))
    lines += ["  " + dump_step(s) for s in skill.steps]
    return "\n".join(lines) + "\n"
