"""Typed requests for deterministic desktop actions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class SystemOp(str, Enum):
    VOLUME = "volume"
    MEDIA = "media"
    OPEN_APP = "open_app"
    FOCUS_APP = "focus_app"
    SEARCH = "search"


SYSTEM_OPS = frozenset(op.value for op in SystemOp)
APPS = {
    "edge": "msedge.exe", "chrome": "chrome.exe", "firefox": "firefox.exe", "brave": "brave.exe",
    "spotify": "spotify.exe", "explorer": "explorer.exe", "notepad": "notepad.exe",
}


class SystemResult(Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class SystemAction:
    op: SystemOp
    value: int | str

    @classmethod
    def parse(cls, op: str, value: str) -> SystemAction:
        kind = SystemOp(op)
        if kind is SystemOp.VOLUME:
            if re.fullmatch(r"[0-9]{1,3}", value) and int(value) <= 100:
                return cls(kind, int(value))
            if value in {"mute", "unmute"}:
                return cls(kind, value)
        if kind is SystemOp.MEDIA and value in {"play_pause", "next", "previous"}:
            return cls(kind, value)
        if kind in {SystemOp.OPEN_APP, SystemOp.FOCUS_APP} and value in APPS:
            return cls(kind, value)
        if kind is SystemOp.SEARCH and 0 < len(value.strip()) <= 160 and value.isprintable():
            return cls(kind, value.strip())
        raise ValueError(f"invalid {op} argument")
