"""L1 baseline: a PT/EN command grammar plus lexical target matching. No model, sub-millisecond.

Ticket B4 hardens the grammar and puts a learned element ranker behind the same `Layer` interface.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from flyboard.core.graph import Node, UIGraph, norm
from flyboard.dsl import Program, Selector, Step, quote
from flyboard.router.base import Proposal, Request

_CLICK = r"clique|clica|clicar|aperte|aperta|pressione|toque|acione|click|press|tap|hit"
_WRITE = r"digite|digita|escreva|escreve|coloque|coloca|type|write|enter|put"
_FILL = r"preencha|preenche|preencher|fill in|fill|set"
_ON = r"marque|marca|ative|ativa|check|enable|tick"
_OFF = r"desmarque|desmarca|desative|desativa|uncheck|disable"
_VERBS = "|".join((_CLICK, _WRITE, _FILL, _OFF, _ON))
_ART = r"(?:(?:em|no|na|o|a|on|the)\s+)*"
_FIELD = r"(?:(?:o|a|the)\s+)?(?:(?:campo|field|caixa)\s+)?"
_SPLIT = re.compile(
    rf"\s*(?:;|,?\s+e\s+depois\s+|,?\s+depois\s+|,?\s+ent[ãa]o\s+|,?\s+and\s+then\s+|,?\s+then\s+"
    rf"|,?\s+(?:e|and)\s+(?=(?:{_VERBS})\b))\s*", re.IGNORECASE)
_PATTERNS = (
    ("off", re.compile(rf"(?:{_OFF})\s+{_ART}(?P<t>.+)", re.IGNORECASE)),
    ("on", re.compile(rf"(?:{_ON})\s+{_ART}(?P<t>.+)", re.IGNORECASE)),
    ("click", re.compile(rf"(?:{_CLICK})\s+{_ART}(?:(?:bot[aã]o|button|link)\s+)?(?P<t>.+)", re.IGNORECASE)),
    ("write", re.compile(rf"(?:{_WRITE})\s+(?P<v>.+?)\s+(?:em|no|na|in|into)\s+{_FIELD}(?P<t>.+)", re.IGNORECASE)),
    ("fill", re.compile(rf"(?:{_FILL})\s+(?P<pairs>.+)", re.IGNORECASE)),
    ("type", re.compile(rf"(?:{_WRITE})\s+(?P<v>.+)", re.IGNORECASE)),
)
_PAIR = re.compile(rf"{_FIELD}(?P<t>.+?)\s+(?:com|with|to|como)\s+(?P<v>.+)", re.IGNORECASE)
_PAIR_SPLIT = re.compile(r"(\s*,\s*(?:e\s+|and\s+)?|\s+(?:e|and)\s+)")
# Doubled quotes first: in `""x""` the inner pair belongs to the value.
_QUOTED = re.compile(r'"("[^"]+")"|"([^"]*)"|“([^”]*)”|\'([^\']*)\'')
_NEED = {"click": "invoke", "write": "set_value", "fill": "set_value", "on": "toggle", "off": "toggle"}


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", norm(text)) if not unicodedata.combining(c))


def similarity(query: str, name: str) -> float:
    if not name:
        return 0.0
    if norm(query) == norm(name):
        return 1.0
    q, n = _fold(query), _fold(name)
    if q == n:
        return 0.95
    # From the start of a word: "Sobrenome" must not pick the field "Nome"; "ZIP" still reaches "ZipCode".
    short, long = sorted((q, n), key=len)
    if len(q) >= 3 and re.search(rf"(?<!\w){re.escape(short)}", long):
        return 0.8
    return 0.8 * SequenceMatcher(None, q, n).ratio()


def rank(query: str, graph: UIGraph, need: str) -> list[tuple[float, Node]]:
    """Candidates able to do `need`, best first. Also what L2 gets as its shortlist."""
    scored = [(similarity(query, node.name), node) for node in graph
              if need in node.actions and "disabled" not in node.states]
    return sorted((item for item in scored if item[0] > 0), key=lambda item: -item[0])


def selector_for(node: Node, graph: UIGraph) -> Selector:
    """Semantic selector that denotes exactly `node` now and survives a restart."""
    twins = [other for other in graph if other.role == node.role and norm(other.name) == norm(node.name)]
    name = quote(node.name) if node.name and "*" not in node.name else None
    unique = len(twins) == 1 and name is not None
    return Selector(role=node.role, name=name, automation_id="" if unique else node.automation_id)


class RuleLayer:
    name = "L1"

    def __init__(self, min_score: float = 0.6, margin: float = 0.05) -> None:
        self.min_score, self.margin = min_score, margin

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        quoted: list[str] = []

        def protect(match: re.Match) -> str:
            quoted.append(next(group for group in match.groups() if group is not None))
            return f"\x00{len(quoted) - 1}\x00"

        text = _QUOTED.sub(protect, request.text.strip())
        if '"' in text or "" in quoted:  # quotes that do not pair up, or an empty value: no literal to copy
            return None
        steps: list[Step] = []
        env: dict[str, str] = {}
        confidence = 1.0

        def restore(fragment: str) -> str:
            return re.sub(r"\x00(\d+)\x00", lambda m: quoted[int(m[1])], fragment)

        def value(fragment: str) -> str:
            key = f"v{len(env) + 1}"
            env[key] = restore(fragment.strip())
            return "{" + key + "}"

        def target(query: str, need: str) -> Selector | None:
            nonlocal confidence
            query = restore(query.strip())
            ranked = rank(query, graph, need)
            if not ranked or ranked[0][0] < 1.0:  # no exact label: the final "." or "!" is punctuation
                ranked = rank(query.rstrip(".!"), graph, need) or ranked
            if not ranked or ranked[0][0] < self.min_score:
                return None
            best = ranked[0][0]
            tied = len(ranked) > 1 and ranked[1][0] >= best - self.margin
            confidence = min(confidence, 0.4 if tied else best)
            return selector_for(ranked[0][1], graph)

        def with_hole(fragment: str, hole: str) -> str:
            """Intent template: the request fragment with the copied value replaced by its hole."""
            literal = quote(env[hole.strip("{}")])
            return quote(restore(fragment)).replace(literal, hole, 1)

        for clause in filter(None, _SPLIT.split(text)):
            kind, match = next(((k, m) for k, p in _PATTERNS if (m := p.fullmatch(clause))), (None, None))
            if kind is None:
                return None
            if kind == "type":
                hole = value(match["v"])
                steps.append(Step("type", text=hole, intent=with_hole(clause, hole)))
                continue
            pairs = [(match["t"], match.groupdict().get("v"))] if kind != "fill" else self._pairs(match["pairs"])
            if not pairs:
                return None
            for query, raw in pairs:
                selector = target(query, _NEED[kind])
                if selector is None:
                    return None
                if kind == "click":
                    steps.append(Step("invoke", selector, intent=quote(restore(clause))))
                elif kind in {"on", "off"}:
                    steps.append(Step("toggle", selector, arg=kind, intent=quote(restore(clause))))
                else:
                    hole = value(raw)
                    intent = with_hole(clause, hole) if kind == "write" else \
                        f"preencha {quote(restore(query.strip()))} com {hole}"
                    steps.append(Step("set", selector, text=hole, intent=intent))
        if not steps:
            return None
        return Proposal(Program(tuple(steps)), confidence, env=env)

    @staticmethod
    def _pairs(text: str) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        parts = _PAIR_SPLIT.split(text)
        for index in range(0, len(parts), 2):
            if match := _PAIR.fullmatch(parts[index]):
                pairs.append((match["t"], match["v"]))
            elif pairs:  # the separator was part of the previous value: put it back untouched
                pairs[-1] = (pairs[-1][0], pairs[-1][1] + parts[index - 1] + parts[index])
            else:
                return []
        return pairs
