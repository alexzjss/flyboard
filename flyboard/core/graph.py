"""UI graph: the platform-neutral contract between perception and everything else."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import NamedTuple

# Normalised vocabularies. Backends map UIA ControlTypes / AX roles / DOM onto these.
ROLES = frozenset({
    "window", "dialog", "button", "link", "textbox", "checkbox", "radio", "combobox", "list",
    "listitem", "menu", "menuitem", "tab", "heading", "text", "image", "canvas", "table", "row",
    "cell", "toolbar", "status", "slider", "switch", "option", "group",
})
STATES = frozenset({
    "focused", "disabled", "checked", "expanded", "selected", "editable", "multiline", "password",
    "offscreen",
})
ACTIONS = frozenset({"invoke", "set_value", "focus", "toggle", "scroll"})


class Rect(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


@dataclass(frozen=True, slots=True)
class Node:
    """One UI element. `id` is stable while the element lives; `automation_id` survives restarts."""
    id: str
    role: str
    name: str = ""
    bbox: Rect = Rect(0, 0, 0, 0)
    parent: str | None = None
    value: str | None = None  # never populated for password fields
    states: frozenset[str] = frozenset()
    actions: frozenset[str] = frozenset()
    automation_id: str = ""


@dataclass(frozen=True)
class UIGraph:
    """Immutable snapshot of the foreground window. Insertion order of `nodes` is document order."""
    nodes: Mapping[str, Node]
    size: tuple[int, int] = (0, 0)  # pixel extent that bboxes and pointer coordinates refer to
    epoch: int = 0
    focus_id: str = ""

    def __iter__(self) -> Iterator[Node]:
        return iter(self.nodes.values())

    def __len__(self) -> int:
        return len(self.nodes)

    def get(self, node_id: str) -> Node | None:
        return self.nodes.get(node_id)

    @property
    def focused(self) -> Node | None:
        """Prefer the platform's focus identity over cached focus flags."""
        if authoritative := self.get(self.focus_id):
            return authoritative
        parents = {node.parent for node in self}
        candidates = (node for node in reversed(tuple(self))
                      if "focused" in node.states and not {"disabled", "offscreen"} & node.states)
        return max(candidates, key=lambda node: ("editable" in node.states, node.id not in parents), default=None)

    def ancestors(self, node: Node) -> Iterator[Node]:
        seen = set()
        while node.parent and node.parent not in seen and (parent := self.nodes.get(node.parent)):
            seen.add(node.parent)
            yield parent
            node = parent


@dataclass(frozen=True)
class Delta:
    added: tuple[Node, ...] = ()
    removed: tuple[Node, ...] = ()
    changed: tuple[tuple[Node, Node], ...] = ()  # (before, after)

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.changed)


def diff(before: UIGraph, after: UIGraph) -> Delta:
    return Delta(
        added=tuple(n for n in after if n.id not in before.nodes),
        removed=tuple(n for n in before if n.id not in after.nodes),
        changed=tuple((before.nodes[n.id], n) for n in after
                      if n.id in before.nodes and before.nodes[n.id] != n),
    )


def norm(text: str) -> str:
    """Comparison key for labels: NFC, casefolded, whitespace collapsed. Accents are preserved."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip().casefold()
