"""Skill library: `.fly` files on disk plus health statistics, and L0 lookup."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import replace
from pathlib import Path

from flyboard.core.graph import UIGraph
from flyboard.core.safety import is_close_shortcut
from flyboard.dsl import Skill, Step, dumps, errors, loads
from flyboard.dsl.ast import _HOLE
from flyboard.router.base import Proposal, Request
from flyboard.router.rules import _COMMAND_START, _FILL, _PAIR, _PAIR_SPLIT, _POSSIBLE_SPLIT, _QUOTED, _system_step
from flyboard.verifier import resolve

_FILL_VERB = re.compile(rf"(?:{_FILL})\b", re.IGNORECASE)


def _swallowed(value: str, fill: bool) -> bool:
    """The slot captured a further command or fill assignment instead of just a value."""
    if any(_COMMAND_START.match(clause) or _system_step(clause)
           for clause in _POSSIBLE_SPLIT.split(value)[2::2]):
        return True
    return fill and any(_PAIR.fullmatch(piece) for piece in _PAIR_SPLIT.split(value)[2::2])


def _valid_slots(match: re.Match, fill: bool) -> bool:
    for name, value in match.groupdict().items():
        if _swallowed(value, fill):
            start, end = match.span(name)
            if not any(quoted.start() < start and end < quoted.end() for quoted in _QUOTED.finditer(match.string)):
                return False
    return True


def trigger_regex(trigger: str) -> re.Pattern:
    """Whole-utterance pattern: literal text (case-insensitive, flexible spaces) with named slots."""
    return _trigger_pattern(trigger, False)


def _trigger_pattern(trigger: str, tolerant: bool) -> re.Pattern:
    out, cursor = "", 0
    for match in _HOLE.finditer(trigger):
        out += _literal(trigger[cursor:match.start()], tolerant)
        out += f"(?P<{match[1]}>.+?)" if match[1] else re.escape(match[0][0])
        cursor = match.end()
    return re.compile(out + _literal(trigger[cursor:], tolerant), re.IGNORECASE | re.DOTALL)


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c))


def _literal(text: str, tolerant: bool) -> str:
    def char(c: str) -> str:
        base = _fold(c)
        if tolerant and len(base) == 1 and base != c.casefold():
            return "[" + re.escape(c + base) + "]"
        return re.escape(c)

    return r"\s+".join("".join(map(char, part)) for part in re.split(r"\s+", text))


def _index_key(text: str) -> str:
    first = re.match(r"\w+", text)
    return _fold(first[0]) if first else ""


_COURTESY_PREFIX = re.compile(r"^(?:por favor|please)[,\s]+", re.I)
_COURTESY_SUFFIX = re.compile(r"[,\s]+(?:por favor|please)$", re.I)


def _with_close_confirmations(skill: Skill) -> Skill:
    steps = []
    for step in skill.steps:
        if step.op == "key" and is_close_shortcut(step.text or "") and (
            not steps or steps[-1].op != "confirm"
        ):
            steps.append(Step("confirm", text=f"Confirmar atalho “{step.text}”?"))
        steps.append(step)
    return replace(skill, steps=tuple(steps))


class SkillStore:
    """In memory when `path` is None. A skill is quarantined after `max_streak` straight failures."""

    def __init__(self, path: Path | str | None = None, max_streak: int = 3) -> None:
        self.path = Path(path) if path else None
        self.max_streak = max_streak
        self.skills: dict[str, Skill] = {}
        self.stats: dict[str, dict] = {}
        self._patterns: dict[str, list[tuple[str, re.Pattern, re.Pattern]]] = {}
        self._buckets: dict[str, set[str]] = {}
        if self.path:
            self.path.mkdir(parents=True, exist_ok=True)
            if (self.path / "stats.json").exists():
                self.stats = json.loads((self.path / "stats.json").read_text(encoding="utf-8"))
            for file in sorted(self.path.glob("*.fly")):
                for skill in loads(file.read_text(encoding="utf-8")):
                    skill = _with_close_confirmations(skill)
                    if errors(skill):
                        continue  # hand-edited or shared file that fails the static checks
                    self._index(replace(skill, version=self.stats.get(skill.name, {}).get("version", 1)))

    def _index(self, skill: Skill) -> None:
        for key in {key for key, _, _ in self._patterns.get(skill.name, [])}:
            self._buckets[key].discard(skill.name)
        self.skills[skill.name] = skill
        patterns = []
        for trigger in skill.triggers:
            first_hole = _HOLE.search(trigger)
            prefix = trigger[:first_hole.start()] if first_hole else trigger
            key = _index_key(prefix) if not first_hole or re.search(r"\W", prefix) else ""
            patterns.append((key, trigger_regex(trigger), _trigger_pattern(trigger, True)))
            self._buckets.setdefault(key, set()).add(skill.name)
        self._patterns[skill.name] = patterns
        self.stats.setdefault(skill.name, {"runs": 0, "ok": 0, "streak": 0})["version"] = skill.version

    def add(self, skill: Skill) -> Skill:
        """Store a checked skill, merging only variants with the same scope and behavior."""
        if errors(skill):
            raise ValueError(f"skill {skill.name!r} fails static checks: {errors(skill)}")
        existing = self.skills.get(skill.name)
        equivalent = None
        if not (existing and skill.version > existing.version and skill.scope == existing.scope
                and skill.triggers == existing.triggers and skill.params == existing.params):
            def behavior(candidate: Skill):
                return candidate.scope, candidate.params, tuple(replace(s, intent="") for s in candidate.steps)

            equivalent = next((candidate for candidate in self.skills.values()
                               if behavior(candidate) == behavior(skill)), None)
            if equivalent:
                triggers = tuple(dict.fromkeys((*equivalent.triggers, *skill.triggers)))
                skill = replace(equivalent, triggers=triggers)
            elif existing:
                number = 2
                while f"{skill.name}_{number}" in self.skills:
                    number += 1
                skill = replace(skill, name=f"{skill.name}_{number}")
        self._index(skill)
        if existing or equivalent:
            self.stats[skill.name]["streak"] = 0
        self._save(skill)
        return skill

    def record(self, skill: Skill, ok: bool) -> None:
        stats = self.stats[skill.name]
        stats["runs"] += 1
        stats["ok"] += ok
        stats["streak"] = 0 if ok else stats["streak"] + 1
        self._save()

    def _save(self, skill: Skill | None = None) -> None:
        if not self.path:
            return
        if skill:
            (self.path / f"{skill.name}.fly").write_text(dumps(skill), encoding="utf-8")
        (self.path / "stats.json").write_text(json.dumps(self.stats, indent=1), encoding="utf-8")

    def match(self, utterance: str, graph: UIGraph) -> tuple[Skill, dict[str, str]] | None:
        text = utterance.strip()

        def matches(candidate: str, tolerant: bool, *, literal_only: bool = False) -> list[tuple[Skill, dict[str, str]]]:
            key = _index_key(candidate)
            fill = bool(_FILL_VERB.match(candidate))
            names = self._buckets.get(key, set()) | self._buckets.get("", set())
            found = []
            for name in names:
                if self.stats[name]["streak"] >= self.max_streak:
                    continue
                bindings = [match.groupdict() for head, exact, relaxed in self._patterns[name]
                            if head in {"", key} and (not literal_only or not exact.groups)
                            and (match := (relaxed if tolerant else exact).fullmatch(candidate))
                            and _valid_slots(match, fill)]
                if not bindings:
                    continue
                skill = self.skills[name]
                if skill.scope:
                    scopes = resolve(skill.scope, graph, {})
                    if len(scopes) != 1 or "offscreen" in scopes[0].states:
                        continue
                for env in bindings:
                    if (skill, env) not in found:
                        found.append((skill, env))
            return found

        exact = matches(text, False)
        if exact:
            return exact[0] if len(exact) == 1 else None
        spoken = _COURTESY_PREFIX.sub("", text)
        relaxed = matches(spoken, True)
        if not relaxed:
            literal = _COURTESY_SUFFIX.sub("", spoken)
            if literal != spoken:
                relaxed = matches(literal, True, literal_only=True)
            if not relaxed and literal.rstrip(".!") != literal:
                relaxed = matches(literal.rstrip(".!"), True, literal_only=True)
        return relaxed[0] if len(relaxed) == 1 else None


class SkillLayer:
    """L0: replay a compiled skill. No model, no ranking: a regex match and a precondition check."""
    name = "L0"

    def __init__(self, store: SkillStore) -> None:
        self.store = store

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        found = self.store.match(request.text, graph)
        if not found:
            return None
        skill, env = found
        return Proposal(skill.program, 1.0, env=env, skill=skill)
