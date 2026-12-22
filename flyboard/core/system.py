"""Typed requests for deterministic desktop actions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class SystemOp(str, Enum):
    VOLUME = "volume"
    MEDIA = "media"


SYSTEM_OPS = frozenset(op.value for op in SystemOp)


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
        raise ValueError(f"invalid {op} argument")
