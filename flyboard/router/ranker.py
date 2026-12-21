"""Train a small lexical reranker from verified synthetic and opt-in local examples."""
from __future__ import annotations

import argparse
import ast
import json
import math
import re
from collections.abc import Iterable
from pathlib import Path

from flyboard.core.graph import Node, norm
from flyboard.router import rules

FEATURES = 5


def _features(query: str, name: str, lexical: float) -> tuple[float, ...]:
    q, n = set(re.findall(r"\w+", query)), set(re.findall(r"\w+", rules._fold(name)))
    shared = len(q & n)
    return lexical, shared / max(len(q), 1), shared / max(len(n), 1), float(q == n), float(n <= q)


class ElementRanker:
    def __init__(self, weights: Iterable[float] | None = None) -> None:
        self.weights = tuple(weights) if weights is not None else None
        if self.weights is not None and (len(self.weights) != FEATURES or not all(math.isfinite(w) for w in self.weights)):
            raise ValueError("invalid element ranker weights")

    @classmethod
    def from_file(cls, path: str | Path) -> ElementRanker:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def rank(self, query: str, candidates: Iterable[Node], minimum: float) -> list[tuple[float, float, Node]]:
        ranked = []
        folded = rules._fold(query) if self.weights is not None else ""
        for node in candidates:
            lexical = rules.similarity(query, node.name)
            if not node.name or lexical < minimum:
                continue
            if self.weights is None or lexical >= 0.95:
                ranked.append((lexical, lexical, node))
                continue
            features = _features(folded, node.name, lexical)
            learned = sum(w * x for w, x in zip(self.weights, features))
            score = min(0.89, max(0.0, lexical + 0.15 * math.tanh(learned)))
            ranked.append((score, lexical, node))
        return sorted(ranked, key=lambda item: -item[0])


def _pair(query: str, positive: str, negative: str) -> tuple[float, ...]:
    folded = rules._fold(query)
    return tuple(a - b for a, b in zip(_features(folded, positive, rules.similarity(query, positive)),
                                       _features(folded, negative, rules.similarity(query, negative))))


def synthetic_pairs(rows: Iterable[dict]):
    for row in rows:
        if not row.get("verified") or not (bbox := row.get("verifier", {}).get("bbox")):
            continue
        nodes = [json.loads(line) for line in row["tree"].splitlines()]
        matches = [n for n in nodes if n.get("bbox") == bbox and n.get("name")]
        if len(matches) != 1:
            continue
        target, = matches
        instruction = row["instruction"]
        if row.get("kind") == "direct":
            quoted = rules._QUOTED.search(instruction)
            if not quoted:
                continue
            query = next(group for group in quoted.groups() if group is not None)
        elif row.get("kind") == "functional":
            query = re.split(r"\b(?:que|that)\b", instruction, maxsplit=1)[-1].strip(" .")
        elif re.search(r"(?<!\w)" + re.escape(target["name"]) + r"(?!\w)", instruction, flags=re.I):
            query = target["name"]
        else:
            continue
        for node in nodes:
            if node["role"] == target["role"] and node.get("name") and norm(node["name"]) != norm(target["name"]):
                yield _pair(query, target["name"], node["name"])


def journal_pairs(rows: Iterable[dict]):
    labels: dict[str, set[str]] = {}
    examples = []
    for row in rows:
        steps = row.get("steps") or []
        if not row.get("utterance") or row.get("mode") != "command" or row.get("layer") != "L1" or not row.get("ok") or len(steps) != 1:
            continue
        step = steps[0]
        if not step.get("verified") or not step.get("target"):
            continue
        role, _, name_repr = step["target"].partition(" ")
        try:
            name = ast.literal_eval(name_repr)
        except (ValueError, SyntaxError):
            continue
        if not isinstance(name, str) or not name:
            continue
        if (query := rules.element_query(row["utterance"])) is None:
            continue
        labels.setdefault(role, set()).add(name)
        examples.append((role, query, name))
    for role, query, name in examples:
        for alternative in sorted(labels[role]):
            if norm(alternative) != norm(name):
                yield _pair(query, name, alternative)


def train(pairs: Iterable[tuple[float, ...]]) -> tuple[float, ...]:
    samples = list(pairs)
    if not samples:
        raise ValueError("no verified ranker pairs")
    weights = [0.0] * FEATURES
    for _ in range(120):
        gradients = [0.0] * FEATURES
        for features in samples:
            scale = 1 / (1 + math.exp(sum(w * x for w, x in zip(weights, features))))
            for j, x in enumerate(features):
                gradients[j] += scale * x
        weights = [w + 0.4 * (g / len(samples) - 0.08 * w) for w, g in zip(weights, gradients)]
    return tuple(round(weight, 8) for weight in weights)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("synthetic", type=Path)
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.synthetic.open(encoding="utf-8") as stream:
        synthetic = list(synthetic_pairs(map(json.loads, stream)))
    local = []
    if args.journal:
        with args.journal.open(encoding="utf-8") as stream:
            local = list(journal_pairs(map(json.loads, stream)))
    weights = train(synthetic + local)
    content = (f'"""Weights fitted by flyboard.router.ranker."""\n\nWEIGHTS = {weights!r}\n'
               if args.output.suffix == ".py" else json.dumps(weights) + "\n")
    args.output.write_text(content, encoding="utf-8")
    print(f"Synthetic pairs: {len(synthetic)}; journal pairs: {len(local)}")


if __name__ == "__main__":
    main()
