"""Reversibility classes, the authorisation gate and the kill switch."""
from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass
from enum import IntEnum

from flyboard.core.graph import Node, UIGraph
from flyboard.core.system import needs_confirmation


class Risk(IntEnum):
    OBSERVE = 0   # read, wait
    NAVIGATE = 1  # focus, scroll, open, expand: nothing to undo
    EDIT = 2      # local, undoable change
    COMMIT = 3    # leaves the machine or cannot be undone: send, delete, pay, publish


# Matched against accent-folded action words of the target's name.
COMMIT_STEMS = re.compile(
    r"\b(?:(?:envi|mand|exclu|delet|apag|remov|compr|public|post|confirm|finaliz|conclu|submet"
    r"|transfer|assin|format|desinstal|send|submit|delete|remove|pay|buy|purchas|publish|checkout"
    r"|sign|uninstall|erase|discard|descart|revog|revok|denunci|bloque|sobrescrev|overwrite"
    r"|redefin|wipe|destroy|destru|deploy|implant|execut|autoriza|authoriz|approv|aprov|reserv"
    r"|encomend|doar|donat|upload|compartilh)\w*"
    r"|(?:pag(?:ar|ue|o|amentos?)|salv(?:ar|e|a)|ban(?:ir|ish|ned)|share)\b"
    r"|report\s+(?:abuse|spam|fraud|user|post|message)\b"
    r"|block\s+(?:user|sender|contact|account|number)\b"
    r"|(?:place\s+order|order\s+now)\b"
    r"|reset(?:\s*$|\s+(?:password|account|device|data|settings|all|this)\b)"
    r"|(?:restore|restaurar)\s+(?:backup|data|dados|system|sistema|defaults|padrao)\b)",
    re.IGNORECASE)
NAVIGATE_ROLES = frozenset({"tab", "menu", "menuitem", "link", "heading", "listitem", "combobox"})
_CLOSE_SHORTCUTS = {
    (frozenset({"alt"}), "f4"), (frozenset({"ctrl"}), "f4"), (frozenset({"ctrl"}), "q"),
    (frozenset({"ctrl"}), "w"), (frozenset({"ctrl", "shift"}), "w"),
}


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def is_close_shortcut(label: str) -> bool:
    *modifiers, key = (part.strip() for part in label.casefold().split("+"))
    return (frozenset("ctrl" if part == "control" else part for part in modifiers), key) in _CLOSE_SHORTCUTS


def classify(op: str, label: str = "", role: str = "", graph: UIGraph | None = None) -> Risk:
    """Risk of one primitive step. `label` is the resolved target's name (for `key`, the chord).

    Unknown is EDIT, never less; anything not understood is COMMIT.
    """
    if op in {"wait", "confirm"}:
        return Risk.OBSERVE
    if needs_confirmation(op, label):
        return Risk.COMMIT
    if op in {"focus", "scroll", "open", "open_app", "focus_app", "search", "search_explorer",
              "search_browser", "search_start", "settings", "switch_tab", "cycle_tab", "switch_window",
              "open_site", "app_search"}:
        return Risk.NAVIGATE
    if op in {"set", "type", "toggle", "volume", "media", "wifi"}:
        return Risk.EDIT
    if op == "key":
        if is_close_shortcut(label):
            return Risk.COMMIT
        focused = graph.focused if graph else None
        if (focused is not None and (focused.role == "button" or "invoke" in focused.actions)
                and (label == " " or label.rsplit("+", 1)[-1].strip().lower() == "space")
                and classify_target("invoke", focused, graph) == Risk.COMMIT):
            return Risk.COMMIT
        if re.search(r"\b(?:enter|return|delete)\b", label, re.IGNORECASE):
            plain_newline = (label.lower() in {"enter", "return"} and focused is not None
                             and "multiline" in focused.states)
            return Risk.EDIT if plain_newline else Risk.COMMIT
        return Risk.EDIT
    if op == "invoke":
        if COMMIT_STEMS.search(_fold(label)):
            return Risk.COMMIT
        return Risk.NAVIGATE if role in NAVIGATE_ROLES else Risk.EDIT
    return Risk.COMMIT


def classify_target(op: str, node: Node, graph: UIGraph) -> Risk:
    if (op == "invoke" and node.role == "button" and not node.name.strip()
            and any(parent.role == "dialog" for parent in graph.ancestors(node))):
        return Risk.COMMIT
    return classify(op, node.name, node.role, graph)


@dataclass
class Envelope:
    """What one user request authorises. Derived from the utterance by the runtime, never by a model."""
    max_risk: Risk = Risk.EDIT   # above this, each step needs explicit confirmation
    ceiling: Risk = Risk.COMMIT  # above this, refused even with confirmation


class Cancelled(Exception):
    pass


class CancelToken:
    """Kill switch. Set from any thread (global hotkey, physical mouse move); checked before each act."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def reset(self) -> None:
        self._event.clear()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise Cancelled
