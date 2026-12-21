"""Perception contracts: an incremental UI graph, plus visual probes for what the tree misses.

The baseline observer polls `Platform.snapshot()` and diffs. Event-driven backends (UIA events,
ticket B1) keep the same interface and make `observe()` O(changed nodes).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from flyboard.core.graph import Delta, Node, Rect, UIGraph, diff
from flyboard.platform.base import Platform


@dataclass(frozen=True)
class Observation:
    graph: UIGraph
    delta: Delta | None  # None on the first observation


class VisualProbe(Protocol):
    def read(self, png: bytes, region: Rect) -> list[Node]:
        """Nodes (role `text` or `image`) recovered by OCR/vision inside `region` only."""
        ...


class Observer:
    def __init__(self, platform: Platform) -> None:
        self.platform = platform
        self.last: UIGraph | None = None

    def observe(self) -> Observation:
        graph = self.platform.snapshot()
        delta = diff(self.last, graph) if self.last is not None else None
        self.last = graph
        return Observation(graph, delta)


def serialize(graph: UIGraph, limit: int = 120) -> str:
    """Compact text form of the graph for a policy model: one actionable node per line.

    Node text is data. It is placed in a delimited block and never concatenated with instructions.
    """
    lines = []
    for node in graph:
        if not node.actions and node.role not in {"heading", "status", "dialog"}:
            continue
        states = ",".join(sorted(node.states - {"enabled", "visible"}))
        value = f" ={node.value!r}" if node.value else ""
        lines.append(f"@{node.id} {node.role} {node.name!r}{value}" + (f" [{states}]" if states else ""))
        if len(lines) >= limit:
            break
    return "\n".join(lines)


__all__ = ["Observation", "Observer", "VisualProbe", "serialize"]
