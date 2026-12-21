"""Skill library: `.fly` files on disk plus health statistics, and L0 lookup."""
from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

from flyboard.core.graph import UIGraph
from flyboard.dsl import Skill, dumps, errors, loads
from flyboard.dsl.ast import _HOLE
from flyboard.router.base import Proposal, Request
from flyboard.router.rules import _FILL, _PAIR, _PAIR_SPLIT, _SPLIT, _VERBS
from flyboard.verifier import resolve

_VERB = re.compile(rf"(?:{_VERBS})\b", re.IGNORECASE)


_FILL_VERB = re.compile(rf"(?:{_FILL})\b", re.IGNORECASE)


def _swallowed(value: str, fill: bool) -> bool:
    """The slot captured more than a value, as L1 reads the request: a further command clause
    ("... e clique em X") or, in a fill request, a further assignment ("..., E-mail com x")."""
    if any(_VERB.match(value, found.end()) for found in _SPLIT.finditer(value)):
        return True
    return fill and any(_PAIR.fullmatch(piece) for piece in _PAIR_SPLIT.split(value)[2::2])


def trigger_regex(trigger: str) -> re.Pattern:
    """Whole-utterance pattern: literal text (case-insensitive, flexible spaces) with named slots."""
    out, cursor = "", 0
    for match in _HOLE.finditer(trigger):
        out += _literal(trigger[cursor:match.start()])
        out += f"(?P<{match[1]}>.+?)" if match[1] else re.escape(match[0][0])
        cursor = match.end()
    return re.compile(out + _literal(trigger[cursor:]), re.IGNORECASE | re.DOTALL)


def _literal(text: str) -> str:
    return r"\s+".join(re.escape(part) for part in re.split(r"\s+", text))


class SkillStore:
    """In memory when `path` is None. A skill is quarantined after `max_streak` straight failures."""

    def __init__(self, path: Path | str | None = None, max_streak: int = 3) -> None:
        self.path = Path(path) if path else None
        self.max_streak = max_streak
        self.skills: dict[str, Skill] = {}
        self.stats: dict[str, dict] = {}
        self._patterns: dict[str, list[re.Pattern]] = {}
        if self.path:
            self.path.mkdir(parents=True, exist_ok=True)
            if (self.path / "stats.json").exists():
                self.stats = json.loads((self.path / "stats.json").read_text(encoding="utf-8"))
            for file in sorted(self.path.glob("*.fly")):
                for skill in loads(file.read_text(encoding="utf-8")):
                    if errors(skill):
                        continue  # hand-edited or shared file that fails the static checks
                    self._index(replace(skill, version=self.stats.get(skill.name, {}).get("version", 1)))

    def _index(self, skill: Skill) -> None:
        self.skills[skill.name] = skill
        self._patterns[skill.name] = [trigger_regex(t) for t in skill.triggers]
        self.stats.setdefault(skill.name, {"runs": 0, "ok": 0, "streak": 0})["version"] = skill.version

    def add(self, skill: Skill) -> Skill:
        """Store a skill that passes the checker. Same triggers replace; a name clash gets a suffix."""
        if errors(skill):
            raise ValueError(f"skill {skill.name!r} fails static checks: {errors(skill)}")
        existing = self.skills.get(skill.name)
        if existing and existing.triggers != skill.triggers:
            number = 2
            while f"{skill.name}_{number}" in self.skills:
                number += 1
            skill = replace(skill, name=f"{skill.name}_{number}")
        self._index(skill)
        if existing:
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
        fill = bool(_FILL_VERB.match(text))
        for name, skill in self.skills.items():
            if self.stats[name]["streak"] >= self.max_streak:
                continue
            if skill.scope and not resolve(skill.scope, graph, {}):
                continue
            for pattern in self._patterns[name]:
                found = pattern.fullmatch(text)
                if found and not any(_swallowed(value, fill) for value in found.groupdict().values()):
                    return skill, found.groupdict()
        return None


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
